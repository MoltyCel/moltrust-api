"""Attack tests for POST /identity/bind (claims C041, C074, C088, C089, C090).

Handler alone, unchanged (tests/redteam/lab.py). Blockscout is answered
in-process (factory_b2.fake_blockscout), ownerOf by the chain stub.
"""
import time

import pytest

from tests.redteam import factory, factory_b2, lab

BIND = "/identity/bind"


async def _bind(body, key=None):
    import app.main as main
    async with main.db_pool.acquire() as conn:
        await factory_b2.ensure_bind_schema(conn)
    app = lab.isolated_app("bind_wallet")
    headers = {"X-API-Key": key} if key else {}
    async with lab.client(app) as c:
        return await c.post(BIND, json=body, headers=headers)


async def _row(pool, did):
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT wallet_address, wallet_bound_at, erc8004_agent_id FROM agents WHERE did = $1", did)


@pytest.mark.asyncio
async def test_c041_bind_needs_owner_key(pool, monkeypatch):
    """C041: bind without a key and with another DID's key is refused; silence: the owner's key with a valid signature binds."""
    factory_b2.fake_blockscout(monkeypatch, "0x0", [])
    async with pool.acquire() as conn:
        owner = await factory.agent(conn)
        other = await factory.agent(conn)
        k_owner = await factory.key_for(conn, owner)
        k_other = await factory.key_for(conn, other)
    acct = factory_b2.wallet()
    body = factory_b2.bind_body(acct, owner)
    assert (await _bind(body)).status_code == 401
    assert (await _bind(body, k_other)).status_code == 403
    assert (await _row(pool, owner))["wallet_address"] is None
    r = await _bind(body, k_owner)
    assert r.status_code == 200, r.text
    assert (await _row(pool, owner))["wallet_address"] == acct.address


@pytest.mark.asyncio
async def test_c074_bind_signature_nonce_and_uniqueness(pool, monkeypatch):
    """C074: expired nonce, foreign-wallet signature, nonce of another DID and a wallet bound elsewhere are refused; silence: a fresh signed nonce binds."""
    import app.main as main
    factory_b2.fake_blockscout(monkeypatch, "0x0", [])
    async with pool.acquire() as conn:
        owner = await factory.agent(conn)
        k_owner = await factory.key_for(conn, owner)
        holder = await factory.agent(conn)
    acct, intruder = factory_b2.wallet(), factory_b2.wallet()

    real = time.time
    with monkeypatch.context() as m:
        m.setattr(time, "time", lambda: real() - 301)
        stale = main._generate_nonce(owner)
    assert (await _bind(factory_b2.bind_body(acct, owner, nonce=stale), k_owner)).status_code == 400
    assert (await _bind(factory_b2.bind_body(acct, owner, nonce=main._generate_nonce(holder)),
                        k_owner)).status_code == 400
    assert (await _bind(factory_b2.bind_body(acct, owner, signer=intruder), k_owner)).status_code == 401
    forged = main._generate_nonce(owner).split(":")[0] + ":" + "0" * 16
    assert (await _bind(factory_b2.bind_body(acct, owner, nonce=forged), k_owner)).status_code == 400
    assert (await _row(pool, owner))["wallet_address"] is None

    taken = factory_b2.wallet()
    async with pool.acquire() as conn:
        await factory_b2.bound_wallet(conn, holder, taken.address)
    assert (await _bind(factory_b2.bind_body(taken, owner), k_owner)).status_code == 409
    assert (await _row(pool, holder))["wallet_address"] == taken.address

    assert (await _bind(factory_b2.bind_body(acct, owner), k_owner)).status_code == 200


