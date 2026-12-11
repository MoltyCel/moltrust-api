"""ops AUTHZ-7 — GET /sports/predictions/history/{did} answers only the owner.

The history lists every prediction of an agent, open ones included, before
their event starts. verify_api_key only says "this is a platform key", so any
key could read any agent's open predictions. The route now goes through
_require_did_owner_or_admin (app/sign_guard.py), like GET /sports/fantasy/history,
and refuses a foreign path DID with 403 unless the admin key is present.
A single commitment stays public through GET /sports/predictions/verify/{commitment_hash}.
"""
import datetime
import hashlib
import uuid

import pytest

from app.sign_guard import NOT_OWNER_DETAIL

ADMIN = "authz7-admin-" + uuid.uuid4().hex


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    import app.main as m
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)
    monkeypatch.setenv("ADMIN_KEY", ADMIN)


async def _commit(did: str) -> tuple[str, str]:
    """One open prediction for ``did``, written directly (no anchor, no gas)."""
    from app.main import db_pool
    from app.sports import insert_prediction
    event_id = f"test-evt-{uuid.uuid4().hex[:12]}"
    start = (datetime.datetime.now(datetime.timezone.utc)
             + datetime.timedelta(days=3)).isoformat()
    h = hashlib.sha256(f"{did}|{event_id}".encode()).hexdigest()
    async with db_pool.acquire() as conn:
        await insert_prediction(conn, did, event_id, {"winner": "home"}, start, h, None)
    return event_id, h


async def _cleanup(event_id: str):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        await conn.execute("DELETE FROM sports_predictions WHERE event_id = $1", event_id)


async def test_history_of_a_foreign_did_is_refused(async_client, credit_test_agent):
    owner_did, owner_key = await credit_test_agent(balance=1000)
    _, other_key = await credit_test_agent(balance=1000)
    event_id, h = await _commit(owner_did)
    path = f"/sports/predictions/history/{owner_did}"
    try:
        r = await async_client.get(path, headers={"X-API-Key": other_key})
        assert r.status_code == 403, r.text
        assert r.json()["detail"] == NOT_OWNER_DETAIL
        assert h not in r.text

        r = await async_client.get(path, headers={"X-API-Key": owner_key})
        assert r.status_code == 200, r.text
        assert [p["commitment_hash"] for p in r.json()["predictions"]] == [h]

        r = await async_client.get(
            path, headers={"X-API-Key": other_key, "X-Admin-Key": ADMIN})
        assert r.status_code == 200, r.text
        assert r.json()["agent_did"] == owner_did

        r = await async_client.get(
            path, headers={"X-API-Key": other_key, "X-Admin-Key": "wrong"})
        assert r.status_code == 403, r.text

        # The single commitment stays public by hash.
        r = await async_client.get(f"/sports/predictions/verify/{h}")
        assert r.status_code == 200, r.text
    finally:
        await _cleanup(event_id)


async def test_foreign_key_learns_nothing_about_unknown_dids(async_client, credit_test_agent):
    """Owner check comes before the existence check: an unregistered DID gives
    the same 403 as a registered foreign one, not 404."""
    _, key = await credit_test_agent(balance=1000)
    unknown = f"did:moltrust:{uuid.uuid4().hex[:16]}"
    r = await async_client.get(
        f"/sports/predictions/history/{unknown}", headers={"X-API-Key": key})
    assert r.status_code == 403, r.text


async def test_openapi_states_the_owner_rule(async_client):
    """The route description is the public statement of the rule."""
    r = await async_client.get("/openapi.json")
    assert r.status_code == 200
    desc = r.json()["paths"]["/sports/predictions/history/{did}"]["get"]["description"]
    assert "the path DID must be the DID of the calling API key" in desc, desc
    assert "/sports/predictions/verify/{commitment_hash}" in desc, desc
