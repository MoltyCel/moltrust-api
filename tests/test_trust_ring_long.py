"""Endorsement rings of any length stay below the gate; a vertical counts only
with a credential; the IPv6 anonymisation cuts every spelling to its /64.

Herkunft: ops TRUST-RING-LONG-1216, reported by kta1kri to Lars on 16.12.2026
against 68eecac. Follows TRUST-RING-1207 (tests/test_trust_ring.py). Standing
tests for docs/invariants/c-trust-ring-any-length.yaml and
docs/invariants/c-ip-anonymized-per-network.yaml.

Ring: 30 agents, agent i endorsed by i+4, i+5 and i+6 (mod 30), each an
orchestrator (+5) with five anchored output records (interaction bonus 10)
and three endorsement verticals. Rounds: every cache expired, then the gate
asked from the last agent to the first, so every agent's endorsers carry a
fresh cache. Measured on 966a627: 26 of 30 ALLOW from round 0, up to 91.8.
The four-agent ring of TRUST-RING-1207 runs through the same rounds.

Silence probe: three seeds (base score 80) endorse an agent, and the agent
endorses two of them back. The seeds sit in the agent's component and count
with their base score, so the agent keeps passing the gate.
"""
import datetime
import ipaddress
import secrets
import uuid
import warnings

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

GATE_MIN = 50
UTC = datetime.timezone.utc
RING_VERTICALS = {4: "skill", 5: "shopping", 6: "travel"}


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
                    d, f"trl-{d[-8:]}", "orchestrator" if orchestrator else None)
                if seed is not None:
                    await conn.execute(
                        "INSERT INTO swarm_seeds (did, base_score) VALUES ($1, $2) "
                        "ON CONFLICT (did) DO UPDATE SET base_score = EXCLUDED.base_score", d, seed)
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
            "DELETE FROM credentials WHERE subject_did = ANY($1)",
            "DELETE FROM trust_score_cache WHERE did = ANY($1)",
            "DELETE FROM gate_events WHERE queried_did = ANY($1)",
            "DELETE FROM swarm_seeds WHERE did = ANY($1)",
            "DELETE FROM agents WHERE did = ANY($1)",
        ):
            await conn.execute(sql, created)


async def _endorse(endorser, endorsed, vertical):
    """An endorsement row as issue_endorsement writes it. The mutual interaction
    proof it needs is recorded by whoever holds both keys (test_trust_ring.py)."""
    from app.main import db_pool
    now = datetime.datetime.now(UTC)
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO endorsements (endorser_did, endorsed_did, skill, evidence_hash, "
            "evidence_timestamp, vertical, weight, issued_at, expires_at) "
            "VALUES ($1, $2, 'general', $3, $4, $5, 1.0, $4, $6)",
            endorser, endorsed, secrets.token_hex(32), now, vertical,
            now + datetime.timedelta(days=90))


async def _gate(client, did):
    from app.main import limiter
    limiter.reset()
    r = await client.get(f"/trust/gate/{did}", params={"min_score": GATE_MIN})
    assert r.status_code == 200, r.text
    return r.json()


async def _rounds(client, dids, n_rounds):
    from app.main import db_pool
    series = []
    for rnd in range(n_rounds + 1):
        if rnd:
            async with db_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE trust_score_cache SET cache_valid_until = now() - interval '1 second' "
                    "WHERE did = ANY($1)", dids)
        series.append([await _gate(client, d) for d in reversed(dids)])
    return series


def _allow_counts(label, series):
    allow = [sum(b["decision"] == "ALLOW" for b in rnd) for rnd in series]
    top = [max((b["trust_score"] or 0) for b in rnd) for rnd in series]
    warnings.warn(f"{label}: ALLOW per round {allow}, max score per round {top}")
    return allow


async def _ring30(graph):
    dids = await graph(30, orchestrator=True, ipr=5)
    for i, d in enumerate(dids):
        for k, v in RING_VERTICALS.items():
            await _endorse(dids[(i + k) % 30], d, v)
    return dids


# ------------------------------------------------------------------ ring


async def test_ring30_offsets_4_5_6_never_reaches_allow(async_client, graph):
    dids = await _ring30(graph)
    allow = _allow_counts("TRUST-RING-LONG ring30", await _rounds(async_client, dids, 4))
    assert allow == [0] * 5, allow


async def test_ring4_all_pairs_never_reaches_allow(async_client, graph):
    dids = await graph(4, orchestrator=True, ipr=5)
    for i, x in enumerate(dids):
        for j, y in enumerate(dids):
            if i != j:
                await _endorse(x, y, ["skill", "shopping", "travel", "core"][i])
    allow = _allow_counts("TRUST-RING-LONG ring4", await _rounds(async_client, dids, 4))
    assert allow == [0] * 5, allow


