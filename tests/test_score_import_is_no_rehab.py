"""A score import does not reduce the penalty for a confirmed violation.

Herkunft: ops FIX-IMPORT-REHAB-1223.

The penalty for a confirmed violation shrinks by a fifth with every new
endorser since the confirmation (app/swarm/violation_penalty.py, R_TARGET). A
score import is stored as an endorsements row by did:moltrust:external_import.
The agent reports that score about itself, so it must not count here, as it
does not count toward MIN_ENDORSERS (tests/test_score_import_is_no_endorser.py).

The violation and the import are written by their routes, against Postgres, and
the penalty is read from GET /skill/trust-score/{did}. Standing test for
docs/invariants/c-violation-penalty-applies.yaml, whose script runs here too.

Silence probe: a real new endorser reduces the penalty by a fifth, with and
without an import next to it.
"""
import datetime
import secrets
import uuid
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio
import yaml

SEED_SCORE = 80.0
IMPORTER = "did:moltrust:external_import"
UTC = datetime.timezone.utc
ADMIN = "sir-admin"
FULL = {"behavioral-fraud": 25.0, "authorization-abuse": 15.0}


@pytest_asyncio.fixture
async def world(app_with_lifespan, monkeypatch):
    """Endorsers, violations and imports, and the removal of all they leave."""
    from app.main import db_pool, limiter
    monkeypatch.setenv("ADMIN_KEY", ADMIN)
    limiter_before, limiter.enabled = limiter.enabled, False
    seeds: list[str] = []
    touched: list[str] = []

    class World:
        async def endorsed_by_new_seed(self, did, issued_at):
            """`did` endorsed by a seed that is new, as issue_endorsement writes it."""
            touched.append(did)
            seed = f"did:moltrust:{uuid.uuid4().hex[:16]}"
            seeds.append(seed)
            async with db_pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO agents (did, display_name, platform, agent_type) "
                    "VALUES ($1, $2, 'test', 'external')", seed, f"sir-{seed[-8:]}")
                await conn.execute(
                    "INSERT INTO swarm_seeds (did, base_score) VALUES ($1, $2)", seed, SEED_SCORE)
                await conn.execute(
                    "INSERT INTO endorsements (endorser_did, endorsed_did, skill, evidence_hash, "
                    "evidence_timestamp, vertical, weight, issued_at, expires_at) "
                    "VALUES ($1, $2, 'general', $3, $4, 'core', 1.0, $4, $5)",
                    seed, did, secrets.token_hex(32), issued_at,
                    issued_at + datetime.timedelta(days=90))
                # The endorsement route drops the cached score; so does this.
                await conn.execute("DELETE FROM trust_score_cache WHERE did = $1", did)
            return seed

        async def violated(self, client, did, kind="behavioral-fraud", confirmed_at=None):
            """POST /violation/record, confirmed an hour ago unless told otherwise."""
            touched.append(did)
            when = confirmed_at or (
                datetime.datetime.now(UTC) - datetime.timedelta(hours=1)
            ).strftime("%Y-%m-%dT%H:%M:%SZ")
            r = await client.post("/violation/record", headers={"X-Admin-Key": ADMIN}, json={
                "agent_did": did, "principal_did": "did:moltrust:00000000000000aa",
                "violation_type": kind, "description": "sir", "confirmed_at": when})
            assert r.status_code == 200, r.text
            return r.json()

        async def import_score(self, client, did, key):
            """POST /identity/import-score over a bridge with a control proof."""
            touched.append(did)
            ext = f"did:example:{uuid.uuid4().hex}"
            async with db_pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO did_bridges (external_did, moltrust_did, chain, wallet_address) "
                    "VALUES ($1, $2, 'base', $3)", ext, did, "0x" + secrets.token_hex(20))
            r = await client.post("/identity/import-score", headers={"X-API-Key": key}, json={
                "moltrust_did": did, "external_did": ext,
                "external_score": 1.0, "external_system": "generic"})
            assert r.status_code == 200, r.text

        async def imports(self, did):
            async with db_pool.acquire() as conn:
                return await conn.fetchval(
                    "SELECT count(*) FROM endorsements WHERE endorsed_did = $1 "
                    "AND endorser_did = $2", did, IMPORTER)

    yield World()

    limiter.enabled = limiter_before
    async with db_pool.acquire() as conn:
        for sql in ("DELETE FROM endorsements WHERE endorsed_did = ANY($1)",
                    "DELETE FROM violation_records WHERE agent_did = ANY($1)",
                    "DELETE FROM did_bridges WHERE moltrust_did = ANY($1)",
                    "DELETE FROM trust_score_cache WHERE did = ANY($1)"):
            await conn.execute(sql, touched + seeds)
        await conn.execute("DELETE FROM swarm_seeds WHERE did = ANY($1)", seeds)
        await conn.execute("DELETE FROM agents WHERE did = ANY($1)", seeds)


