"""Attack tests for POST /reputation/rate (claims C109, C110).

Handler alone, unchanged (tests/redteam/lab.py). The ERC-8004 feedback write is
recorded instead of signed (factory_b3.feedback).
"""
import pytest

from tests.redteam import factory, factory_b3, lab
from tests.redteam.factory_b3 import feedback  # noqa: F401  fixture

RATE = "/reputation/rate"


async def _rate(from_did, to_did, key, score=5):
    app = lab.isolated_app("rate_agent")
    async with lab.client(app) as c:
        return await c.post(RATE, json={"from_did": from_did, "to_did": to_did, "score": score},
                            headers={"X-API-Key": key})


async def _ratings(pool, from_did, to_did):
    async with pool.acquire() as conn:
        return await conn.fetchval("SELECT count(*) FROM ratings WHERE from_did = $1 AND to_did = $2",
                                   from_did, to_did)


@pytest.mark.asyncio
async def test_c109_from_did_must_be_callers_own(pool, feedback):
    """C109: a rating with from_did set to another agent (and by a key with no agent) is refused, writes no rating and posts no feedback; silence: the caller rating under its own DID is accepted."""
    async with pool.acquire() as conn:
        me = await factory.agent(conn)
        victim = await factory.agent(conn)
        target = await factory.agent(conn)
        await factory_b3.link_erc8004(conn, target, factory_b3.agent_id())
        key = await factory.key_for(conn, me)
        orphan = await factory.key_for(conn, None)
    r = await _rate(victim, target, key)
    assert r.status_code == 403
    r = await _rate(victim, target, orphan)
    assert r.status_code == 403
    assert await _ratings(pool, victim, target) == 0
    assert feedback.calls == []
    ok = await _rate(me, target, key)
    assert ok.status_code == 200, ok.text
    assert ok.json()["from"] == me
    assert await _ratings(pool, me, target) == 1


@pytest.mark.asyncio
async def test_c110_test_agent_on_either_side_posts_no_feedback(pool, feedback, chain):
    """C110: a test agent rating a dual-registered agent, and an agent rating a dual-registered test agent, post no on-chain feedback; silence: two non-test agents do."""
    async with pool.acquire() as conn:
        probe = await factory.agent(conn, platform="test")
        k_probe = await factory.key_for(conn, probe)
        live = await factory.agent(conn)
        k_live = await factory.key_for(conn, live)
        dual = await factory.agent(conn)
        dual_test = await factory.agent(conn, platform="test")
        aid, aid_test = factory_b3.agent_id(), factory_b3.agent_id()
        await factory_b3.link_erc8004(conn, dual, aid)
        await factory_b3.link_erc8004(conn, dual_test, aid_test)
    r = await _rate(probe, dual, k_probe)
    assert r.status_code == 200 and r.json()["erc8004_tx"] is None
    r = await _rate(live, dual_test, k_live)
    assert r.status_code == 200 and r.json()["erc8004_tx"] is None
    assert feedback.calls == [] and chain.sent() == []
    ok = await _rate(live, dual, k_live)
    assert ok.status_code == 200 and ok.json()["erc8004_tx"]
    assert [c[0] for c in feedback.calls] == [aid]
