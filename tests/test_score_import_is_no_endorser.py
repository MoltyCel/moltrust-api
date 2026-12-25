"""A score import is not an endorser: it counts neither toward MIN_ENDORSERS nor
in the average.

Herkunft: ops FIX-IMPORT-ENDORSER-1223. Standing test for
docs/invariants/c-min-endorsers-without-import.yaml.

POST /identity/import-score and POST /identity/register-batch store an
imported score as an endorsements row by did:moltrust:external_import. The
score is reported by the caller (or set by the batch), no other agent vouches
for anything, so the row must not make an agent with two endorsers one with
three. Both rows are written here by the routes themselves, against Postgres.

Silence probes: three endorsers pass the gate with and without an import, and
the import itself still answers 200 and stays in the list of endorsements.
"""
import datetime
import secrets
import uuid
from pathlib import Path

import pytest
import pytest_asyncio
import yaml

GATE_MIN = 50
SEED_SCORE = 80.0
IMPORTER = "did:moltrust:external_import"
UTC = datetime.timezone.utc
INVARIANT = (Path(__file__).resolve().parent.parent / "docs" / "invariants"
             / "c-min-endorsers-without-import.yaml")


@pytest_asyncio.fixture
async def world(app_with_lifespan):
    """Seeds, endorsements and imports, and the removal of all they leave.

    Depends on app_with_lifespan only, so it is torn down before the agents of
    credit_test_agent (did_bridges.moltrust_did is a FK)."""
    from app.main import db_pool, limiter
    limiter_before, limiter.enabled = limiter.enabled, False
    seeds: list[str] = []
    touched: list[str] = []

    class World:
        async def seed(self, score=SEED_SCORE):
            did = f"did:moltrust:{uuid.uuid4().hex[:16]}"
            async with db_pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO agents (did, display_name, platform, agent_type) "
                    "VALUES ($1, $2, 'test', 'external')", did, f"sie-{did[-8:]}")
                await conn.execute("INSERT INTO swarm_seeds (did, base_score) VALUES ($1, $2)", did, score)
            seeds.append(did)
            return did

        async def endorsed_by(self, did, scores):
            """`did` endorsed by one new seed per score, as issue_endorsement writes it."""
            touched.append(did)
            now = datetime.datetime.now(UTC)
            for score in scores:
                seed = await self.seed(score)
                async with db_pool.acquire() as conn:
                    await conn.execute(
                        "INSERT INTO endorsements (endorser_did, endorsed_did, skill, evidence_hash, "
                        "evidence_timestamp, vertical, weight, issued_at, expires_at) "
                        "VALUES ($1, $2, 'general', $3, $4, 'core', 1.0, $4, $5)",
                        seed, did, secrets.token_hex(32), now, now + datetime.timedelta(days=90))

        async def import_score(self, client, did, key):
            """POST /identity/import-score over a bridge with a control proof."""
            touched.append(did)
            ext = f"did:example:{uuid.uuid4().hex}"
            async with db_pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO did_bridges (external_did, moltrust_did, chain, wallet_address) "
                    "VALUES ($1, $2, 'base', $3)", ext, did, "0x" + secrets.token_hex(20))
            return await client.post("/identity/import-score", headers={"X-API-Key": key}, json={
                "moltrust_did": did, "external_did": ext,
                "external_score": 1.0, "external_system": "generic"})

        async def batch(self, client, monkeypatch):
            """POST /identity/register-batch, one agent, nothing anchored."""
            import app.main as m

            async def no_anchor(*a, **k):
                return None, "not_done"

            monkeypatch.setenv("ADMIN_KEY", "sie-admin")
            monkeypatch.setattr(m, "anchor_registration", no_anchor)
            r = await client.post("/identity/register-batch", headers={"X-Admin-Key": "sie-admin"}, json={
                "external_system": "generic",
                "agents": [{"external_did": f"did:example:{uuid.uuid4().hex}", "label": "tc-sie"}]})
            assert r.status_code == 200, r.text
            did = r.json()["agents"][0]["moltrust_did"]
            touched.append(did)
            return did

        async def importers(self, did):
            async with db_pool.acquire() as conn:
                return [r["endorser_did"] for r in await conn.fetch(
                    "SELECT endorser_did FROM endorsements WHERE endorsed_did = $1 "
                    "AND endorser_did <> ALL($2::text[])", did, seeds)]

        async def score(self, did):
            from app.swarm.trust_score import compute_phase2_score
            async with db_pool.acquire() as conn:
                await conn.execute("DELETE FROM trust_score_cache WHERE did = $1", did)
                return await compute_phase2_score(did, conn)

    yield World()

    limiter.enabled = limiter_before
    async with db_pool.acquire() as conn:
        for sql in ("DELETE FROM endorsements WHERE endorsed_did = ANY($1)",
                    "DELETE FROM did_bridges WHERE moltrust_did = ANY($1)",
                    "DELETE FROM trust_score_cache WHERE did = ANY($1)",
                    "DELETE FROM gate_events WHERE queried_did = ANY($1)"):
            await conn.execute(sql, touched + seeds)
        await conn.execute("DELETE FROM swarm_seeds WHERE did = ANY($1)", seeds)
        await conn.execute("DELETE FROM agents WHERE did = ANY($1)", seeds)


