"""No route hands out the raw value of trust_score_cache (ops DEFEKT-SPIFFE-SCORE-1223).

The cache stores a withheld score as -1.0 and keeps a row after its validity
period. compute_phase2_score translates the one and recomputes the other. GET
/identity/spiffe/{uri} and GET /attestations/{id} read the column themselves:
an agent with too few endorsers was shown there with -1.0 and grade F, and an
expired score was handed out as current. Seen on production on 23.12.2026.

Invariant: docs/invariants/c-score-cache-read-through.yaml.
Needs the API rig in tests/conftest.py (sandbox database).
"""
import datetime
import uuid

import pytest

SEED_SCORE = 85.0
HOUR = datetime.timedelta(hours=1)


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


@pytest.fixture(autouse=True)
def _no_rate_limit(app_with_lifespan, monkeypatch):
    from app.main import limiter
    monkeypatch.setattr(limiter, "enabled", False)


@pytest.fixture
async def agent(app_with_lifespan):
    """Factory: agent(seed=..., cached=(score, valid_until)) -> DID with a SPIFFE binding.

    Without a seed the DID has no endorsers, so its score is withheld.
    """
    from app.main import db_pool
    made: list[str] = []

    async def _make(seed: bool = False, cached: tuple | None = None) -> str:
        did = f"did:moltrust:{uuid.uuid4().hex[:16]}"
        made.append(did)
        async with db_pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO agents (did, display_name, platform, agent_type) "
                "VALUES ($1, $2, 'test', 'external')", did, f"sc-{did[-8:]}")
            await conn.execute(
                "INSERT INTO spiffe_bindings (spiffe_uri, did, bound_by) VALUES ($1, $2, $2)",
                _uri(did), did)
            if seed:
                await conn.execute(
                    "INSERT INTO swarm_seeds (did, base_score) VALUES ($1, $2)", did, SEED_SCORE)
            if cached:
                score, valid_until = cached
                await conn.execute(
                    "INSERT INTO trust_score_cache (did, score, endorser_count, computed_at, "
                    "cache_valid_until) VALUES ($1, $2, 0, $3, $4)",
                    did, score, valid_until - HOUR, valid_until)
        return did

    yield _make

    async with db_pool.acquire() as conn:
        for did in made:
            for statement in ("DELETE FROM spiffe_bindings WHERE did = $1",
                              "DELETE FROM caep_events WHERE did = $1",
                              "DELETE FROM trust_score_cache WHERE did = $1",
                              "DELETE FROM swarm_seeds WHERE did = $1",
                              "DELETE FROM agents WHERE did = $1"):
                await conn.execute(statement, did)


def _uri(did: str) -> str:
    return f"spiffe://test.local/score/{did[-16:]}"


async def _spiffe(client, did):
    r = await client.get(f"/identity/spiffe/{_uri(did)}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["moltrust_did"] == did
    return body["trust_score"], body["grade"], body


async def _attestation(client, did):
    r = await client.get(f"/attestations/{did[-16:]}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["did"] == did
    return body["value"], body["grade"], body


ROUTES = pytest.mark.parametrize("ask", [_spiffe, _attestation], ids=["spiffe", "attestation"])


@ROUTES
async def test_a_withheld_score_is_not_a_failing_grade(async_client, agent, ask):
    did = await agent(cached=(-1.0, _now() + HOUR))
    score, grade, body = await ask(async_client, did)
    assert (score, grade) == (None, "N/A")
    assert body["withheld"] is True


@ROUTES
async def test_a_withheld_score_in_an_expired_row(async_client, agent, ask):
    did = await agent(cached=(-1.0, _now() - HOUR))
    score, grade, body = await ask(async_client, did)
    assert (score, grade) == (None, "N/A")
    assert body["withheld"] is True


@ROUTES
@pytest.mark.parametrize("stale", [12.0, -1.0, 99.0])
async def test_an_expired_score_is_computed_again(async_client, agent, ask, stale):
    did = await agent(seed=True, cached=(stale, _now() - HOUR))
    score, grade, body = await ask(async_client, did)
    assert (score, grade) == (SEED_SCORE, "A")
    assert body["withheld"] is False


@ROUTES
@pytest.mark.parametrize("stored, grade", [(62.5, "B"), (0.0, "F")])
async def test_a_score_within_its_validity_is_handed_out(async_client, agent, ask, stored, grade):
    """0.0 is a score. It stays a 0 with grade F and is not taken for a withheld one."""
    did = await agent(seed=True, cached=(stored, _now() + HOUR))
    got, got_grade, body = await ask(async_client, did)
    assert (got, got_grade) == (stored, grade)
    assert body["withheld"] is False


async def test_the_lookup_agrees_with_the_score_route(async_client, agent):
    for did in (await agent(), await agent(seed=True)):
        want = (await async_client.get(f"/skill/trust-score/{did}")).json()
        for ask in (_spiffe, _attestation):
            score, grade, body = await ask(async_client, did)
            assert (score, grade, body["withheld"]) == (
                want["trust_score"], want["grade"], want["withheld"])


@pytest.mark.parametrize("valid_for", [HOUR / 2, -HOUR], ids=["valid row", "expired row"])
async def test_an_attestation_ends_with_the_score_it_states(async_client, agent, valid_for):
    """expires_at was the time of the call plus an hour, whatever the score's own validity."""
    from app.main import db_pool
    did = await agent(seed=True, cached=(SEED_SCORE, _now() + valid_for))
    _, _, body = await _attestation(async_client, did)
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT computed_at, cache_valid_until FROM trust_score_cache WHERE did = $1", did)
    assert row["cache_valid_until"] > _now()
    assert datetime.datetime.fromisoformat(body["issued_at"]) == row["computed_at"]
    assert datetime.datetime.fromisoformat(body["expires_at"]) == row["cache_valid_until"]


async def test_an_unknown_attestation_is_404_and_leaves_no_row(async_client):
    from app.main import db_pool
    tail = uuid.uuid4().hex[:16]
    r = await async_client.get(f"/attestations/{tail}")
    assert r.status_code == 404
    async with db_pool.acquire() as conn:
        assert await conn.fetchval(
            "SELECT count(*) FROM trust_score_cache WHERE did = $1", f"did:moltrust:{tail}") == 0
