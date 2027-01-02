"""Agents that endorse each other in layers, without a cycle, stay below the gate.

Herkunft: ops DEFEKT-TRUST-0102, reported by kta1kri on 02.01.2027 against
9f4af5b. Follows TRUST-RING-LONG-1216 (tests/test_trust_ring_long.py). Standing
test for docs/invariants/c-trust-gate-needs-seed-path.yaml.

Graph: layers of three agents and one agent on top, each endorsed by the three
below it. Every agent is an orchestrator (+5) with five anchored output records
(interaction bonus 10), both of which it earns on its own. No seed is involved.
Before the fix an endorser passed those points on, so the score grew by a part
of them per layer: withheld / 21.0 / 33.9 / 45.5 / 55.9.

Silence probes: trust that starts at seeds still travels through the layers.
"""
import datetime
import pathlib
import secrets
import uuid
import warnings

import pytest
import pytest_asyncio
import yaml

GATE_MIN = 50
OWN_POINTS = 15.0  # orchestrator +5, five anchored records +10
UTC = datetime.timezone.utc
INVARIANT = (pathlib.Path(__file__).resolve().parents[1] / "docs" / "invariants"
             / "c-trust-gate-needs-seed-path.yaml")


@pytest_asyncio.fixture
async def graph(app_with_lifespan):
    """Factory for agents (optionally seeds), plus cleanup of all they leave."""
    from app.main import db_pool
    created: list[str] = []

    async def _agents(n, *, seed=None, orchestrator=False, ipr=0):
        dids = [f"did:moltrust:{uuid.uuid4().hex[:16]}" for _ in range(n)]
        async with db_pool.acquire() as conn:
            for d in dids:
                await conn.execute(
                    "INSERT INTO agents (did, display_name, platform, agent_type, agent_class) "
                    "VALUES ($1, $2, 'test', 'external', $3)",
                    d, f"tly-{d[-8:]}", "orchestrator" if orchestrator else None)
                if seed is not None:
                    await conn.execute(
                        "INSERT INTO swarm_seeds (did, base_score) VALUES ($1, $2)", d, seed)
                for _ in range(ipr):
                    await conn.execute(
                        "INSERT INTO interaction_proof_records (agent_did, output_hash, confidence, "
                        "agent_signature, produced_at, anchor_status) "
                        "VALUES ($1, $2, 0.5, $3, now(), 'anchored')",
                        d, "sha256:" + secrets.token_hex(32), secrets.token_hex(32))
        created.extend(dids)
        return dids

    yield _agents

    async with db_pool.acquire() as conn:
        for sql in (
            "DELETE FROM endorsements WHERE endorser_did = ANY($1) OR endorsed_did = ANY($1)",
            "DELETE FROM interaction_proof_records WHERE agent_did = ANY($1)",
            "DELETE FROM trust_score_cache WHERE did = ANY($1)",
            "DELETE FROM gate_events WHERE queried_did = ANY($1)",
            "DELETE FROM swarm_seeds WHERE did = ANY($1)",
            "DELETE FROM agents WHERE did = ANY($1)",
        ):
            await conn.execute(sql, created)


async def _endorse(endorser, endorsed):
    """An endorsement row as issue_endorsement writes it. Whoever holds both
    keys records the mutual interaction proof it needs (test_trust_ring.py)."""
    from app.main import db_pool
    now = datetime.datetime.now(UTC)
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO endorsements (endorser_did, endorsed_did, skill, evidence_hash, "
            "evidence_timestamp, vertical, weight, issued_at, expires_at) "
            "VALUES ($1, $2, 'general', $3, $4, 'skill', 1.0, $4, $5)",
            endorser, endorsed, secrets.token_hex(32), now, now + datetime.timedelta(days=90))


async def _stack(graph, n_layers, **agent):
    """`n_layers` layers of three and one agent on top, bottom layer first."""
    layers = [await graph(3, **agent) for _ in range(n_layers)] + [await graph(1, **agent)]
    for below, above in zip(layers, layers[1:]):
        for d in above:
            for e in below:
                await _endorse(e, d)
    return layers


async def _gate(client, did):
    from app.main import limiter
    limiter.reset()
    r = await client.get(f"/trust/gate/{did}", params={"min_score": GATE_MIN})
    assert r.status_code == 200, r.text
    return r.json()


