"""Forcing a trust score recompute takes the admin key (ops FIX-ASVS-6, ASVS V3.5.3).

GET /swarm/propagate/{did} deleted the DID's trust_score_cache row and
recomputed the score for anybody, without a key and without a rate limit. Each
test here puts a marker row in the cache, valid for an hour, and looks at what
the call left of it.

Needs the API rig in tests/conftest.py (sandbox database).
"""
import uuid

import pytest

ADMIN = "test-admin-propagate-" + uuid.uuid4().hex[:8]
MARKER_SCORE = 12.5
SEED_SCORE = 85.0


@pytest.fixture(autouse=True)
def _env(monkeypatch, app_with_lifespan):
    import app.main as m
    monkeypatch.setenv("ADMIN_KEY", ADMIN)
    m.limiter.reset()
    yield
    m.limiter.reset()


@pytest.fixture
async def cached_did(app_with_lifespan):
    """An agent whose cached score is MARKER_SCORE; a recompute gives SEED_SCORE."""
    from app.main import db_pool
    did = f"did:moltrust:{uuid.uuid4().hex[:16]}"
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO agents (did, display_name, platform, agent_type) "
            "VALUES ($1, $2, 'test', 'external')", did, f"pw-{did[-8:]}")
        await conn.execute(
            "INSERT INTO swarm_seeds (did, base_score) VALUES ($1, $2)", did, SEED_SCORE)
        await conn.execute(
            "INSERT INTO trust_score_cache (did, score, endorser_count, sybil_penalty, "
            "computed_at, cache_valid_until) "
            "VALUES ($1, $2, 0, 0, now(), now() + interval '1 hour')", did, MARKER_SCORE)
    yield did
    async with db_pool.acquire() as conn:
        for table in ("trust_score_cache", "swarm_seeds", "agents"):
            await conn.execute(f"DELETE FROM {table} WHERE did = $1", did)


async def _cached_score(did):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        return await conn.fetchval("SELECT score FROM trust_score_cache WHERE did = $1", did)


async def test_get_without_a_login_leaves_the_cache_row(async_client, cached_did):
    r = await async_client.get(f"/swarm/propagate/{cached_did}")
    assert await _cached_score(cached_did) == MARKER_SCORE, "an anonymous GET replaced the cached score"
    assert r.status_code == 405, f"{r.status_code} {r.text[:200]}"


@pytest.mark.parametrize("headers", [{}, {"x-admin-key": "wrong"}, {"x-admin-key": ""}])
async def test_post_without_the_admin_key_is_refused(async_client, cached_did, headers):
    r = await async_client.post(f"/swarm/propagate/{cached_did}", headers=headers)
    assert r.status_code == 403, f"{r.status_code} {r.text[:200]}"
    assert await _cached_score(cached_did) == MARKER_SCORE


async def test_an_agent_key_is_not_the_admin_key(async_client, cached_did, credit_test_agent):
    _, key = await credit_test_agent()
    r = await async_client.post(f"/swarm/propagate/{cached_did}", headers={"X-API-Key": key})
    assert r.status_code == 403, f"{r.status_code} {r.text[:200]}"
    assert await _cached_score(cached_did) == MARKER_SCORE


async def test_no_admin_key_configured_refuses_everybody(async_client, cached_did, monkeypatch):
    monkeypatch.delenv("ADMIN_KEY")
    r = await async_client.post(f"/swarm/propagate/{cached_did}", headers={"x-admin-key": ADMIN})
    assert r.status_code == 403, f"{r.status_code} {r.text[:200]}"
    assert await _cached_score(cached_did) == MARKER_SCORE


async def test_post_with_the_admin_key_recomputes(async_client, cached_did):
    r = await async_client.post(f"/swarm/propagate/{cached_did}", headers={"x-admin-key": ADMIN})
    assert r.status_code == 200, f"{r.status_code} {r.text[:200]}"
    assert r.json()["recomputed"] is True
    assert r.json()["trust_score"] == SEED_SCORE
    assert await _cached_score(cached_did) == SEED_SCORE


async def test_the_recompute_is_rate_limited(async_client, cached_did):
    url, headers = f"/swarm/propagate/{cached_did}", {"x-admin-key": ADMIN}
    codes = [(await async_client.post(url, headers=headers)).status_code for _ in range(11)]
    assert codes == [200] * 10 + [429]


async def test_the_admin_route_is_not_in_the_public_openapi(async_client):
    paths = (await async_client.get("/openapi.json")).json()["paths"]
    assert "/swarm/stats" in paths
    assert not [p for p in paths if p.startswith("/swarm/propagate")]
