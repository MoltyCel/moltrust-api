"""Each identity route that raises a CAEP event leaves exactly one row in caep_events.

agent_class_changed, agent_revoked, agent_unrevoked, key_rotated, spiffe_bound
and spiffe_unbound, each through its route against the sandbox database, with
test agents (platform 'test', nothing anchored). Then the write helper: a
failed write is logged and does not abort the caller's transaction. Then the
type list in app/caep.py against the migration, and both probes for
scripts/check_caep_single_writer.py.

Needs the API rig in tests/conftest.py.
"""
import logging
import re
import uuid
from pathlib import Path

import pytest

from app.caep import EVENT_TYPES, emit_caep_event_logged, ensure_event_types
from app.key_rotation import rotation_payload
from scripts import check_caep_single_writer as checker
from tests.test_identity_revoke_rotate import _agent_with_key, _b64url, _cleanup_history, _key
from tests.svid_rig import CA, TRUST_DOMAIN, configure, make_svid, sign
from tests.test_spiffe_bind_proof import _challenge, _cleanup

ROOT = Path(__file__).resolve().parent.parent
ADMIN = "test-admin-caep-" + uuid.uuid4().hex[:8]


@pytest.fixture(autouse=True)
def _env(monkeypatch, app_with_lifespan):
    import app.main as m
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)
    monkeypatch.setenv("ADMIN_KEY", ADMIN)


async def _events(did: str, event_type: str):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        return await conn.fetch(
            "SELECT event_type, payload, expires_at > created_at AS ttl_ok "
            "FROM caep_events WHERE did = $1 AND event_type = $2", did, event_type)


async def _drop_events(*dids):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        await conn.execute("DELETE FROM caep_events WHERE did = ANY($1::text[])", list(dids))


def _one(rows, event_type):
    assert len(rows) == 1, f"{event_type}: {len(rows)} rows"
    assert rows[0]["event_type"] == event_type and rows[0]["ttl_ok"]


# --- one test per event type, through the route --------------------------

async def test_agent_class_changed(async_client, credit_test_agent):
    did, key = await credit_test_agent()
    try:
        r = await async_client.post(f"/identity/agent-type/{did}", json={"agent_class": "orchestrator"},
                                    headers={"X-API-Key": key})
        assert r.status_code == 200, r.text
        _one(await _events(did, "agent_class_changed"), "agent_class_changed")
    finally:
        await _drop_events(did)


async def test_agent_revoked(async_client, credit_test_agent):
    did, key = await credit_test_agent()
    try:
        r = await async_client.post("/identity/revoke", json={"did": did, "reason": "caep test"},
                                    headers={"X-API-Key": key})
        assert r.status_code == 200, r.text
        _one(await _events(did, "agent_revoked"), "agent_revoked")
    finally:
        await _drop_events(did)


async def test_agent_unrevoked(async_client, credit_test_agent):
    did, key = await credit_test_agent()
    _, other_key = await credit_test_agent()
    try:
        r = await async_client.post("/identity/revoke", json={"did": did, "reason": "caep test"},
                                    headers={"X-API-Key": key})
        assert r.status_code == 200, r.text
        r = await async_client.post(f"/identity/unrevoke/{did}",
                                    headers={"X-API-Key": other_key, "x-admin-key": ADMIN})
        assert r.status_code == 200, r.text
        _one(await _events(did, "agent_unrevoked"), "agent_unrevoked")
    finally:
        await _drop_events(did)


async def test_key_rotated(async_client, credit_test_agent):
    did, api_key, sk, pk = await _agent_with_key(credit_test_agent)
    try:
        _, new = _key()
        sig = _b64url(sk.sign(rotation_payload(did, pk.hex(), new.hex())))
        r = await async_client.post("/identity/rotate-key", headers={"X-API-Key": api_key},
                                    json={"did": did, "new_public_key": _b64url(new), "signature": sig})
        assert r.status_code == 200, r.text
        _one(await _events(did, "key_rotated"), "key_rotated")
    finally:
        await _cleanup_history(did)
        await _drop_events(did)


@pytest.fixture
def ca(monkeypatch, tmp_path):
    ca = CA()
    configure(monkeypatch, tmp_path, {TRUST_DOMAIN: [ca]})
    return ca


