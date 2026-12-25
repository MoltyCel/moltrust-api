"""A violation counts in every branch of the score, and an unreadable one gives no score.

Herkunft: ops FIX-STRAFE-RUECKFALL-1223, with FIX-SEED-VERSTOSS-1223 and
FIX-VERSTOSS-WIDERRUF-1223. Three ways a confirmed violation cost nothing:

1. The query for the violations failed and the penalty was 0, so the score rose.
2. A seed without endorsers got its base_score before the penalty was computed,
   and an endorsed agent read the base_score of a seed the same way.
3. identity-spoofing, sybil and clone-impersonation were recorded and read by
   nothing, although the module said they lead to score 0.

The violations are written by their route, against Postgres, and the answers are
read from GET /trust/gate/{did} and GET /skill/trust-score/{did}. The failing
query is a real one, on a table that does not exist.

Silence probes: without a violation the same agents, seeds included, keep score
and ALLOW, and a reversed violation costs nothing.
"""
import datetime
import logging
import secrets
import uuid

import pytest
import pytest_asyncio

UTC = datetime.timezone.utc
ADMIN = "svf-admin"
SEED_SCORE = 80.0
ZERO_KINDS = ("clone-impersonation", "identity-spoofing", "sybil")


@pytest_asyncio.fixture
async def world(app_with_lifespan, monkeypatch):
    """Agents, seeds, endorsements and violations, and the removal of all of them."""
    from app.main import db_pool, limiter
    monkeypatch.setenv("ADMIN_KEY", ADMIN)
    limiter_before, limiter.enabled = limiter.enabled, False
    dids: list[str] = []

    class World:
        async def sql(self, statement, *args):
            async with db_pool.acquire() as conn:
                return await conn.execute(statement, *args)

        async def agent(self, seed_score=None, cold_start=None):
            did = f"did:moltrust:{uuid.uuid4().hex[:16]}"
            dids.append(did)
            await self.sql(
                "INSERT INTO agents (did, display_name, platform, agent_type) "
                "VALUES ($1, $2, 'test', 'external')", did, f"svf-{did[-8:]}")
            if seed_score is not None:
                await self.sql(
                    "INSERT INTO swarm_seeds (did, base_score) VALUES ($1, $2)", did, seed_score)
            if cold_start is not None:
                await self.sql(
                    "UPDATE agents SET cold_start_score = $2, cold_start_basis = 'onchain', "
                    "cold_start_confidence = 'medium', cold_start_computed_at = $3 WHERE did = $1",
                    did, cold_start, datetime.datetime.now(UTC).replace(tzinfo=None))
            return did

        async def endorse(self, did, endorser=None, issued_at=None):
            endorser = endorser or await self.agent(seed_score=SEED_SCORE)
            at = issued_at or datetime.datetime.now(UTC) - datetime.timedelta(days=2)
            await self.sql(
                "INSERT INTO endorsements (endorser_did, endorsed_did, skill, evidence_hash, "
                "evidence_timestamp, vertical, weight, issued_at, expires_at) "
                "VALUES ($1, $2, 'general', $3, $4, 'core', 1.0, $4, $5)",
                endorser, did, secrets.token_hex(32), at, at + datetime.timedelta(days=90))
            await self.uncache(did)
            return endorser

        async def endorsed(self):
            """An agent with three seed endorsers, which passes the gate at 50."""
            did = await self.agent()
            for _ in range(3):
                await self.endorse(did)
            return did

        async def uncache(self, did):
            await self.sql("DELETE FROM trust_score_cache WHERE did = $1", did)

    yield World()

    limiter.enabled = limiter_before
    async with db_pool.acquire() as conn:
        for sql in ("DELETE FROM endorsements WHERE endorsed_did = ANY($1)",
                    "DELETE FROM violation_records WHERE agent_did = ANY($1)",
                    "DELETE FROM trust_score_cache WHERE did = ANY($1)",
                    "DELETE FROM gate_events WHERE queried_did = ANY($1)",
                    "DELETE FROM swarm_seeds WHERE did = ANY($1)",
                    "DELETE FROM agents WHERE did = ANY($1)"):
            await conn.execute(sql, dids)