async def _gate(client, did):
    r = await client.get(f"/trust/gate/{did}", params={"min_score": GATE_MIN})
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------ minimum


async def test_two_endorsers_and_an_import_stay_withheld(async_client, credit_test_agent, world):
    did, key = await credit_test_agent()
    await world.endorsed_by(did, [SEED_SCORE] * 2)
    assert (await _gate(async_client, did))["reason"] == "score_withheld"

    r = await world.import_score(async_client, did, key)
    assert r.status_code == 200, r.text
    assert await world.importers(did) == [IMPORTER]

    body = await _gate(async_client, did)
    assert (body["decision"], body.get("reason")) == ("DENY", "score_withheld"), body
    result = await world.score(did)
    assert result["withheld"] is True, result
    assert result["endorser_count"] == 2, result


async def test_two_endorsers_and_the_batch_import_stay_withheld(async_client, monkeypatch, world):
    did = await world.batch(async_client, monkeypatch)
    assert await world.importers(did) == [IMPORTER]
    await world.endorsed_by(did, [SEED_SCORE] * 2)

    body = await _gate(async_client, did)
    assert (body["decision"], body.get("reason")) == ("DENY", "score_withheld"), body
    result = await world.score(did)
    assert result["withheld"] is True, result
    assert result["endorser_count"] == 2, result


async def test_an_import_alone_is_no_endorser(async_client, credit_test_agent, world):
    did, key = await credit_test_agent()
    assert (await world.import_score(async_client, did, key)).status_code == 200
    result = await world.score(did)
    assert (result["withheld"], result["endorser_count"]) == (True, 0), result


# ------------------------------------------------------------------ average


async def test_an_import_does_not_move_the_average(async_client, credit_test_agent, world):
    did, key = await credit_test_agent()
    await world.endorsed_by(did, [90.0, 80.0, 70.0])
    before = await world.score(did)
    assert (await world.import_score(async_client, did, key)).status_code == 200
    after = await world.score(did)
    for field in ("score", "direct_score", "propagated_score", "endorser_count"):
        assert after[field] == before[field], (field, before, after)


async def test_a_seed_with_only_an_import_keeps_its_base_score(async_client, credit_test_agent, world):
    from app.main import db_pool
    did, key = await credit_test_agent()
    async with db_pool.acquire() as conn:
        await conn.execute("INSERT INTO swarm_seeds (did, base_score) VALUES ($1, 65.0)", did)
    try:
        assert (await world.import_score(async_client, did, key)).status_code == 200
        result = await world.score(did)
        assert (result["score"], result["computation_method"]) == (65.0, "seed"), result
    finally:
        async with db_pool.acquire() as conn:
            await conn.execute("DELETE FROM swarm_seeds WHERE did = $1", did)


# ------------------------------------------------------------------ silence


async def test_silence_three_endorsers_pass_with_and_without_import(async_client, credit_test_agent, world):
    did, key = await credit_test_agent()
    await world.endorsed_by(did, [SEED_SCORE] * 3)
    without = await _gate(async_client, did)
    assert without["decision"] == "ALLOW", without

    assert (await world.import_score(async_client, did, key)).status_code == 200
    with_import = await _gate(async_client, did)
    assert with_import["decision"] == "ALLOW", with_import
    assert with_import["trust_score"] == without["trust_score"]


async def test_silence_the_import_stays_visible(async_client, credit_test_agent, world):
    did, key = await credit_test_agent()
    r = await world.import_score(async_client, did, key)
    assert r.status_code == 200, r.text
    assert r.json()["mapped_score"] == 100.0
    listed = (await async_client.get(f"/skill/endorsements/{did}")).json()
    assert [e["endorser_did"] for e in listed["endorsements"]] == [IMPORTER], listed


# ------------------------------------------------------------------ invariant


async def _invariant_count():
    from app.main import db_pool
    inv = yaml.safe_load(INVARIANT.read_text())
    async with db_pool.acquire() as conn:
        text = await conn.fetchval(inv["abfrage"]["wert"])
    name, _, count = text.rstrip(";").partition("=")
    assert text.endswith(";") and name + "=0;" == inv["erwartung"]["wert"], text
    return int(count)


async def test_invariant_counts_a_score_that_rests_on_the_import(async_client, credit_test_agent, world):
    """The cache row the score had before the fix is a hit; the row written now,
    and a score with three endorsers, are not."""
    from app.main import db_pool
    did, key = await credit_test_agent()
    base = await _invariant_count()

    await world.endorsed_by(did, [SEED_SCORE] * 2)
    assert (await world.import_score(async_client, did, key)).status_code == 200
    await _gate(async_client, did)
    assert await _invariant_count() == base

    async with db_pool.acquire() as conn:
        await conn.execute("UPDATE trust_score_cache SET score = 58.0, endorser_count = 3 WHERE did = $1", did)
    assert await _invariant_count() == base + 1

    await world.endorsed_by(did, [SEED_SCORE])
    assert await _invariant_count() == base


def test_invariant_names_the_importer_the_score_leaves_out():
    from app.swarm.trust_score import IMPORT_ENDORSER
    inv = yaml.safe_load(INVARIANT.read_text())
    assert inv["id"] == INVARIANT.stem
    assert IMPORT_ENDORSER == IMPORTER
    assert f"'{IMPORT_ENDORSER}'" in inv["abfrage"]["wert"]