async def _bind(client, did, api_key, ca):
    uri = f"spiffe://test.local/caep/{uuid.uuid4().hex[:12]}"
    ch = await _challenge(client, api_key, uri, did)
    key, svid = make_svid(uri, ca=ca)
    r = await client.post("/identity/spiffe/bind", json={
        "spiffe_uri": uri, "did": did, "nonce": ch["nonce"], "svid": svid,
        "signature": sign(key, ch["message"].encode())}, headers={"X-API-Key": api_key})
    assert r.status_code == 200, r.text
    return uri


async def test_spiffe_bound(async_client, credit_test_agent, ca):
    did, api_key = await credit_test_agent()
    uri = None
    try:
        uri = await _bind(async_client, did, api_key, ca)
        _one(await _events(did, "spiffe_bound"), "spiffe_bound")
    finally:
        if uri:
            await _cleanup(uri)
        await _drop_events(did)


async def test_spiffe_unbound_is_raised_for_the_bound_did(async_client, credit_test_agent, ca):
    did, api_key = await credit_test_agent()
    uri = None
    try:
        uri = await _bind(async_client, did, api_key, ca)
        r = await async_client.delete(f"/identity/spiffe/bind/{uri.removeprefix('spiffe://')}",
                                      headers={"X-API-Key": api_key, "x-admin-key": ADMIN})
        assert r.status_code == 200, r.text
        rows = await _events(did, "spiffe_unbound")
        _one(rows, "spiffe_unbound")
        assert uri in str(rows[0]["payload"])
    finally:
        if uri:
            await _cleanup(uri)
        await _drop_events(did)


# --- the write helper ------------------------------------------------------

async def test_failed_write_is_logged_and_leaves_the_transaction_usable(credit_test_agent, caplog):
    """An event type the CHECK refuses: None back, one ERROR line naming DID and
    type, and the caller's transaction goes on and commits."""
    from app.main import db_pool
    did, _ = await credit_test_agent()
    try:
        async with db_pool.acquire() as conn:
            async with conn.transaction():
                with caplog.at_level(logging.ERROR, logger="caep"):
                    got = await emit_caep_event_logged(conn, did, "not_a_type", {})
                assert got is None
                assert await conn.fetchval("SELECT 1") == 1
        errors = [r for r in caplog.records if r.name == "caep" and r.levelno == logging.ERROR]
        assert len(errors) == 1 and did in errors[0].getMessage() and "not_a_type" in errors[0].getMessage()
    finally:
        await _drop_events(did)


async def test_successful_write_logs_nothing(credit_test_agent, caplog):
    did, _ = await credit_test_agent()
    try:
        from app.main import db_pool
        async with db_pool.acquire() as conn:
            with caplog.at_level(logging.ERROR, logger="caep"):
                # not agent_revoked: that one needs a revoked DID
                # (tests/test_caep_revoke_event.py)
                got = await emit_caep_event_logged(conn, did, "agent_class_changed", {"t": 1})
        assert got and got.startswith("evt_")
        assert not [r for r in caplog.records if r.name == "caep" and r.levelno >= logging.ERROR]
    finally:
        await _drop_events(did)


# --- type list and table agree ---------------------------------------------

async def test_the_table_takes_every_event_type_after_a_start(app_with_lifespan):
    from app.main import db_pool
    read = "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'caep_events_event_type_check'"
    async with db_pool.acquire() as conn:
        assert tuple(re.findall(r"'([a-z_]+)'", await conn.fetchval(read))) == EVENT_TYPES
        # From the list of the migration, as production had it on 2026-12-25.
        await conn.execute((ROOT / "migrations" / "2026-12-13_caep_event_types.sql").read_text())
        assert "credential_revoked" not in await conn.fetchval(read)
        await ensure_event_types(conn)
        assert tuple(re.findall(r"'([a-z_]+)'", await conn.fetchval(read))) == EVENT_TYPES


# --- scripts/check_caep_single_writer.py ----------------------------------

def test_checker_is_silent_on_the_repo():
    assert checker.findings() == []


def test_checker_finds_a_direct_insert(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "caep.py").write_text('Q = "INSERT INTO caep_events (did) VALUES ($1)"\n')
    (tmp_path / "app" / "x.py").write_text(
        'Q = """insert   into caep_events (did, event_type) VALUES ($1, $2)"""\n'
        'R = "SELECT * FROM caep_events"\n')
    found = checker.findings(tmp_path)
    assert len(found) == 1 and found[0].startswith("app/x.py:1:")
