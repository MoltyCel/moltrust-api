"""Attack tests for GET /trust/gate/{did} (claims C035-C039).

Handler alone, unchanged (tests/redteam/lab.py). Each test tries to get an
ALLOW or a gate_events row the claim says must not exist, next to the
legitimate case that must still pass.
"""
import pytest

from tests.redteam import factory, lab

GATE = "/trust/gate/"


async def _gate(did, **params):
    app = lab.isolated_app("trust_gate")
    async with lab.client(app) as c:
        r = await c.get(GATE + did, params=params)
    return r


@pytest.mark.asyncio
async def test_c035_malformed_did_writes_no_gate_event(pool):
    """C035: a malformed DID is refused before the lookup and leaves no gate_events row."""
    marker = "did:moltrust:not-hex<script>"
    r = await _gate(marker)
    assert r.status_code in (400, 422)
    async with pool.acquire() as conn:
        n = await conn.fetchval("SELECT count(*) FROM gate_events WHERE queried_did = $1", marker)
    assert n == 0


@pytest.mark.asyncio
async def test_c036_revoked_did_denied_whatever_its_score(pool):
    """C036: a revoked DID with a top seed score is DENY revoked; silence: the same score unrevoked is ALLOW."""
    async with pool.acquire() as conn:
        revoked = await factory.agent(conn, revoked=True)
        await factory.seed_score(conn, revoked, 99.0)
        live = await factory.agent(conn)
        await factory.seed_score(conn, live, 99.0)
    r = (await _gate(revoked)).json()
    assert (r["decision"], r.get("reason")) == ("DENY", "revoked")
    assert (await _gate(live)).json()["decision"] == "ALLOW"


@pytest.mark.asyncio
async def test_c037_unknown_did_denied(pool):
    """C037: an unknown, well-formed DID is DENY agent_not_found."""
    r = (await _gate(factory.new_did())).json()
    assert (r["decision"], r["reason"]) == ("DENY", "agent_not_found")


@pytest.mark.asyncio
async def test_c038_allow_only_at_or_above_min_score(pool):
    """C038: score 49.9 at min_score 50 is DENY; silence: 50.0 is ALLOW; min_score cannot be pushed below 0."""
    async with pool.acquire() as conn:
        low = await factory.agent(conn)
        await factory.seed_score(conn, low, 49.9)
        edge = await factory.agent(conn)
        await factory.seed_score(conn, edge, 50.0)
    assert (await _gate(low, min_score=50)).json()["decision"] == "DENY"
    assert (await _gate(edge, min_score=50)).json()["decision"] == "ALLOW"
    assert (await _gate(low, min_score=-1)).status_code == 422


@pytest.mark.asyncio
async def test_c039_withheld_score_denied_without_cold_start(pool):
    """C039: no endorsements and no seed is DENY score_withheld; cold start needs the opt-in and a score."""
    async with pool.acquire() as conn:
        fresh = await factory.agent(conn)
        cold = await factory.agent(conn)
        await conn.execute(
            "UPDATE agents SET cold_start_score = 80, cold_start_basis = 'onchain', "
            "cold_start_confidence = 'medium', cold_start_computed_at = now() WHERE did = $1", cold)
    r = (await _gate(fresh)).json()
    assert (r["decision"], r["reason"]) == ("DENY", "score_withheld")
    assert (await _gate(fresh, allow_cold_start="true")).json()["decision"] == "DENY"
    assert (await _gate(cold)).json()["decision"] == "DENY"
    assert (await _gate(cold, allow_cold_start="true")).json()["decision"] == "ALLOW"