async def _ask(client, label, layers, *, top_first=False):
    """Gate answers per layer, bottom layer first, whatever the order of asking."""
    answers = {}
    for layer in (reversed(layers) if top_first else layers):
        for d in layer:
            answers[d] = await _gate(client, d)
    out = [[answers[d] for d in layer] for layer in layers]
    warnings.warn(f"{label}: score per layer {[row[0]['trust_score'] for row in out]}, "
                  f"ALLOW per layer {[sum(a['decision'] == 'ALLOW' for a in row) for row in out]}")
    return out


def _allowed(answers):
    return sum(a["decision"] == "ALLOW" for row in answers for a in row)


async def _expire(layers):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE trust_score_cache SET cache_valid_until = now() - interval '1 second' "
            "WHERE did = ANY($1)", [d for layer in layers for d in layer])


# ------------------------------------------------------------------ finding


@pytest.mark.parametrize("n_layers", [4, 5, 7])
async def test_layers_without_a_seed_never_reach_allow(async_client, graph, n_layers):
    layers = await _stack(graph, n_layers, orchestrator=True, ipr=5)
    answers = await _ask(async_client, f"TRUST-LAYERS {3 * n_layers + 1} agents", layers)
    assert _allowed(answers) == 0
    # Nothing accumulates: the top scores no more than the first scored layer.
    assert answers[-1][0]["trust_score"] <= answers[1][0]["trust_score"]


async def test_one_seed_endorsement_does_not_lift_the_layers_above(async_client, graph):
    """A seed endorses one agent of the bottom layer. The agents stacked on top
    of it get a share of that trust and not their endorsers' own points."""
    (seed,) = await graph(1, seed=80.0)
    helpers = await graph(2)
    layers = await _stack(graph, 4, orchestrator=True, ipr=5)
    for e in (seed, *helpers):
        await _endorse(e, layers[0][0])
    answers = await _ask(async_client, "TRUST-LAYERS one seed endorsement", layers)
    assert _allowed(answers[1:]) == 0


async def test_score_does_not_depend_on_the_order_of_asking(async_client, graph):
    layers = await _stack(graph, 4, orchestrator=True, ipr=5)
    up = await _ask(async_client, "TRUST-LAYERS bottom first", layers)
    await _expire(layers)
    down = await _ask(async_client, "TRUST-LAYERS top first", layers, top_first=True)
    assert [[a["trust_score"] for a in r] for r in up] == [[a["trust_score"] for a in r] for r in down]


# ------------------------------------------------------------------ silence


async def test_silence_trust_from_seeds_travels_through_layers(async_client, graph):
    seeds = await graph(3, seed=80.0)
    layers = await _stack(graph, 1)
    for d in layers[0]:
        for s in seeds:
            await _endorse(s, d)
    answers = await _ask(async_client, "TRUST-LAYERS from seeds", layers)
    assert _allowed(answers) == 4


async def test_silence_an_agent_keeps_its_own_points(async_client, graph):
    """Own points count in full for the agent that earned them."""
    plain, earned = (await _stack(graph, 1), await _stack(graph, 1, orchestrator=True, ipr=5))
    p = (await _ask(async_client, "TRUST-LAYERS plain", plain))[1][0]["trust_score"]
    e = (await _ask(async_client, "TRUST-LAYERS earned", earned))[1][0]["trust_score"]
    assert e - p == pytest.approx(OWN_POINTS, abs=0.11)


# ------------------------------------------------------------------ invariant


async def _hits():
    """The number the invariant reports. Other suites leave rows, so the tests
    below compare before and after."""
    from app.main import db_pool
    sql = yaml.safe_load(INVARIANT.read_text(encoding="utf-8"))["abfrage"]["wert"]
    async with db_pool.acquire() as conn:
        out = await conn.fetchval(sql)
    return int(out.removeprefix("gate-score-without-seed-path=").removesuffix(";"))


async def _cache(did, score):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO trust_score_cache (did, score, endorser_count, computed_at, cache_valid_until) "
            "VALUES ($1, $2, 3, now(), now() + interval '1 hour')", did, score)


async def test_invariant_reports_a_gate_score_without_a_seed(graph):
    layers = await _stack(graph, 4)
    before = await _hits()
    await _cache(layers[-1][0], 55.9)
    assert await _hits() == before + 1


async def test_silence_invariant_ignores_a_seed_path_and_a_low_score(graph):
    (seed,) = await graph(1, seed=80.0)
    layers = await _stack(graph, 4)
    low = (await _stack(graph, 1))[-1][0]
    await _endorse(seed, layers[0][0])
    before = await _hits()
    await _cache(layers[-1][0], 55.9)
    await _cache(seed, 80.0)
    await _cache(low, 21.0)
    assert await _hits() == before
