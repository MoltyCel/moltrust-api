"""The settle result of a fantasy lineup is written once and records its writer.

settle_lineup only updates a row whose settled_at is NULL, and stores the
caller's DID in settled_by. A second settle on the same commitment is refused
(409 on the route, False from the function) and leaves the first result and
its writer in place.
"""
import datetime
import hashlib
import json
import uuid

import pytest


@pytest.fixture(autouse=True)
def _no_rate_limit(monkeypatch):
    import app.main as m
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)


async def _lineup(agent_did: str) -> str:
    """Insert one unsettled lineup for ``agent_did``; return its commitment hash."""
    from app.main import db_pool
    commitment_hash = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
    start = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1)
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO fantasy_lineups (agent_did, contest_id, platform, sport, "
            "contest_start, lineup, lineup_hash, commitment_hash) "
            "VALUES ($1, $2, 'custom', 'custom', $3, $4::jsonb, $5, $6)",
            agent_did, f"test-contest-{uuid.uuid4().hex[:12]}", start,
            json.dumps({"qb": "x"}), "0" * 64, commitment_hash,
        )
    return commitment_hash


async def _row(commitment_hash: str):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT actual_score, settled_at, settled_by FROM fantasy_lineups "
            "WHERE commitment_hash = $1", commitment_hash)


async def _drop(commitment_hash: str):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        await conn.execute("DELETE FROM fantasy_lineups WHERE commitment_hash = $1",
                           commitment_hash)


async def test_settle_records_writer_and_refuses_a_second_write(async_client, credit_test_agent):
    owner_did, owner_key = await credit_test_agent(balance=1000)
    h = await _lineup(owner_did)
    try:
        r1 = await async_client.patch(
            f"/sports/fantasy/lineups/settle/{h}", json={"actual_score": 101.5},
            headers={"X-API-Key": owner_key})
        assert r1.status_code == 200, r1.text[:200]
        row = await _row(h)
        assert row["settled_by"] == owner_did
        assert row["actual_score"] == 101.5
        settled_at = row["settled_at"]
        assert settled_at is not None

        r2 = await async_client.patch(
            f"/sports/fantasy/lineups/settle/{h}", json={"actual_score": 3.0},
            headers={"X-API-Key": owner_key})
        assert r2.status_code == 409, r2.text[:200]
        row = await _row(h)
        assert row["settled_by"] == owner_did
        assert row["actual_score"] == 101.5
        assert row["settled_at"] == settled_at
    finally:
        await _drop(h)


async def test_settle_lineup_is_write_once(app_with_lifespan, credit_test_agent):
    """The guarantee sits in the UPDATE, not only in the route's pre-check:
    a second call that skips the pre-check still changes nothing."""
    from app.main import db_pool
    from app.fantasy import settle_lineup

    owner_did, _ = await credit_test_agent(balance=1000)
    h = await _lineup(owner_did)
    try:
        async with db_pool.acquire() as conn:
            assert await settle_lineup(conn, h, 10.0, 1, 100, 5.0, 99.0,
                                       settled_by="did:moltrust:aaaaaaaaaaaaaaaa")
            assert not await settle_lineup(conn, h, 0.0, None, None, None, None,
                                           settled_by="did:moltrust:bbbbbbbbbbbbbbbb")
        row = await _row(h)
        assert row["settled_by"] == "did:moltrust:aaaaaaaaaaaaaaaa"
        assert row["actual_score"] == 10.0
    finally:
        await _drop(h)


async def test_settled_by_column_is_nullable(app_with_lifespan):
    """Rows settled before the column existed keep NULL; nothing is backfilled."""
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        nullable = await conn.fetchval(
            "SELECT is_nullable FROM information_schema.columns "
            "WHERE table_name = 'fantasy_lineups' AND column_name = 'settled_by'")
    assert nullable == "YES"