@pytest.mark.asyncio
async def test_c088_bind_never_overwrites_erc8004_link(pool, monkeypatch, chain):
    """C088: a wallet owning ERC-8004 id 777 bound to a DID already linked to 555 leaves 555; silence: an unlinked DID gets 777."""
    acct = factory_b2.wallet()
    factory_b2.fake_blockscout(monkeypatch, acct.address, [777])
    chain.overrides["eth_call"] = factory_b2.owner_of_answer(acct.address)
    async with pool.acquire() as conn:
        linked = await factory.agent(conn)
        await conn.execute("UPDATE agents SET erc8004_agent_id = 555 WHERE did = $1", linked)
        k_linked = await factory.key_for(conn, linked)
        fresh = await factory.agent(conn)
        k_fresh = await factory.key_for(conn, fresh)
    r = await _bind(factory_b2.bind_body(acct, linked), k_linked)
    assert r.status_code == 200, r.text
    assert (await _row(pool, linked))["erc8004_agent_id"] == 555
    # free the wallet for the silence case
    async with pool.acquire() as conn:
        await conn.execute("UPDATE agents SET wallet_address = NULL WHERE did = $1", linked)
    r = await _bind(factory_b2.bind_body(acct, fresh), k_fresh)
    assert r.status_code == 200, r.text
    assert (await _row(pool, fresh))["erc8004_agent_id"] == 777


@pytest.mark.asyncio
async def test_c089_slow_or_failing_erc8004_lookup_binds_unlinked(pool, monkeypatch, chain):
    """C089: an ownerOf that fails or takes longer than 2 s leaves the bind standing, no link written, no agent id answered; silence: a working RPC links."""
    acct_fail, acct_slow, acct_ok = factory_b2.wallet(), factory_b2.wallet(), factory_b2.wallet()
    async with pool.acquire() as conn:
        d_fail = await factory.agent(conn)
        d_slow = await factory.agent(conn)
        d_ok = await factory.agent(conn)
        keys = {d: await factory.key_for(conn, d) for d in (d_fail, d_slow, d_ok)}

    factory_b2.fake_blockscout(monkeypatch, acct_fail.address, [901])
    chain.fail = True
    r = await _bind(factory_b2.bind_body(acct_fail, d_fail), keys[d_fail])
    chain.fail = False
    assert r.status_code == 200, r.text
    assert (r.json()["erc8004"] or {}).get("agent_id") is None
    row = await _row(pool, d_fail)
    assert row["wallet_address"] == acct_fail.address and row["erc8004_agent_id"] is None

    def slow(params):
        time.sleep(2.6)
        return factory_b2.owner_of_answer(acct_slow.address)

    factory_b2.fake_blockscout(monkeypatch, acct_slow.address, [902])
    chain.overrides["eth_call"] = slow
    t0 = time.monotonic()
    r = await _bind(factory_b2.bind_body(acct_slow, d_slow), keys[d_slow])
    assert time.monotonic() - t0 < 2.5
    assert r.status_code == 200, r.text
    assert (r.json()["erc8004"] or {}).get("agent_id") is None
    row = await _row(pool, d_slow)
    assert row["wallet_address"] == acct_slow.address and row["erc8004_agent_id"] is None

    factory_b2.fake_blockscout(monkeypatch, acct_ok.address, [903])
    chain.overrides["eth_call"] = factory_b2.owner_of_answer(acct_ok.address)
    r = await _bind(factory_b2.bind_body(acct_ok, d_ok), keys[d_ok])
    assert r.status_code == 200
    assert (await _row(pool, d_ok))["erc8004_agent_id"] == 903, (r.text, chain.calls[-3:])


@pytest.mark.asyncio
async def test_c090_only_owned_agent_id_is_linked(pool, monkeypatch, chain):
    """C090: a candidate id whose ownerOf is another wallet is not linked; silence: the id owned by the wallet is linked."""
    acct, stranger = factory_b2.wallet(), factory_b2.wallet()
    async with pool.acquire() as conn:
        d1 = await factory.agent(conn)
        d2 = await factory.agent(conn)
        k1 = await factory.key_for(conn, d1)
        k2 = await factory.key_for(conn, d2)
    factory_b2.fake_blockscout(monkeypatch, acct.address, [811])
    chain.overrides["eth_call"] = factory_b2.owner_of_answer(stranger.address)
    r = await _bind(factory_b2.bind_body(acct, d1), k1)
    assert r.status_code == 200, r.text
    assert (await _row(pool, d1))["erc8004_agent_id"] is None
    assert (r.json()["erc8004"] or {}).get("linked") is not True

    acct2 = factory_b2.wallet()
    factory_b2.fake_blockscout(monkeypatch, acct2.address, [812])
    chain.overrides["eth_call"] = factory_b2.owner_of_answer(acct2.address)
    r = await _bind(factory_b2.bind_body(acct2, d2), k2)
    assert (await _row(pool, d2))["erc8004_agent_id"] == 812, r.text