async def _violate(client, did, kind):
    when = (datetime.datetime.now(UTC) - datetime.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    r = await client.post("/violation/record", headers={"X-Admin-Key": ADMIN}, json={
        "agent_did": did, "principal_did": "did:moltrust:00000000000000aa",
        "violation_type": kind, "description": "svf", "confirmed_at": when})
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def _reverse(client, record_id):
    r = await client.post(f"/violation/{record_id}/reverse",
                          headers={"X-Admin-Key": ADMIN}, json={})
    assert r.status_code == 200, r.text


async def _gate(client, did, **params):
    r = await client.get(f"/trust/gate/{did}", params={"min_score": 50, **params})
    assert r.status_code == 200, r.text
    body = r.json()
    return body["decision"], body.get("reason"), body["trust_score"]


async def _score(client, did):
    r = await client.get(f"/skill/trust-score/{did}")
    assert r.status_code == 200, r.text
    return r.json()


def _break_query(patch, only=None):
    """The query for the violations fails, for every DID or for `only`."""
    from app.swarm import violation_penalty as vp
    real = vp._adjudicated_breaches

    async def failing(conn, did):
        if only is None or did == only:
            await conn.fetch("SELECT 1 FROM svf_no_such_table WHERE did = $1", did)
        return await real(conn, did)

    patch.setattr(vp, "_adjudicated_breaches", failing)


# ------------------------------------------------------------- the query fails


@pytest.mark.parametrize("cached", [False, True])
async def test_a_failing_query_withholds_the_score(
        async_client, world, monkeypatch, caplog, cached):
    did = await world.endorsed()
    before = await _gate(async_client, did)
    assert before[0] == "ALLOW", before
    if not cached:
        await world.uncache(did)

    with monkeypatch.context() as patch, caplog.at_level(logging.ERROR):
        _break_query(patch)
        assert await _gate(async_client, did) == ("DENY", "score_withheld", None)
        body = await _score(async_client, did)
    assert (body["trust_score"], body["grade"], body["withheld"]) == (None, "N/A", True), body
    assert body["breakdown"]["violation_penalty"] is None, body["breakdown"]
    assert body["breakdown"]["violation_breakdown"]["error"] is True, body["breakdown"]
    # Nothing is signed about a score that was not computed.
    assert not {"registry_signature", "registry_jws", "gate_attestation"} & set(body), body
    logged = [r.getMessage() for r in caplog.records if did in r.getMessage()]
    assert any("UndefinedTableError" in m for m in logged), logged

    # And the failure leaves nothing behind once the query works again.
    assert await _gate(async_client, did) == before


@pytest.mark.parametrize("seed_score", [None, SEED_SCORE])
async def test_a_failing_query_does_not_open_the_cold_start(
        async_client, world, monkeypatch, seed_score):
    """Without endorsers the gate may fall back to the cold-start score."""
    did = await world.agent(seed_score=seed_score, cold_start=55.0)
    before = await _gate(async_client, did, allow_cold_start=True)
    assert before[0] == "ALLOW", before
    await world.uncache(did)

    with monkeypatch.context() as patch:
        _break_query(patch)
        assert await _gate(async_client, did, allow_cold_start=True) == (
            "DENY", "score_withheld", None)
    assert await _gate(async_client, did, allow_cold_start=True) == before


async def test_an_unreadable_endorser_withholds_the_score(async_client, world, monkeypatch):
    """The weight of an endorser is its score, so it needs that penalty too."""
    did = await world.endorsed()
    endorser = await world.endorse(did)
    with monkeypatch.context() as patch:
        _break_query(patch, only=endorser)
        assert await _gate(async_client, did) == ("DENY", "score_withheld", None)
    assert (await _gate(async_client, did))[0] == "ALLOW"


async def test_a_watcher_is_told_of_no_change_when_the_query_fails(world, monkeypatch):
    """An unreadable source is no event: no webhook says the score is withheld."""
    from app import agent_watch
    from app.main import db_pool
    did = await world.endorsed()
    async with db_pool.acquire() as conn:
        now = datetime.datetime.now(UTC)
        seen = await agent_watch.observe(conn, did, now)
        assert seen[("trust_score", "")]["withheld"] is False, seen
        with monkeypatch.context() as patch:
            _break_query(patch)
            with pytest.raises(agent_watch.SourceUnavailable):
                await agent_watch.observe(conn, did, now)


async def test_silence_without_a_violation(async_client, world):
    did = await world.endorsed()
    for _ in ("computed", "cached"):
        body = await _score(async_client, did)
        assert body["withheld"] is False and body["trust_score"] > 50, body
        assert body["breakdown"]["violation_penalty"] == 0.0, body["breakdown"]
        assert "error" not in body["breakdown"]["violation_breakdown"], body["breakdown"]


# ------------------------------------------------------------------------ seeds


@pytest.mark.parametrize("kind, score", [("authorization-abuse", 65.0), ("behavioral-fraud", 55.0)])
async def test_a_violation_lowers_a_seed_without_endorsers(async_client, world, kind, score):
    did = await world.agent(seed_score=SEED_SCORE)
    assert (await _score(async_client, did))["trust_score"] == SEED_SCORE
    record = await _violate(async_client, did, kind)
    for _ in ("computed", "cached"):
        body = await _score(async_client, did)
        assert body["trust_score"] == score, body
        assert body["breakdown"]["violation_penalty"] == SEED_SCORE - score, body["breakdown"]
    assert (await _gate(async_client, did, min_score=70))[:2] == ("DENY", "insufficient_trust_score")

    await _reverse(async_client, record)
    assert (await _score(async_client, did))["trust_score"] == SEED_SCORE


async def test_silence_a_seed_without_a_violation_keeps_its_base_score(async_client, world):
    did = await world.agent(seed_score=SEED_SCORE)
    for _ in ("computed", "cached"):
        body = await _score(async_client, did)
        assert (body["trust_score"], body["breakdown"]["computation_method"]) == (SEED_SCORE, "seed"), body
        assert body["breakdown"]["violation_penalty"] == 0.0, body["breakdown"]


async def test_an_endorsed_agent_reads_the_lowered_score_of_a_seed(async_client, world):
    did = await world.agent()
    seeds = [await world.endorse(did) for _ in range(3)]
    clean = await _score(async_client, did)
    assert clean["breakdown"]["propagated_score"] == SEED_SCORE, clean["breakdown"]

    # No score of the seeds is cached, so the base_score is what gets read.
    for seed in seeds:
        await _violate(async_client, seed, "behavioral-fraud")
    await world.uncache(did)
    after = await _score(async_client, did)
    assert after["breakdown"]["propagated_score"] == SEED_SCORE - 25.0, after["breakdown"]
    assert after["trust_score"] < clean["trust_score"], after


# -------------------------------------------- the three kinds that mean score 0


@pytest.mark.parametrize("kind", ZERO_KINDS)
async def test_these_violations_mean_score_zero(async_client, world, kind):
    did = await world.endorsed()
    before = await _gate(async_client, did)
    assert before[0] == "ALLOW", before
    record = await _violate(async_client, did, kind)
    for _ in ("computed", "cached"):
        assert await _gate(async_client, did) == ("DENY", "insufficient_trust_score", 0.0)
    body = await _score(async_client, did)
    assert (body["trust_score"], body["grade"], body["withheld"]) == (0.0, "F", False), body
    items = body["breakdown"]["violation_breakdown"]["adjudicated_items"]
    assert [i["type"] for i in items] == [kind], items

    # Endorsers after the confirmation do not take it back, the reversal does.
    for _ in range(5):
        await world.endorse(did, issued_at=datetime.datetime.now(UTC))
    assert await _gate(async_client, did) == ("DENY", "insufficient_trust_score", 0.0)
    await _reverse(async_client, record)
    assert (await _gate(async_client, did))[0] == "ALLOW"


@pytest.mark.parametrize("seed_score", [None, SEED_SCORE])
async def test_score_zero_holds_without_endorsers(async_client, world, seed_score):
    """No score is withheld here, or the cold-start score would take its place."""
    did = await world.agent(seed_score=seed_score, cold_start=55.0)
    record = await _violate(async_client, did, "clone-impersonation")
    assert await _gate(async_client, did, allow_cold_start=True) == (
        "DENY", "insufficient_trust_score", 0.0)
    await _reverse(async_client, record)
    assert (await _gate(async_client, did, allow_cold_start=True))[0] == "ALLOW"


def test_every_kind_the_route_accepts_costs_something():
    from app.main import VALID_VIOLATION_TYPES
    from app.swarm.violation_penalty import SEVERITY_ADJUDICATED
    assert set(SEVERITY_ADJUDICATED) == VALID_VIOLATION_TYPES
    assert all(points > 0 for points in SEVERITY_ADJUDICATED.values())