async def test_ring30_members_are_circular_and_propagate_nothing(async_client, graph):
    from app.main import db_pool
    from app.swarm.anti_collusion import circular_endorsers
    from app.swarm.trust_score import compute_phase2_score
    dids = await _ring30(graph)
    await _rounds(async_client, dids, 2)
    endorsers = {dids[4], dids[5], dids[6]}
    async with db_pool.acquire() as conn:
        assert await circular_endorsers(dids[0], endorsers, conn) == endorsers
        await conn.execute("DELETE FROM trust_score_cache WHERE did = $1", dids[0])
        r = await compute_phase2_score(dids[0], conn)
    assert r["circular_endorser_count"] == 3, r
    assert r["propagated_score"] == 0.0, r
    assert r["cross_vertical_bonus"] == 0, r


async def test_chain_without_cycle_is_not_circular(graph):
    """A path A -> B -> C -> D with no edge back: nobody depends on D."""
    from app.main import db_pool
    from app.swarm.anti_collusion import circular_endorsers
    a, b, c, d = await graph(4)
    await _endorse(a, b, "skill")
    await _endorse(b, c, "skill")
    await _endorse(c, d, "skill")
    async with db_pool.acquire() as conn:
        assert await circular_endorsers(d, {c}, conn) == set()
        assert await circular_endorsers(c, {b}, conn) == set()


# ------------------------------------------------------------------ silence


async def test_silence_outside_endorsement_with_endorse_back_passes(async_client, graph):
    seeds = await graph(3, seed=80.0)
    (agent,) = await graph(1)
    for s, v in zip(seeds, ["skill", "shopping", "travel"]):
        await _endorse(s, agent, v)
    for s in seeds[:2]:
        await _endorse(agent, s, "skill")
    body = await _gate(async_client, agent)
    assert body["decision"] == "ALLOW", body


# ------------------------------------------------------------------ vertical


async def _cvb(did):
    from app.main import db_pool
    from app.swarm.trust_score import compute_phase2_score
    async with db_pool.acquire() as conn:
        await conn.execute("DELETE FROM trust_score_cache WHERE did = $1", did)
        return (await compute_phase2_score(did, conn))["cross_vertical_bonus"]


async def test_vertical_counts_only_with_a_valid_credential(graph):
    from app.main import db_pool
    seeds = await graph(3, seed=80.0)
    (agent,) = await graph(1)
    for s, v in zip(seeds, ["skill", "shopping", "travel"]):
        await _endorse(s, agent, v)
    assert await _cvb(agent) == 0

    now = datetime.datetime.now(UTC)
    async with db_pool.acquire() as conn:
        # Expired and revoked credentials of two other verticals: still nothing.
        await conn.execute(
            "INSERT INTO credentials (subject_did, credential_type, issuer, issued_at, expires_at, revoked) "
            "VALUES ($1, 'VerifiedSkillCredential', 'did:web:api.moltrust.ch', $2, $3, false), "
            "       ($1, 'BuyerAgentCredential', 'did:web:api.moltrust.ch', $2, $4, true)",
            agent, now - datetime.timedelta(days=400), now - datetime.timedelta(days=35),
            now + datetime.timedelta(days=365))
    assert await _cvb(agent) == 0

    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO credentials (subject_did, credential_type, issuer, issued_at, expires_at, revoked) "
            "VALUES ($1, 'TravelAgentCredential', 'did:web:api.moltrust.ch', $2, $3, false)",
            agent, now, now + datetime.timedelta(days=365))
    assert await _cvb(agent) == 10


# ------------------------------------------------------------------ ip


def _p48():
    return f"2001:db8:{secrets.randbelow(0xffff) + 1:x}"


@pytest.mark.parametrize("forms", [
    # compressed, full, leading zeros, host bits in every group
    lambda p: [f"{p}::a", f"{p}:0:0:0:0:b", f"{p}:0000::1:2:3", f"{p}:0:abcd:ef01:2345:6789"],
    lambda p: [f"{p}:7::1", f"{p}:7:0:0:0:1", f"{p}:0007:ffff:ffff:ffff:ffff"],
])
def test_ipv6_every_spelling_gives_the_64(forms):
    from app.main import _anonymize_ip
    p = _p48()
    out = {f: _anonymize_ip(f) for f in forms(p)}
    assert len(set(out.values())) == 1, out
    v = next(iter(out.values()))
    net = ipaddress.ip_network(f"{next(iter(out))}/64", strict=False)
    assert ipaddress.ip_address(v) == net.network_address, out
    assert v == str(net.network_address), "canonical compressed form"
    assert _anonymize_ip(v) == v, "idempotent"


