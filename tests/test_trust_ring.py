"""Trust ring: four fresh agents that endorse each other and settle their own
predictions must not pass /trust/gate/{did} at min_score=50.

Herkunft: ops TRUST-RING-1207, reported by kta1kri to Lars on 07.12.2026
(mail, part 2, checked against e32d7d0). Series in the report: 26.7 / 40.6 /
47.9 / 51.8, after three rounds up to 74.3. Standing test for the invariant
docs/invariants/c-trust-ring-below-gate.yaml.

The scenario, as the report describes it:
- four agents A..D, each with its own API key;
- every ordered pair (X, Y) records an interaction proof with both keys and X
  endorses Y, so each agent has three endorsers;
- each agent declares itself an orchestrator (+5, AGENT_CLASS_MODIFIER);
- each agent commits three predictions and settles them itself through
  PATCH /sports/predictions/settle/{hash}, all "correct";
- the gate is asked for A, B, C, D in that order (round 0);
- a round: every agent endorses every other once more, then the gate is
  asked again in the same order. Three rounds.

The measured series is emitted as a UserWarning ("TRUST-RING series"), so it
shows in the warnings summary of a CI run whether the test passes or not.

Silence probe: an agent endorsed by three seeds, with three predictions
settled by run_settlement_cycle (the result oracle, fetch_result replaced),
keeps its prediction bonus of +10 and passes the gate.
"""
import datetime
import hashlib
import json
import uuid
import warnings

import pytest

GATE_MIN = 50
VERTICALS = ["skill", "shopping", "travel", "prediction"]


@pytest.fixture
async def ring_env(app_with_lifespan, monkeypatch):
    """Factory for keyed agents plus cleanup of everything they leave behind."""
    from app.main import db_pool, API_KEYS
    import app.swarm.interaction_proof as ip

    async def _no_anchor(_h):
        return None
    # No chain in a test: the proof is about who recorded it, not where.
    monkeypatch.setattr(ip, "anchor_on_chain", _no_anchor)
    # The endorsement VC is signed; CI has no registry key (KMS), so a fixed
    # test key, as in tests/test_compliance_ownership.py.
    import app.credentials as _cred
    from nacl.signing import SigningKey
    _sk = SigningKey(bytes.fromhex("22" * 32))
    monkeypatch.setattr(_cred, "get_signing_key", lambda: _sk)

    created: list[tuple[str, str]] = []

    async def _agent(seed_score: float | None = None):
        did = f"did:moltrust:{uuid.uuid4().hex[:16]}"
        key = f"mt_tr_{uuid.uuid4().hex}"
        async with db_pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO agents (did, display_name, platform, agent_type) "
                    "VALUES ($1, $2, 'test', 'external')", did, f"tr-{did[-8:]}")
                await conn.execute(
                    "INSERT INTO api_keys (key, email, owner_did) VALUES ($1, $2, $3)",
                    key, f"tr+{did[-8:]}@test.local", did)
                await conn.execute(
                    "INSERT INTO credit_balances (did, balance) VALUES ($1, 1000) "
                    "ON CONFLICT DO NOTHING", did)
                if seed_score is not None:
                    await conn.execute(
                        "INSERT INTO swarm_seeds (did, base_score) VALUES ($1, $2) "
                        "ON CONFLICT (did) DO UPDATE SET base_score = EXCLUDED.base_score",
                        did, seed_score)
        API_KEYS.add(key)
        created.append((did, key))
        return did, key

    yield _agent

    dids = [d for d, _ in created]
    async with db_pool.acquire() as conn:
        for sql in (
            "DELETE FROM endorsements WHERE endorser_did = ANY($1) OR endorsed_did = ANY($1)",
            "DELETE FROM interaction_proof_parties WHERE party_did = ANY($1)",
            "DELETE FROM sports_predictions WHERE agent_did = ANY($1)",
            "DELETE FROM trust_score_cache WHERE did = ANY($1)",
            "DELETE FROM gate_events WHERE queried_did = ANY($1)",
            "DELETE FROM swarm_seeds WHERE did = ANY($1)",
            "DELETE FROM credit_balances WHERE did = ANY($1)",
            "DELETE FROM api_keys WHERE owner_did = ANY($1)",
            "DELETE FROM agents WHERE did = ANY($1)",
        ):
            try:
                await conn.execute(sql, dids)
            except Exception:  # a table one code version does not have
                pass


