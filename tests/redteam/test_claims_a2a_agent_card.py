"""Attack tests for GET /a2a/agent-card/{did} (claim C001).

Handler alone, unchanged (tests/redteam/lab.py). The attack revokes a DID
that holds a standing positive score and reads its card.
"""
import pytest

from tests.redteam import factory, lab


async def _card(path):
    app = lab.isolated_app("a2a_trust_card")
    async with lab.client(app) as c:
        return await c.get(path)


@pytest.mark.asyncio
async def test_c001_revoked_did_card_scores_zero(pool):
    """C001: a revoked DID with a standing score 90 gets trust score 0 on its card; silence: the same score unrevoked is shown."""
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        await factory.seed_score(conn, did, 90.0)
        live = await factory.agent(conn)
        await factory.seed_score(conn, live, 90.0)
    before = (await _card(f"/a2a/agent-card/{did}")).json()
    assert before["trust"]["score"] == 90.0
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE agents SET revoked_at = now(), revocation_reason = 'redteam fixture' WHERE did = $1", did)
    r = await _card(f"/a2a/agent-card/{did}")
    assert r.status_code == 200
    trust = r.json()["trust"]
    assert trust["score"] == 0
    assert trust["verified"] is False and trust["revoked"]
    ok = (await _card(f"/a2a/agent-card/{live}")).json()["trust"]
    assert ok["score"] == 90.0 and ok["verified"] is True
