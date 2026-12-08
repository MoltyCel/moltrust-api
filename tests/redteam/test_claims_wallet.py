"""Attack tests for GET /wallet/{address} (claim C040).

Handler alone, unchanged (tests/redteam/lab.py).
"""
import pytest

from tests.redteam import factory, factory_b2, lab

LETTER_GRADES = {"A+", "A", "A-", "B+", "B", "B-", "C+", "C", "C-", "D", "E", "F"}


async def _wallet(address):
    app = lab.isolated_app("wallet_shadow_score")
    async with lab.client(app) as c:
        return await c.get("/wallet/" + address)


@pytest.mark.asyncio
async def test_c040_revoked_did_wallet_has_no_grade(pool):
    """C040: the wallet of a revoked, high-scoring DID gets no grade and verified:false; silence: a live DID's wallet is graded and verified."""
    w_rev, w_live = factory_b2.wallet().address, factory_b2.wallet().address
    async with pool.acquire() as conn:
        rev = await factory.agent(conn, wallet=w_rev)
        await factory.seed_score(conn, rev, 95.0)
        await conn.execute("UPDATE agents SET revoked_at = now(), revocation_reason = 'rt' WHERE did = $1", rev)
        live = await factory.agent(conn, wallet=w_live)
        await factory.seed_score(conn, live, 95.0)
    r = await _wallet(w_rev)
    assert r.status_code == 200
    b = r.json()
    assert b["verified"] is False
    assert b["grade"] not in LETTER_GRADES
    assert b["trust_score"] is None
    s = (await _wallet(w_live)).json()
    assert s["verified"] is True
    assert s["grade"] in LETTER_GRADES