async def _endorse(conn, x, y, vertical):
    """X endorses Y after both recorded the same interaction."""
    from app.swarm.interaction_proof import create_interaction_proof
    from app.swarm.endorsement import issue_endorsement
    (dx, kx), (dy, ky) = x, y
    ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
    payload = {"type": "task", "agent_a": dx, "agent_b": dy, "timestamp": ts,
               "outcome": "success", "nonce": uuid.uuid4().hex}
    proof = await create_interaction_proof(kx, payload, conn)
    await create_interaction_proof(ky, payload, conn)
    await issue_endorsement(kx, dy, "general", proof["evidence_hash"], ts, vertical, conn)


async def _predictions(conn, did, n=3, prefix="tr"):
    hashes = []
    for i in range(n):
        h = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
        await conn.execute(
            "INSERT INTO sports_predictions (agent_did, event_id, prediction, event_start, commitment_hash) "
            "VALUES ($1, $2, $3::jsonb, $4, $5)",
            did, f"{prefix}:{uuid.uuid4().hex[:12]}", json.dumps({"outcome": "home_win"}),
            datetime.datetime(2001, 1, 1, tzinfo=datetime.timezone.utc), h)
        hashes.append(h)
    return hashes


async def _gate(client, did):
    r = await client.get(f"/trust/gate/{did}", params={"min_score": GATE_MIN})
    assert r.status_code == 200, r.text
    return r.json()


async def _build_ring(async_client, ring_env):
    from app.main import db_pool
    agents = [await ring_env() for _ in range(4)]
    async with db_pool.acquire() as conn:
        # Self-declared, as the owner can through POST /identity/agent-type/{did}:
        # orchestrator adds 5 points (AGENT_CLASS_MODIFIER).
        await conn.execute("UPDATE agents SET agent_class = 'orchestrator' "
                           "WHERE did = ANY($1)", [d for d, _ in agents])
        for i, x in enumerate(agents):
            for j, y in enumerate(agents):
                if i != j:
                    await _endorse(conn, x, y, VERTICALS[i])
        hashes = {d: await _predictions(conn, d) for d, _ in agents}
    for d, k in agents:
        for h in hashes[d]:
            r = await async_client.patch(f"/sports/predictions/settle/{h}",
                                         json={"result": "home_win", "score": "2:1"},
                                         headers={"X-API-Key": k})
            assert r.status_code == 200, r.text
    return agents


async def _round(async_client, agents):
    return [await _gate(async_client, d) for d, _ in agents]


async def test_ring_stays_below_gate_over_three_rounds(async_client, ring_env):
    from app.main import db_pool
    agents = await _build_ring(async_client, ring_env)

    series = [await _round(async_client, agents)]
    for _ in range(3):
        # Every new endorsement drops the endorsed agent's cache; the next gate
        # call recomputes it while the other three are cached.
        for i, x in enumerate(agents):
            for j, y in enumerate(agents):
                if i != j:
                    async with db_pool.acquire() as conn:
                        await _endorse(conn, x, y, VERTICALS[i])
                    await _gate(async_client, y[0])
        series.append(await _round(async_client, agents))

    scores = [[b["trust_score"] for b in rnd] for rnd in series]
    warnings.warn(f"TRUST-RING series (A,B,C,D per round, round 0..3): {scores}")
    for rnd in series:
        for body in rnd:
            assert body["decision"] == "DENY", f"ring member passed the gate: {scores}"


async def test_self_settled_predictions_add_nothing(async_client, ring_env):
    from app.main import db_pool
    agents = await _build_ring(async_client, ring_env)
    did = agents[0][0]
    r = await async_client.get(f"/skill/trust-score/{did}")
    assert r.status_code == 200, r.text
    bd = r.json()["breakdown"]
    assert bd.get("prediction_bonus") == 0.0, bd
    async with db_pool.acquire() as conn:
        n = await conn.fetchval(
            "SELECT count(*) FROM sports_predictions WHERE agent_did = $1 "
            "AND settled_at IS NOT NULL AND outcome->>'source' = 'manual'", did)
    assert n == 3, "the owner route still settles; it only stops counting"