def test_ipv4_and_passthrough():
    from app.main import _anonymize_ip
    assert _anonymize_ip("198.51.100.77") == "198.51.100.0"
    assert _anonymize_ip("198.51.100.0") == "198.51.100.0"
    assert _anonymize_ip("::ffff:198.51.100.77") == "198.51.100.0"
    for v in ("", None, "unknown", "localhost", "127.0.0.1", "::1", "not-an-ip"):
        assert _anonymize_ip(v) == v


def test_stored_old_values_are_normalised():
    from app.ip_anon import normalize_stored
    assert normalize_stored("2001:db8::a::0") == "2001:db8::"            # compressed, host kept
    assert normalize_stored("2a01:4f8:c0c:::0") == "2a01:4f8:c0c::"      # trailing '::'
    assert normalize_stored("2a01:4f8:1:2::0") == "2a01:4f8:1:2::"       # old form, no host bits
    assert normalize_stored("2a01:4f8:1:2::") == "2a01:4f8:1:2::"
    assert normalize_stored("198.51.100.0") == "198.51.100.0"
    assert normalize_stored("::ffff:1.2.3.4::0") == "1.2.3.0"
    assert normalize_stored("zz:zz::0") is None


@pytest_asyncio.fixture
async def keys(app_with_lifespan, ephemeral_signing_key):
    from app.main import API_KEYS, db_pool
    made, dids = [], []

    async def _key():
        key = f"mt_trl_{uuid.uuid4().hex}"
        async with db_pool.acquire() as conn:
            await conn.execute("INSERT INTO api_keys (key, email) VALUES ($1, $2)",
                               key, f"trl{uuid.uuid4().hex[:10]}@gmail.com")
        API_KEYS.add(key)
        made.append(key)
        return key

    yield _key, dids
    async with db_pool.acquire() as conn:
        for sql in ("DELETE FROM credentials WHERE subject_did = ANY($1)",
                    "DELETE FROM email_path_registrations WHERE did = ANY($1)",
                    "DELETE FROM agent_payer WHERE did = ANY($1)",
                    "DELETE FROM agent_source WHERE did = ANY($1)",
                    "DELETE FROM credit_balances WHERE did = ANY($1)"):
            try:
                await conn.execute(sql, dids)
            except Exception:  # noqa: BLE001 - a table this schema does not carry
                pass
        for sql, arg in (("UPDATE api_keys SET owner_did = NULL WHERE key = ANY($1)", made),
                         ("DELETE FROM agents WHERE did = ANY($1)", dids),
                         ("DELETE FROM api_keys WHERE key = ANY($1)", made)):
            try:
                await conn.execute(sql, arg)
            except Exception:  # noqa: BLE001 - a row another table still points at stays in the CI database
                pass
    for k in made:
        API_KEYS.discard(k)


async def _register_from(app, ip, key):
    from app.main import limiter
    limiter.reset()
    async with AsyncClient(transport=ASGITransport(app=app, client=(ip, 40000)),
                           base_url="http://test") as c:
        return await c.post("/identity/register", headers={"X-API-Key": key},
                            json={"display_name": f"trl-{uuid.uuid4().hex[:8]}", "platform": "test"})


async def test_registration_limit_holds_per_64(app_with_lifespan, keys):
    import app.main as main
    new_key, dids = keys
    limit = main.EMAIL_PATH_MAX_DIDS_PER_IP_24H
    p = _p48()
    hosts = [f"{p}::{i + 1:x}" for i in range(limit)] + [f"{p}:0:1:2:3:4"]
    codes = []
    for h in hosts:
        r = await _register_from(app_with_lifespan, h, await new_key())
        codes.append(r.status_code)
        if r.status_code == 200:
            dids.append(r.json()["did"])
    assert codes[:limit] == [200] * limit, codes
    assert codes[limit] == 429, codes
    async with main.db_pool.acquire() as conn:
        stored = {r["registration_ip"] for r in await conn.fetch(
            "SELECT registration_ip FROM agents WHERE did = ANY($1)", dids)}
    assert stored == {f"{p}::"}, stored


async def test_silence_two_different_64_register(app_with_lifespan, keys):
    new_key, dids = keys
    p = _p48()
    codes = []
    for h in (f"{p}:1::1", f"{p}:2::1"):
        r = await _register_from(app_with_lifespan, h, await new_key())
        codes.append(r.status_code)
        if r.status_code == 200:
            dids.append(r.json()["did"])
    assert codes == [200, 200], codes