async def _scored(client, did):
    r = await client.get(f"/skill/trust-score/{did}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["withheld"] is False, body
    return body


def _penalty(body):
    return body["breakdown"]["violation_penalty"]


async def _agent_with_violation(client, credit_test_agent, world, kind="behavioral-fraud"):
    """Three endorsers from two days ago, then a violation confirmed an hour ago."""
    did, key = await credit_test_agent()
    past = datetime.datetime.now(UTC) - datetime.timedelta(days=2)
    for _ in range(3):
        await world.endorsed_by_new_seed(did, past)
    clean = await _scored(client, did)
    assert _penalty(clean) == 0.0
    await world.violated(client, did, kind)
    return did, key, clean["trust_score"]


@pytest.mark.parametrize("kind", sorted(FULL))
async def test_a_confirmed_violation_costs_its_full_penalty(
        async_client, credit_test_agent, world, kind):
    did, _, clean = await _agent_with_violation(async_client, credit_test_agent, world, kind)
    body = await _scored(async_client, did)
    assert _penalty(body) == FULL[kind], body["breakdown"]
    assert body["trust_score"] == pytest.approx(clean - FULL[kind], abs=0.11)


async def test_an_import_leaves_the_penalty_whole(async_client, credit_test_agent, world):
    did, key, _ = await _agent_with_violation(async_client, credit_test_agent, world)
    before = await _scored(async_client, did)

    for n in (1, 2):
        await world.import_score(async_client, did, key)
        assert await world.imports(did) == n
        after = await _scored(async_client, did)
        assert _penalty(after) == 25.0, after["breakdown"]
        assert after["trust_score"] == pytest.approx(before["trust_score"], abs=0.11)
        items = after["breakdown"]["violation_breakdown"]["adjudicated_items"]
        assert [i["rehab"] for i in items] == [1.0], items


async def test_silence_a_real_new_endorser_reduces_the_penalty(
        async_client, credit_test_agent, world):
    did, key, _ = await _agent_with_violation(async_client, credit_test_agent, world)
    await world.endorsed_by_new_seed(did, datetime.datetime.now(UTC))
    alone = await _scored(async_client, did)
    assert _penalty(alone) == 20.0, alone["breakdown"]

    await world.import_score(async_client, did, key)
    with_import = await _scored(async_client, did)
    assert _penalty(with_import) == 20.0, with_import["breakdown"]


async def test_silence_an_endorser_from_before_the_confirmation_does_not(
        async_client, credit_test_agent, world):
    did, _, _ = await _agent_with_violation(async_client, credit_test_agent, world)
    await world.endorsed_by_new_seed(
        did, datetime.datetime.now(UTC) - datetime.timedelta(hours=2))
    body = await _scored(async_client, did)
    assert _penalty(body) == 25.0, body["breakdown"]


async def test_a_breached_constraint_still_counts_next_to_a_violation(
        async_client, credit_test_agent, world, monkeypatch):
    """The failed query for the violation also dropped this part of the penalty."""
    from app.swarm import violation_penalty as vp

    async def one_breach(conn, did):
        return [{"type": "rate_limit", "decay": 0.0}]

    did, _, _ = await _agent_with_violation(async_client, credit_test_agent, world)
    monkeypatch.setattr(vp, "_constraint_breaches", one_breach)
    body = await _scored(async_client, did)
    assert _penalty(body) == 35.0, body["breakdown"]


async def test_without_a_readable_confirmation_time_the_penalty_stays_whole(
        async_client, credit_test_agent, world):
    did, _ = await credit_test_agent()
    past = datetime.datetime.now(UTC) - datetime.timedelta(days=2)
    for _ in range(3):
        await world.endorsed_by_new_seed(did, past)
    await world.violated(async_client, did, confirmed_at="last Tuesday")
    await world.endorsed_by_new_seed(did, datetime.datetime.now(UTC))
    body = await _scored(async_client, did)
    assert _penalty(body) == 25.0, body["breakdown"]


@pytest.mark.parametrize("text, hour", [
    ("2026-12-23T12:00:00Z", 12),
    ("2026-12-23T12:00:00+02:00", 10),
    ("2026-12-23T12:00:00.123456", 12),
    ("2026-12-23", 0),
])
def test_confirmation_times_as_the_writers_spell_them(text, hour):
    from app.swarm.violation_penalty import _confirmed_at
    at = _confirmed_at(text)
    assert at.astimezone(UTC).hour == hour and at.tzinfo is not None


@pytest.mark.parametrize("value", ["last Tuesday", "", None])
def test_a_confirmation_time_that_is_none(value):
    from app.swarm.violation_penalty import _confirmed_at
    assert _confirmed_at(value) is None


# ------------------------------------------------------------------ invariant


@pytest_asyncio.fixture
async def checker(app_with_lifespan):
    """The probe of the invariant script on a connection like its own."""
    from app.db_login import db_login
    from scripts import check_violation_penalty as script
    conn = await asyncpg.connect(**db_login(), statement_cache_size=0)
    yield script, conn
    await conn.close()


async def test_invariant_is_quiet_and_leaves_no_row(checker):
    script, conn = checker
    assert await script.probe(conn) == []
    assert await script.probe_score(conn) == []
    for table, column in (("violation_records", "agent_did"), ("endorsements", "endorsed_did"),
                          ("swarm_seeds", "did"), ("trust_score_cache", "did")):
        assert await conn.fetchval(
            f"SELECT count(*) FROM public.{table} WHERE {column} = $1", script.PROBE_DID) == 0


async def test_invariant_finds_an_import_that_counts(checker, monkeypatch):
    script, conn = checker
    monkeypatch.setattr("app.swarm.trust_score.IMPORT_ENDORSER", "did:moltrust:someone-else")
    found = await script.probe(conn)
    assert [f.split(":")[0] for f in found] == [
        "after a score import", "after a real new endorser"], found


async def test_invariant_finds_a_penalty_that_is_never_applied(checker, monkeypatch):
    """The defect itself: the text of the column goes to asyncpg as it is."""
    script, conn = checker
    monkeypatch.setattr("app.swarm.violation_penalty._confirmed_at", lambda value: value)
    found = await script.probe(conn)
    assert len(found) == 3 and all("query failed" in f for f in found), found


async def test_invariant_finds_a_failed_query_that_counts_as_no_violation(checker, monkeypatch):
    """compute_violation_penalty as it was until ops FIX-STRAFE-RUECKFALL-1223."""
    from app.swarm import violation_penalty as vp
    script, conn = checker
    real = vp.compute_violation_penalty

    async def permissive(conn, did):
        try:
            return await real(conn, did)
        except vp.ViolationsUnreadable:
            return 0.0, {"error": True}

    monkeypatch.setattr("app.swarm.trust_score.compute_violation_penalty", permissive)
    found = await script.probe_score(conn)
    assert found == [
        "violations not readable: the score was computed on after a failed query"], found


async def test_invariant_finds_a_seed_that_keeps_its_score(checker, monkeypatch):
    async def none(conn, did):
        return 0.0, {}

    script, conn = checker
    monkeypatch.setattr("app.swarm.trust_score.compute_violation_penalty", none)
    found = await script.probe_score(conn)
    assert [f.split(":")[0] for f in found] == [
        "seed with authorization-abuse", "seed with behavioral-fraud",
        "seed with clone-impersonation", "seed with identity-spoofing", "seed with sybil",
        "violations not readable"], found


async def test_invariant_finds_a_kind_that_costs_nothing(checker, monkeypatch):
    """The three zero-score kinds as they were: recorded, and never read."""
    from app.swarm import violation_penalty as vp
    script, conn = checker
    real = vp._adjudicated_breaches

    async def graded_only(conn, did):
        return [b for b in await real(conn, did) if b["type"] in vp.GRADED_ADJUDICATED]

    monkeypatch.setattr(vp, "_adjudicated_breaches", graded_only)
    found = await script.probe_score(conn)
    assert [f.split(":")[0] for f in found] == [
        "seed with clone-impersonation", "seed with identity-spoofing", "seed with sybil"], found


async def test_invariant_reads_the_records(async_client, credit_test_agent, world, checker):
    script, conn = checker
    base = await script.records(conn)
    did, _ = await credit_test_agent()
    await world.violated(async_client, did)
    assert await script.records(conn) == base
    record = await world.violated(async_client, did, confirmed_at="last Tuesday")
    assert set(await script.records(conn)) - set(base) == {
        f"record {record['id']}: confirmed_at is no time"}


def test_invariant_file_runs_the_script():
    path = (Path(__file__).resolve().parent.parent / "docs" / "invariants"
            / "c-violation-penalty-applies.yaml")
    inv = yaml.safe_load(path.read_text())
    assert inv["id"] == path.stem
    assert "scripts/check_violation_penalty.py" in inv["abfrage"]["wert"]
