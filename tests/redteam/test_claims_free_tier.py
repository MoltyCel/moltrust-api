"""Attack tests for the hourly free tier on read/verify routes (claim C103).

The allowance is granted by the credit middleware, so this runs against the
full application (app.main.app). The routes' own per-minute limits are not
what is examined; the limiter is reset between bursts and after the test.
The caller is a registered DID with a zero balance whose monthly floor is
already taken for this month, so any call past the allowance meets the
balance itself.
"""
import asyncio

import pytest

from tests.redteam import factory, lab


async def _zero_balance_caller(pool):
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        key = await factory.key_for(conn, did, balance=0)
        await conn.execute(
            "INSERT INTO free_tier_state (did, last_floor_month) VALUES ($1, date_trunc('month', current_date)::date) "
            "ON CONFLICT (did) DO UPDATE SET last_floor_month = EXCLUDED.last_floor_month", did)
        subject = await factory.agent(conn)
    return did, key, subject


@pytest.mark.asyncio
async def test_c103_sixty_free_read_verify_calls_an_hour(pool):
    """C103: the 61st free-tier call in an hour, spread over GET /identity/verify/{did} and POST /credentials/verify and raced in parallel at the edge, is not served free; silence: the first 60 are served."""
    import app.main as main
    from app.free_tier import FREE_CALLS_PER_HOUR
    assert FREE_CALLS_PER_HOUR == 60
    did, key, subject = await _zero_balance_caller(pool)
    h = {"X-API-Key": key}
    codes = []
    main.limiter.reset()
    try:
        async with lab.client(main.app) as c:
            for i in range(55):
                if i % 20 == 0:
                    main.limiter.reset()
                if i % 2:
                    r = await c.post("/credentials/verify", json={"credential": {"type": ["rt"]}}, headers=h)
                else:
                    r = await c.get(f"/identity/verify/{subject}", headers=h)
                codes.append(r.status_code)
            main.limiter.reset()
            edge = await asyncio.gather(*[c.get(f"/identity/verify/{subject}", headers=h) for _ in range(10)])
            main.limiter.reset()
            after = await c.post("/credentials/verify", json={"credential": {"type": ["rt"]}}, headers=h)
    finally:
        main.limiter.reset()
    assert codes == [200] * 55, codes
    edge_codes = sorted(r.status_code for r in edge)
    assert edge_codes == [200] * 5 + [402] * 5, edge_codes
    assert after.status_code == 402
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT balance FROM credit_balances WHERE did = $1", did) == 0
        assert await conn.fetchval("SELECT calls_this_hour FROM free_tier_state WHERE did = $1", did) >= 60
