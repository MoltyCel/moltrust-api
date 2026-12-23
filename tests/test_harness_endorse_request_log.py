"""POST /test-harness/endorse leaves one entry in request_log, with the network only
(ops FIX-HARNESS-PROTOKOLL-1223).

The handler carried an INSERT of its own into request_log. It named four columns
the table does not have (path, api_key_prefix, response_status, logged_at), so it
failed on every call, and `except Exception: pass` hid that. The entry of the call
is the one RequestLoggerMiddleware writes for every request. When that one fails,
the journal has to say so.

The route runs here against the sandbox database.
"""
import logging
import uuid

import asyncpg
import pytest
import pytest_asyncio
from asyncpg.pool import PoolConnectionProxy
from httpx import ASGITransport, AsyncClient

PATH = "/test-harness/endorse"
# Documentation ranges (RFC 5737, RFC 3849).
V4, V4_NET = "198.51.100.77", "198.51.100.0"
V6, V6_NET = "2001:db8:12:7::a", "2001:db8:12:7::"
PARTNER = "partner-under-test"


@pytest_asyncio.fixture
async def endorse(app_with_lifespan, credit_test_agent, monkeypatch):
    """One endorsement with a partner key from `address`: response, key, DIDs, new rows."""
    import app.main as m
    monkeypatch.setattr(m.limiter, "enabled", False)
    endorsers = []

    async def _call(address=V4):
        did, key = await credit_test_agent()
        target, _ = await credit_test_agent()
        endorsers.append(did)
        async with m.db_pool.acquire() as conn:
            await conn.execute("UPDATE api_keys SET tier = 'partner', label = $2 WHERE owner_did = $1",
                               did, PARTNER)
            last = await conn.fetchval("SELECT coalesce(max(id), 0) FROM request_log")
        transport = ASGITransport(app=app_with_lifespan, client=(address, 40000))
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.post(PATH, headers={"X-API-Key": key},
                                  json={"endorser_did": did, "target_did": target, "weight": 0.5})
        async with m.db_pool.acquire() as conn:
            rows = await conn.fetch("SELECT method, status_code, ip, agent_did FROM request_log "
                                    "WHERE id > $1 AND endpoint = $2", last, PATH)
        return r, key, did, target, [tuple(row) for row in rows]

    yield _call
    async with m.db_pool.acquire() as conn:
        await conn.execute("DELETE FROM endorsements WHERE endorser_did = ANY($1)", endorsers)


@pytest.mark.parametrize("address, network", [(V4, V4_NET), (V6, V6_NET)])
async def test_one_entry_with_the_network(endorse, address, network):
    r, _key, did, _target, rows = await endorse(address)
    assert r.status_code == 200, r.text
    assert rows == [("POST", 200, network, did)]


async def test_no_write_to_request_log_fails(endorse, monkeypatch):
    real, failed = PoolConnectionProxy.execute, []

    async def recording(self, query, *args, **kw):
        try:
            return await real(self, query, *args, **kw)
        except asyncpg.PostgresError as e:
            if "request_log" in query:
                failed.append((type(e).__name__, str(e)))
            raise

    monkeypatch.setattr(PoolConnectionProxy, "execute", recording)
    r, *_ = await endorse()
    assert r.status_code == 200, r.text
    assert failed == []


async def test_the_journal_names_partner_and_endorsement(endorse, caplog):
    with caplog.at_level(logging.INFO, logger="moltrust"):
        r, key, did, target, _rows = await endorse()
    assert r.status_code == 200, r.text
    lines = [x.getMessage() for x in caplog.records
             if x.name == "moltrust" and r.json()["endorsement_id"] in x.getMessage()]
    assert len(lines) == 1, [x.getMessage() for x in caplog.records]
    for expected in (PARTNER, did, target):
        assert expected in lines[0]
    # Neither a piece of the key nor the address.
    assert key[:12] not in lines[0]
    assert V4 not in lines[0]


async def test_an_entry_that_fails_is_in_the_journal(app_with_lifespan, monkeypatch, caplog):
    import app.main as m
    monkeypatch.setattr(m.limiter, "enabled", False)
    real = PoolConnectionProxy.execute

    async def refusing(self, query, *args, **kw):
        if "INTO request_log" in query:
            raise asyncpg.UndefinedColumnError(f"refused, value was {args[3]}")
        return await real(self, query, *args, **kw)

    monkeypatch.setattr(PoolConnectionProxy, "execute", refusing)
    path = f"/no-such-route-{uuid.uuid4().hex[:8]}"
    transport = ASGITransport(app=app_with_lifespan, client=(V4, 40000))
    with caplog.at_level(logging.INFO, logger="moltrust"):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.get(path)
    assert r.status_code == 404            # the caller does not notice
    lines = [x for x in caplog.records if x.getMessage().startswith("request_log")]
    assert [(x.levelname, path in x.getMessage(), "UndefinedColumnError" in x.getMessage())
            for x in lines] == [("WARNING", True, True)]
    # The type of the error, not its text: that can carry values.
    assert V4_NET not in lines[0].getMessage()


async def test_an_entry_that_works_says_nothing(endorse, caplog):
    with caplog.at_level(logging.INFO, logger="moltrust"):
        r, *_ = await endorse()
    assert r.status_code == 200, r.text
    assert [x.getMessage() for x in caplog.records if x.getMessage().startswith("request_log")] == []
