"""A revocation raises exactly one agent_revoked, and a subscriber hears of it.

ops CAEP-REVOKE-EVENT, from the console report of the ADOPT round on
10.12.2026: caep_events refused agent_revoked, so no revocation since the
start of ADOPT-1-WATCH had an event. The CHECK was widened in #1150; this file
pins the whole path against the sandbox database:

- the revoke route writes one agent_revoked row, and a cascade that reaches an
  already revoked child, or a second write for the same revocation, adds none;
- a subscriber of the DID receives the revocation by webhook (signed) and by
  polling, both GET /caep/changes and GET /caep/pending;
- silence: a change that is not a revocation writes no agent_revoked, and the
  writer refuses agent_revoked for a DID that is not revoked.

Needs the API rig in tests/conftest.py.
"""
import datetime as dt
import json
import logging
import socket
import uuid

import pytest

from app import agent_watch as aw
from app import egress
from app.caep import emit_caep_event_logged

ADMIN = "test-admin-revoke-" + uuid.uuid4().hex[:8]
HOOK = "https://hooks.example.org/in"


@pytest.fixture(autouse=True)
def _env(monkeypatch, app_with_lifespan):
    import app.main as m
    from app.caep import _caep_limiter
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)
    _caep_limiter.reset()
    monkeypatch.setenv("ADMIN_KEY", ADMIN)
    # The webhook host resolves to a public address; nothing is ever connected,
    # delivery goes to the Receiver below.
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))])

    # A fixed score, so the only changes are the ones the test makes.
    async def score(did, conn):
        return {"score": 42.0, "withheld": False}
    monkeypatch.setattr(aw, "_default_score", score)
    monkeypatch.setattr(aw, "_grade", lambda s: "N/A" if s is None else "B")


class Receiver:
    """Stands in for egress.post; records what was sent."""

    def __init__(self):
        self.calls = []

    def __call__(self, url, body, headers):
        self.calls.append((url, body, headers))
        return egress.Response(status=200, body=b"", url=url)

    def for_did(self, did):
        return [(json.loads(b), h) for u, b, h in self.calls if json.loads(b)["did"] == did]


async def _rows(did, event_type="agent_revoked"):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        return await conn.fetch(
            "SELECT event_id, payload FROM caep_events WHERE did = $1 AND event_type = $2",
            did, event_type)


async def _cleanup(*dids):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        for t in ("caep_events", "agent_watch_subscriptions", "agent_watch_state",
                  "agent_watch_changes"):
            await conn.execute(f"DELETE FROM {t} WHERE did = ANY($1::text[])", list(dids))  # nosec B608 - fixed table names
        await conn.execute("DELETE FROM agent_delegations WHERE parent_did = ANY($1::text[]) "
                           "OR child_did = ANY($1::text[])", list(dids))


async def _watch(tmp_path, rx, now=None):
    from app.main import db_pool
    return await aw.run_once(db_pool, now or dt.datetime.now(dt.timezone.utc),
                             post_fn=rx, heartbeat=tmp_path / "hb.json")


# --- trigger: one event, both delivery paths --------------------------------

async def test_revocation_reaches_webhook_and_poll(async_client, credit_test_agent, tmp_path):
    did, key = await credit_test_agent()
    h = {"X-API-Key": key}
    try:
        r = await async_client.post("/caep/subscriptions", headers=h, json={"webhook_url": HOOK})
        assert r.status_code == 201, r.text
        sub = r.json()
        assert sub["baseline_taken"] is True
        r = await async_client.post("/caep/subscriptions", headers=h, json={"kinds": ["revocation"]})
        assert r.status_code == 201 and r.json()["delivery"] == "poll", r.text
        since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=1)

        r = await async_client.post("/identity/revoke", headers=h,
                                    json={"did": did, "reason": "caep-revoke-event test"})
        assert r.status_code == 200, r.text

        # exactly one event, with the revocation in its payload
        rows = await _rows(did)
        assert len(rows) == 1, len(rows)
        assert json.loads(rows[0]["payload"])["reason"] == "caep-revoke-event test"

        # webhook: one signed revocation change for this DID
        rx = Receiver()
        result = await _watch(tmp_path, rx)
        assert result.status in ("ok", "degraded"), result.detail()
        sent = rx.for_did(did)
        revs = [(b, hd) for b, hd in sent if b["kind"] == "revocation"]
        assert len(revs) == 1, sent
        body, headers = revs[0]
        assert body["type"] == aw.EVENT_TYPE and body["subscription_id"] == sub["id"]
        assert body["old"]["revoked"] is False and body["new"]["revoked"] is True
        assert body["new"]["reason"] == "caep-revoke-event test"
        raw = aw.encode(body)
        assert aw.verify_signature(sub["secret"], raw, headers[aw.SIGNATURE_HEADER],
                                   int(dt.datetime.now(dt.timezone.utc).timestamp()))

        # poll, watch side: the same change
        r = await async_client.get("/caep/changes", headers=h, params={"since": since.isoformat()})
        assert r.status_code == 200, r.text
        changes = [c for c in r.json()["changes"] if c["kind"] == "revocation"]
        assert len(changes) == 1 and changes[0]["new"]["revoked"] is True
        assert changes[0]["change_id"] == body["change_id"]

        # poll, CAEP side: the event itself
        r = await async_client.get(f"/caep/pending/{did}")
        assert r.status_code == 200, r.text
        assert [e["event_type"] for e in r.json()["events"]] == ["agent_revoked"]

        # a second run tells nobody again
        rx2 = Receiver()
        await _watch(tmp_path, rx2)
        assert rx2.for_did(did) == []
    finally:
        await _cleanup(did)


