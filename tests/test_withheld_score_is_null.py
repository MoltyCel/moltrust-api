"""A withheld score is null, never 0.0 (ops DEFEKT-SCORE-NULL-1223).

compute_phase2_score answers None for an agent with too few endorsers. GET
/x402/verify and GET /a2a/agent-card/{did} made 0.0 of it, the worst score
there is, and /x402/verify answered 0.0 as well when the score could not be
computed at all. Seen on production on 23.12.2026.

Invariant: docs/invariants/c-score-cache-read-through.yaml.
Needs the API rig in tests/conftest.py (sandbox database).
"""
import datetime
import uuid

import asyncpg
import pytest
from httpx import ASGITransport, AsyncClient

SEED_SCORE = 85.0
HOUR = datetime.timedelta(hours=1)


@pytest.fixture(autouse=True)
def _no_rate_limit(app_with_lifespan, monkeypatch):
    from app.main import limiter
    monkeypatch.setattr(limiter, "enabled", False)


@pytest.fixture
async def agent(app_with_lifespan):
    """Factory: agent(cached=..., wallet=..., revoked=...) -> DID.

    cached is the value of a cache row within its validity, -1.0 for a withheld
    score. Without it the DID has no endorsers and the score is withheld too.
    """
    from app.main import db_pool
    made: list[str] = []

    async def _make(cached: float | None = None, wallet: bool = False, revoked: bool = False) -> str:
        did = f"did:moltrust:{uuid.uuid4().hex[:16]}"
        made.append(did)
        async with db_pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO agents (did, display_name, platform, agent_type) "
                "VALUES ($1, $2, 'test', 'external')", did, f"wn-{did[-8:]}")
            if wallet:
                await conn.execute(
                    "UPDATE agents SET wallet_address = $2, wallet_chain = 'base', "
                    "wallet_bound_at = now() WHERE did = $1", did, "0x" + uuid.uuid4().hex + "00000000")
            if revoked:
                await conn.execute("UPDATE agents SET revoked_at = now(), "
                                   "revocation_reason = 'test: revoked' WHERE did = $1", did)
            if cached is not None:
                now = datetime.datetime.now(datetime.timezone.utc)
                await conn.execute(
                    "INSERT INTO trust_score_cache (did, score, endorser_count, computed_at, "
                    "cache_valid_until) VALUES ($1, $2, 0, $3, $4)", did, cached, now, now + HOUR)
        return did

    yield _make

    async with db_pool.acquire() as conn:
        for did in made:
            for statement in ("DELETE FROM x402_verify_calls WHERE queried_did = $1",
                              "DELETE FROM caep_events WHERE did = $1",
                              "DELETE FROM trust_score_cache WHERE did = $1",
                              "DELETE FROM agents WHERE did = $1"):
                await conn.execute(statement, did)


async def _payment(client, did):
    r = await client.get("/x402/verify", params={"did": did})
    assert r.status_code == 200, r.text
    body = r.json()
    return body["trust_score"], body.get("withheld")


async def _card(client, did):
    r = await client.get(f"/a2a/agent-card/{did}")
    assert r.status_code == 200, r.text
    trust = r.json()["trust"]
    return trust["score"], trust.get("withheld")


async def _logged(did):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT result_payment_ready, result_trust_score FROM x402_verify_calls "
            "WHERE queried_did = $1", did)
    return [tuple(r) for r in rows]


ROUTES = pytest.mark.parametrize("ask", [_payment, _card], ids=["x402", "card"])
WALLET = pytest.mark.parametrize("wallet", [True, False], ids=["wallet", "no wallet"])


@ROUTES
@WALLET
@pytest.mark.parametrize("cached", [-1.0, None], ids=["cached", "computed"])
async def test_a_withheld_score_is_null(async_client, agent, ask, wallet, cached):
    did = await agent(cached=cached, wallet=wallet)
    assert await ask(async_client, did) == (None, True)


@ROUTES
@WALLET
@pytest.mark.parametrize("stored", [62.5, SEED_SCORE, 0.0])
async def test_a_score_is_handed_out_as_it_is(async_client, agent, ask, wallet, stored):
    """0.0 is a score. It stays a 0 and is not taken for a withheld one."""
    did = await agent(cached=stored, wallet=wallet)
    score, withheld = await ask(async_client, did)
    assert score == stored and isinstance(score, float)
    assert withheld is False


async def test_both_routes_agree_with_the_score_route(async_client, agent):
    for did in (await agent(), await agent(cached=0.0), await agent(cached=71.0)):
        want = (await async_client.get(f"/skill/trust-score/{did}")).json()
        for ask in (_payment, _card):
            assert await ask(async_client, did) == (want["trust_score"], want["withheld"])


@WALLET
@pytest.mark.parametrize("cached, stored", [(-1.0, None), (0.0, 0.0), (62.5, 62.5)])
async def test_the_call_log_holds_what_was_answered(async_client, agent, wallet, cached, stored):
    did = await agent(cached=cached, wallet=wallet)
    await _payment(async_client, did)
    assert await _logged(did) == [(wallet, stored)]


async def test_a_revoked_agent_is_revoked_and_not_withheld(async_client, agent):
    did = await agent(cached=62.5, wallet=True, revoked=True)
    assert await _payment(async_client, did) == (None, False)
    assert await _card(async_client, did) == (0.0, False)


@WALLET
@pytest.mark.parametrize("error, status", [
    (asyncpg.InterfaceError("connection is closed"), 503),
    (asyncpg.UndefinedTableError("relation does not exist"), 503),
    (TimeoutError(), 503),
    (RuntimeError("unexpected"), 500),
], ids=lambda v: type(v).__name__ if isinstance(v, Exception) else str(v))
async def test_an_error_is_not_a_score(app_with_lifespan, agent, monkeypatch, wallet, error, status):
    """A score that could not be computed was logged and answered as 0.0, next to payment_ready."""
    did = await agent(cached=62.5, wallet=wallet)

    async def _fails(*_args, **_kwargs):
        raise error

    monkeypatch.setattr("app.swarm.trust_score.compute_phase2_score", _fails)
    transport = ASGITransport(app=app_with_lifespan, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.get("/x402/verify", params={"did": did})
    assert r.status_code == status, r.text
    assert not {"trust_score", "payment_ready", "verified"} & set(r.json())
    assert await _logged(did) == []
