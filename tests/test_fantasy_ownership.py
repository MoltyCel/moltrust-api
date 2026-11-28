"""Fantasy settle and history answer only to the lineup's own agent or admin.

verify_api_key only says "this is a platform key". Before this file the settle
route wrote results into any lineup whose hash the caller knew (hashes are public
through /sports/fantasy/lineups/verify), and the history route returned any
agent's lineups. Rows are written straight into fantasy_lineups: the commit route
would archive a credential and try to anchor, neither of which these tests need.
"""
import datetime
import hashlib
import json
import uuid

import pytest

ADMIN = "test-admin-fantasy-" + uuid.uuid4().hex[:8]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    import app.main as m
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)
    # app/sign_guard.py compares x-admin-key with ADMIN_KEY at call time.
    monkeypatch.setenv("ADMIN_KEY", ADMIN)


async def _lineup(agent_did: str) -> str:
    from app.main import db_pool
    h = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO fantasy_lineups (agent_did, contest_id, platform, sport, contest_start, "
            "lineup, lineup_hash, commitment_hash) VALUES ($1, $2, 'test', 'nfl', $3, $4, $5, $6)",
            agent_did, f"tc-contest-{h[:8]}",
            datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=2),
            json.dumps({"qb": "tc"}), h, h,
        )
    return h


async def _row(h: str):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT settled_at, actual_score FROM fantasy_lineups WHERE commitment_hash = $1", h)


async def _drop(h: str):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        await conn.execute("DELETE FROM fantasy_lineups WHERE commitment_hash = $1", h)


BODY = {"actual_score": 999.0, "rank": 1, "total_entries": 1, "prize_usd": 99999.0, "percentile": 100.0}


async def test_settle_with_foreign_key_is_403(async_client, credit_test_agent):
    owner_did, _ = await credit_test_agent()
    _, attacker_key = await credit_test_agent()
    h = await _lineup(owner_did)
    try:
        r = await async_client.patch(f"/sports/fantasy/lineups/settle/{h}", json=BODY,
                                     headers={"X-API-Key": attacker_key})
        assert r.status_code == 403, f"{r.status_code} {r.text[:200]}"
        row = await _row(h)
        assert row["settled_at"] is None and row["actual_score"] is None
    finally:
        await _drop(h)


async def test_settle_with_own_key_still_works(async_client, credit_test_agent):
    owner_did, owner_key = await credit_test_agent()
    h = await _lineup(owner_did)
    try:
        r = await async_client.patch(f"/sports/fantasy/lineups/settle/{h}",
                                     json={"actual_score": 151.5, "rank": 3},
                                     headers={"X-API-Key": owner_key})
        assert r.status_code == 200, f"{r.status_code} {r.text[:200]}"
        row = await _row(h)
        assert row["settled_at"] is not None and row["actual_score"] == 151.5
    finally:
        await _drop(h)


async def test_settle_with_admin_key_works(async_client, credit_test_agent):
    owner_did, _ = await credit_test_agent()
    _, other_key = await credit_test_agent()
    h = await _lineup(owner_did)
    try:
        r = await async_client.patch(f"/sports/fantasy/lineups/settle/{h}",
                                     json={"actual_score": 120.0},
                                     headers={"X-API-Key": other_key, "x-admin-key": ADMIN})
        assert r.status_code == 200, f"{r.status_code} {r.text[:200]}"
    finally:
        await _drop(h)


async def test_settle_lineup_with_wrong_agent_did_changes_no_row(credit_test_agent):
    from app.fantasy import settle_lineup
    from app.main import db_pool
    owner_did, _ = await credit_test_agent()
    other_did, _ = await credit_test_agent()
    h = await _lineup(owner_did)
    try:
        async with db_pool.acquire() as conn:
            ok = await settle_lineup(conn, h, other_did, 999.0, 1, 1, 99999.0, 100.0)
        assert ok is False
        row = await _row(h)
        assert row["settled_at"] is None and row["actual_score"] is None
    finally:
        await _drop(h)


async def test_history_with_foreign_key_is_403(async_client, credit_test_agent):
    owner_did, _ = await credit_test_agent()
    _, attacker_key = await credit_test_agent()
    r = await async_client.get(f"/sports/fantasy/history/{owner_did}",
                               headers={"X-API-Key": attacker_key})
    assert r.status_code == 403, f"{r.status_code} {r.text[:200]}"


async def test_history_foreign_and_unknown_did_look_the_same(async_client, credit_test_agent):
    owner_did, _ = await credit_test_agent()
    _, attacker_key = await credit_test_agent()
    foreign = await async_client.get(f"/sports/fantasy/history/{owner_did}",
                                     headers={"X-API-Key": attacker_key})
    ghost = await async_client.get("/sports/fantasy/history/did:moltrust:" + "e" * 16,
                                   headers={"X-API-Key": attacker_key})
    assert foreign.status_code == ghost.status_code == 403
    assert foreign.json() == ghost.json()


async def test_history_own_and_admin_still_work(async_client, credit_test_agent):
    owner_did, owner_key = await credit_test_agent()
    _, other_key = await credit_test_agent()
    own = await async_client.get(f"/sports/fantasy/history/{owner_did}",
                                 headers={"X-API-Key": owner_key})
    assert own.status_code == 200, f"{own.status_code} {own.text[:200]}"
    adm = await async_client.get(f"/sports/fantasy/history/{owner_did}",
                                 headers={"X-API-Key": other_key, "x-admin-key": ADMIN})
    assert adm.status_code == 200, f"{adm.status_code} {adm.text[:200]}"