async def test_cascade_over_a_revoked_child_adds_no_second_event(async_client, credit_test_agent):
    parent, pkey = await credit_test_agent()
    child, ckey = await credit_test_agent()
    from app.main import db_pool
    try:
        async with db_pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO agent_delegations (parent_did, child_did) VALUES ($1, $2)",
                parent, child)
        r = await async_client.post("/identity/revoke", headers={"X-API-Key": ckey},
                                    json={"did": child, "reason": "child first"})
        assert r.status_code == 200, r.text
        assert len(await _rows(child)) == 1
        # the child's delegation is revoked with it; put it back to make the
        # cascade reach the child a second time
        async with db_pool.acquire() as conn:
            await conn.execute("UPDATE agent_delegations SET revoked_at = NULL "
                               "WHERE parent_did = $1 AND child_did = $2", parent, child)
        r = await async_client.post(f"/identity/revoke/{parent}", headers={"X-API-Key": pkey},
                                    json={"reason": "parent with cascade", "cascade": True})
        assert r.status_code == 200, r.text
        assert len(await _rows(parent)) == 1
        assert len(await _rows(child)) == 1, "cascade wrote a second agent_revoked for the child"
    finally:
        await _cleanup(parent, child)


async def test_second_write_for_the_same_revocation_returns_the_first(credit_test_agent):
    did, _ = await credit_test_agent()
    from app.main import db_pool
    try:
        async with db_pool.acquire() as conn:
            await conn.execute("UPDATE agents SET revoked_at = NOW(), revocation_reason = 'x' "
                               "WHERE did = $1", did)
            first = await emit_caep_event_logged(conn, did, "agent_revoked", {"n": 1})
            again = await emit_caep_event_logged(conn, did, "agent_revoked", {"n": 2})
        assert first and again == first
        assert len(await _rows(did)) == 1
        # reinstated and revoked again: a new revocation, a new event
        async with db_pool.acquire() as conn:
            await conn.execute("UPDATE agents SET revoked_at = NULL WHERE did = $1", did)
            await conn.execute("UPDATE agents SET revoked_at = NOW() + interval '1 second' "
                               "WHERE did = $1", did)
            third = await emit_caep_event_logged(conn, did, "agent_revoked", {"n": 3})
        assert third and third != first
        assert len(await _rows(did)) == 2
    finally:
        await _cleanup(did)


# --- silence ----------------------------------------------------------------

async def test_change_without_revocation_writes_no_agent_revoked(async_client, credit_test_agent,
                                                                  tmp_path):
    did, key = await credit_test_agent()
    h = {"X-API-Key": key}
    try:
        r = await async_client.post("/caep/subscriptions", headers=h, json={"webhook_url": HOOK})
        assert r.status_code == 201, r.text
        r = await async_client.post(f"/identity/agent-type/{did}", headers=h,
                                    json={"agent_class": "orchestrator"})
        assert r.status_code == 200, r.text
        assert len(await _rows(did, "agent_class_changed")) == 1
        assert await _rows(did) == []
        rx = Receiver()
        await _watch(tmp_path, rx)
        assert [b for b, _ in rx.for_did(did) if b["kind"] == "revocation"] == []
    finally:
        await _cleanup(did)


async def test_writer_refuses_agent_revoked_for_a_live_did(credit_test_agent, caplog):
    did, _ = await credit_test_agent()
    from app.main import db_pool
    try:
        async with db_pool.acquire() as conn:
            with caplog.at_level(logging.ERROR, logger="caep"):
                got = await emit_caep_event_logged(conn, did, "agent_revoked", {"t": 1})
        assert got is None
        assert await _rows(did) == []
        errors = [r for r in caplog.records if r.name == "caep" and r.levelno == logging.ERROR]
        assert len(errors) == 1 and did in errors[0].getMessage()
    finally:
        await _cleanup(did)
