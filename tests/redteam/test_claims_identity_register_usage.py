"""Attack tests for POST /identity/register-usage (claims C104-C107).

Handler alone, unchanged (tests/redteam/lab.py), for minting and idempotency.
What the minted key may spend is decided by the credit middleware, and the
per-IP limit is a decorator; those parts run against the full application with
the limiter reset before and after. The caller address comes in as X-Real-IP
from the loopback peer, which the app trusts as a proxy.
"""
import asyncio
import uuid

import pytest

from tests.redteam import factory, factory_b3, lab

USAGE = "/identity/register-usage"


def _caller():
    return {"X-Real-IP": factory_b3.doc_ip(), "User-Agent": f"rt-agent/{uuid.uuid4().hex[:8]}"}


async def _usage(headers, body=None):
    app = lab.isolated_app("register_on_use")
    async with lab.client(app) as c:
        return await c.post(USAGE, json=body or {}, headers=headers)


async def _keys_of(pool, did):
    async with pool.acquire() as conn:
        return await conn.fetchval("SELECT count(*) FROM api_keys WHERE owner_did = $1", did)


@pytest.mark.asyncio
async def test_c104_parallel_first_calls_mint_one_did_and_key(pool):
    """C104: four parallel first calls from one fingerprint mint one DID and one key; silence: a single first call mints one DID and key."""
    who, n = _caller(), factory_b3.name()
    rs = await asyncio.gather(*[_usage(who, {"display_name": n}) for _ in range(4)])
    created = [r for r in rs if r.status_code == 200]
    assert len(created) == 1, [r.status_code for r in rs]
    did = created[0].json()["did"]
    assert all(r.status_code == 409 and r.json()["did"] == did and "api_key" not in r.json()
               for r in rs if r is not created[0])
    assert await _keys_of(pool, did) == 1
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM agents WHERE display_name = $1", n) == 1

    single = await _usage(_caller())
    assert single.status_code == 200 and single.json()["api_key"]
    assert await _keys_of(pool, single.json()["did"]) == 1


@pytest.mark.asyncio
async def test_c105_minted_key_has_no_spendable_credits(pool):
    """C105: the minted key is refused on a metered endpoint and nothing is charged or written; silence: it works on a free-tier verify endpoint."""
    import app.main as main
    first = await _usage(_caller())
    assert first.status_code == 200, first.text
    did, key = first.json()["did"], first.json()["api_key"]
    assert first.json()["credits"]["balance"] == 0
    async with pool.acquire() as conn:
        target = await factory.agent(conn)
    main.limiter.reset()
    try:
        async with lab.client(main.app) as c:
            metered = await c.post("/reputation/rate", json={"from_did": did, "to_did": target, "score": 4},
                                   headers={"X-API-Key": key})
            free = await c.get(f"/identity/verify/{target}", headers={"X-API-Key": key})
    finally:
        main.limiter.reset()
    assert metered.status_code == 402
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM ratings WHERE from_did = $1", did) == 0
        assert await conn.fetchval("SELECT balance FROM credit_balances WHERE did = $1", did) == 0
    assert free.status_code == 200, free.text
    assert free.json()["did"] == target


@pytest.mark.asyncio
async def test_c106_rate_limited_per_ip_on_full_app(pool):
    """C106: a burst from one IP (fresh User-Agent each call) meets 429 after the limit on the full app; silence: calls under the limit are answered, another IP still is."""
    import app.main as main
    from app.usage_register import RATE_LIMIT
    limit = int(RATE_LIMIT.split("/")[0])
    ip = factory_b3.doc_ip()
    main.limiter.reset()
    try:
        async with lab.client(main.app) as c:
            codes = [(await c.post(USAGE, json={}, headers={"X-Real-IP": ip,
                                                           "User-Agent": f"rt/{uuid.uuid4().hex}"})).status_code
                     for _ in range(limit + 2)]
            elsewhere = await c.post(USAGE, json={}, headers=_caller())
    finally:
        main.limiter.reset()
    assert codes[:limit] == [200] * limit, codes
    assert codes[limit:] == [429, 429]
    assert elsewhere.status_code == 200


@pytest.mark.asyncio
async def test_c107_repeat_call_409_existing_did_no_key_first_key_valid(pool):
    """C107: a repeat call answers 409 with the same DID and no key, creates nothing, and the first key still authenticates; silence: the first call returns a DID and a key."""
    import app.main as main
    from app.credits import resolve_did_from_api_key
    who = _caller()
    first = await _usage(who)
    assert first.status_code == 200, first.text
    did, key = first.json()["did"], first.json()["api_key"]
    assert did.startswith("did:moltrust:") and key
    async with pool.acquire() as conn:
        agents_before = await conn.fetchval("SELECT count(*) FROM agents")
    for body in ({}, {"display_name": "rt-again", "platform": "test"}):
        again = await _usage(who, body)
        assert again.status_code == 409
        b = again.json()
        assert b["did"] == did
        assert "api_key" not in b and key not in again.text
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM agents") == agents_before
        assert await conn.fetchval("SELECT count(*) FROM api_keys WHERE owner_did = $1", did) == 1
        assert await conn.fetchval("SELECT active FROM api_keys WHERE key = $1", key) is True
        assert await resolve_did_from_api_key(conn, key) == did
    assert main.verify_api_key(key) == key
