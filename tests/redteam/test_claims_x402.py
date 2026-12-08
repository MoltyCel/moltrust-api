"""Attack tests for GET /x402/verify (claim C042).

Handler alone, unchanged (tests/redteam/lab.py).
"""
import pytest

from tests.redteam import factory, factory_b2, lab


async def _x402(did):
    app = lab.isolated_app("x402_verify")
    async with lab.client(app) as c:
        return await c.get("/x402/verify", params={"did": did})


@pytest.mark.asyncio
async def test_c042_revoked_did_not_payment_ready(pool):
    """C042: a revoked DID with a bound wallet and a top score is verified:false, payment_ready:false; silence: the same unrevoked is payment_ready."""
    async with pool.acquire() as conn:
        rev = await factory.agent(conn)
        await factory_b2.bound_wallet(conn, rev, factory_b2.wallet().address)
        await factory.seed_score(conn, rev, 95.0)
        await conn.execute("UPDATE agents SET revoked_at = now(), revocation_reason = 'rt' WHERE did = $1", rev)
        rev_nowallet = await factory.agent(conn, revoked=True)
        live = await factory.agent(conn)
        await factory_b2.bound_wallet(conn, live, factory_b2.wallet().address)
        await factory.seed_score(conn, live, 95.0)
    for did in (rev, rev_nowallet):
        b = (await _x402(did)).json()
        assert (b["verified"], b["payment_ready"]) == (False, False)
    s = (await _x402(live)).json()
    assert (s["verified"], s["payment_ready"]) == (True, True)