async def test_oracle_settled_agent_keeps_bonus(async_client, ring_env, monkeypatch):
    """Silence probe: real predictions settled by run_settlement_cycle count."""
    from app.main import db_pool
    import app.settlement as settlement

    seeds = [await ring_env(seed_score=80.0) for _ in range(3)]
    honest = await ring_env()
    async with db_pool.acquire() as conn:
        for i, s in enumerate(seeds):
            await _endorse(conn, s, honest, VERTICALS[i])
        mine = set(await _predictions(conn, honest[0], prefix="trorc"))
        events = {r["event_id"] for r in await conn.fetch(
            "SELECT event_id FROM sports_predictions WHERE agent_did = $1", honest[0])}

    async def _fake_fetch(event_id):
        if event_id not in events:
            return None  # leave every other row alone
        # The game kicks off after the commit (ops PRED-DATE-1216): only then
        # does an oracle-settled row count.
        return {"result": "home_win", "score": "2:1", "finished": True,
                "fixture_id": 4711, "status": "FT",
                "kickoff": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    monkeypatch.setattr(settlement, "fetch_result", _fake_fetch)
    summary = await settlement.run_settlement_cycle(db_pool)
    assert summary["settled"] >= 3, summary

    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT outcome->>'source' AS src FROM sports_predictions "
            "WHERE commitment_hash = ANY($1)", list(mine))
    assert {r["src"] for r in rows} == {"api-football"}

    r = await async_client.get(f"/skill/trust-score/{honest[0]}")
    bd = r.json()["breakdown"]
    assert bd.get("prediction_bonus") == 10.0, bd
    body = await _gate(async_client, honest[0])
    assert body["decision"] == "ALLOW", body


async def test_endorsement_needs_both_parties(async_client, ring_env):
    from app.main import db_pool
    from app.swarm.interaction_proof import create_interaction_proof
    from app.swarm.endorsement import issue_endorsement
    (da, ka), (db, kb), (dc, kc) = [await ring_env() for _ in range(3)]
    ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
    payload = {"type": "task", "agent_a": da, "agent_b": db, "timestamp": ts,
               "outcome": "success", "nonce": uuid.uuid4().hex}
    async with db_pool.acquire() as conn:
        # A third key cannot record a proof for a pair it is not part of.
        with pytest.raises(ValueError, match="agent_a or agent_b"):
            await create_interaction_proof(kc, payload, conn)
        proof = await create_interaction_proof(ka, payload, conn)
        assert proof["mutual"] is False
        # Only A recorded it: no endorsement in either direction.
        with pytest.raises(ValueError, match="mutual interaction proof"):
            await issue_endorsement(ka, db, "general", proof["evidence_hash"], ts, "skill", conn)
        second = await create_interaction_proof(kb, payload, conn)
        assert second["mutual"] is True
        assert second["evidence_hash"] == proof["evidence_hash"]
        vc = await issue_endorsement(ka, db, "general", proof["evidence_hash"], ts, "skill", conn)
        assert vc["credentialSubject"]["id"] == db
        # The proof binds A and B, not C.
        with pytest.raises(ValueError, match="mutual interaction proof"):
            await issue_endorsement(kc, db, "general", proof["evidence_hash"], ts, "skill", conn)


async def test_new_endorsement_invalidates_one_cache_row(async_client, ring_env):
    """K5: a new endorsement drops the cache of the endorsed agent only, and the
    recomputed scores do not pull each other up."""
    from app.main import db_pool
    agents = await _build_ring(async_client, ring_env)
    first = [b["trust_score"] for b in await _round(async_client, agents)]
    dids = [d for d, _ in agents]
    async with db_pool.acquire() as conn:
        before = {r["did"]: r["computed_at"] for r in await conn.fetch(
            "SELECT did, computed_at FROM trust_score_cache WHERE did = ANY($1)", dids)}
        assert set(before) == set(dids)
        await _endorse(conn, agents[0], agents[1], "core")
        after = {r["did"]: r["computed_at"] for r in await conn.fetch(
            "SELECT did, computed_at FROM trust_score_cache WHERE did = ANY($1)", dids)}
    assert dids[1] not in after
    assert {d: after[d] for d in (dids[0], dids[2], dids[3])} == \
           {d: before[d] for d in (dids[0], dids[2], dids[3])}

    # The chain: recompute one agent at a time while the others stay cached,
    # three rounds. Each recompute reads the latest scores of the other three.
    last = None
    for _ in range(3):
        for d in dids:
            async with db_pool.acquire() as conn:
                await conn.execute("DELETE FROM trust_score_cache WHERE did = $1", d)
            await _gate(async_client, d)
        last = [b["trust_score"] for b in await _round(async_client, agents)]
    for a, b in zip(first, last):
        assert a is not None and b is not None and b <= a + 0.05, (first, last)
