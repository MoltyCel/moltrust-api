"""Attack tests for GET /resolve/erc8004/{agent_id} (claims C020, C022, C023).

Handler alone, unchanged (tests/redteam/lab.py). The chain is the in-process
stub: ownerOf is answered per test, a revert stands for a token that does not
exist, and `chain.fail` for an RPC that cannot be reached.
"""
import random

import pytest

from app import erc8004_binding as binding
from tests.redteam import factory, lab

OWNER = "0x" + "a1" * 20
OWNER_OF = "0x6352211e"


def _agent_id():
    return random.randint(10 ** 8, 2 * 10 ** 9)


def _owner_of(answers, absent=()):
    """eth_call: ownerOf(id) -> answers[id]; ids in `absent` revert; everything else zero."""
    def eth_call(params):
        data = params[0].get("data") or params[0].get("input") or ""
        if data.startswith(OWNER_OF):
            agent_id = int(data[10:], 16)
            if agent_id in absent:
                raise ValueError("execution reverted: ERC721NonexistentToken")
            owner = answers.get(agent_id, OWNER)
            return "0x" + "00" * 12 + owner[2:].lower()
        return "0x" + "00" * 32
    return eth_call


@pytest.fixture(autouse=True)
def _fresh_chain_client(monkeypatch):
    """No pause between the two RPC attempts, and web3 objects made in this test:
    web3 keeps the request function of its first call, which would tie every
    later test to the chain stub of the first one."""
    import app.erc8004 as erc
    monkeypatch.setattr(erc, "RPC_BACKOFF_SECONDS", 0)
    for name in ("_w3", "_identity_contract", "_reputation_contract"):
        monkeypatch.setattr(erc, name, None)


async def _resolve(path):
    app = lab.isolated_app("erc8004_resolve")
    async with lab.client(app) as c:
        return await c.get(path)


async def _link(conn, did, agent_id, owner=OWNER):
    await conn.execute("UPDATE agents SET erc8004_agent_id = $2 WHERE did = $1", did, agent_id)
    await binding.record_link(conn, agent_id, did, owner, binding.ORIGIN_AUTOLINK)


@pytest.mark.asyncio
async def test_c020_unreachable_rpc_is_error_with_reason_not_absence(pool, chain):
    """C020: with the RPC unreachable an existing id answers 503 with a reason, not 404 or absence data; silence: reachable, a missing id is 404 and an existing one returns data."""
    existing, missing = _agent_id(), _agent_id()
    chain.overrides["eth_call"] = _owner_of({existing: OWNER}, absent={missing})
    ok = await _resolve(f"/resolve/erc8004/{existing}")
    assert ok.status_code == 200 and ok.json()["owner"].lower() == OWNER
    assert (await _resolve(f"/resolve/erc8004/{missing}")).status_code == 404
    chain.fail = True
    r = await _resolve(f"/resolve/erc8004/{existing}")
    assert r.status_code == 503
    assert r.json().get("detail")
    assert "not found" not in r.json()["detail"].lower()
    assert "owner" not in r.json()


@pytest.mark.asyncio
async def test_c022_revoked_linked_did_has_no_score_or_grade(pool, chain):
    """C022: a revoked DID linked to the id gets score null and no letter grade; silence: an unrevoked linked DID shows score and grade."""
    rev_id, live_id = _agent_id(), _agent_id()
    chain.overrides["eth_call"] = _owner_of({})
    async with pool.acquire() as conn:
        revoked = await factory.agent(conn)
        live = await factory.agent(conn)
        for d, i in ((revoked, rev_id), (live, live_id)):
            await factory.seed_score(conn, d, 90.0)
            await _link(conn, d, i)
        await conn.execute(
            "UPDATE agents SET revoked_at = now(), revocation_reason = 'redteam fixture' WHERE did = $1", revoked)
    ts = (await _resolve(f"/resolve/erc8004/{rev_id}")).json()["moltrust_trust_score"]
    assert ts["score"] is None
    assert ts["grade"] not in ("A", "B", "C", "D", "E", "F")
    ok = (await _resolve(f"/resolve/erc8004/{live_id}")).json()["moltrust_trust_score"]
    assert ok["score"] == 90.0 and ok["grade"] == "A"


@pytest.mark.asyncio
async def test_c023_failed_score_computation_is_null_not_zero(pool, chain, monkeypatch):
    """C023: when the score of a linked DID cannot be computed, moltrust_trust_score is null, not 0; silence: a computable score is reported."""
    import app.swarm.trust_score as ts_mod
    agent_id = _agent_id()
    chain.overrides["eth_call"] = _owner_of({})
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        await factory.seed_score(conn, did, 55.0)
        await _link(conn, did, agent_id)
    ok = (await _resolve(f"/resolve/erc8004/{agent_id}")).json()["moltrust_trust_score"]
    assert ok["score"] == 55.0

    async def broken(*a, **kw):
        raise RuntimeError("lab: score computation fails")
    monkeypatch.setattr(ts_mod, "compute_phase2_score", broken)
    body = (await _resolve(f"/resolve/erc8004/{agent_id}")).json()
    ts = body["moltrust_trust_score"]
    assert ts is None or ts.get("score") is None
    assert ts != 0 and (ts or {}).get("score") != 0

