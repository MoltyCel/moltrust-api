"""Attack tests for POST /credits/deposit and POST /credits/transfer
(claims C072, C073, C075, C076).

Handlers alone, unchanged (tests/redteam/lab.py). The deposit's on-chain check
(app.usdc.verify_usdc_transfer) runs for real against the chain stub, which
answers eth_getTransactionReceipt from a table of receipts per test.
"""
import uuid

import pytest

from tests.redteam import factory, factory_b2, lab

DEPOSIT = "/credits/deposit"
TRANSFER = "/credits/transfer"
DEPOSIT_ADDR = "0x" + "5a" * 20


def _topic(addr):
    return "0x" + "00" * 12 + addr.lower().removeprefix("0x")


def _receipt(txh, *, sender, to=DEPOSIT_ADDR, token=None, amount_usdc=5, status=1):
    from app.usdc import TRANSFER_TOPIC, USDC_CONTRACT
    topic0 = TRANSFER_TOPIC if TRANSFER_TOPIC.startswith("0x") else "0x" + TRANSFER_TOPIC
    return {
        "transactionHash": txh, "status": hex(status), "blockNumber": hex(39_999_000),
        "blockHash": "0x" + "cd" * 32, "transactionIndex": "0x0", "gasUsed": hex(50_000),
        "cumulativeGasUsed": hex(50_000), "contractAddress": None, "from": sender,
        "to": token or USDC_CONTRACT, "effectiveGasPrice": hex(10_000_000),
        "logsBloom": "0x" + "00" * 256, "type": "0x2",
        "logs": [{"address": token or USDC_CONTRACT, "topics": [topic0, _topic(sender), _topic(to)],
                  "data": "0x" + hex(amount_usdc * 10 ** 6)[2:].rjust(64, "0"),
                  "blockNumber": hex(39_999_000), "transactionHash": txh, "transactionIndex": "0x0",
                  "blockHash": "0x" + "cd" * 32, "logIndex": "0x0", "removed": False}],
    }


@pytest.fixture
def receipts(monkeypatch, chain):
    """tx hash -> receipt (or None), served by the chain stub; deposit address set."""
    import app.usdc as usdc
    table = {}
    monkeypatch.setenv("BASE_ADDR", DEPOSIT_ADDR)
    monkeypatch.setattr(usdc, "_w3_cache", None)   # built anew under this test's stub
    chain.overrides["eth_getTransactionReceipt"] = lambda params: table.get(params[0])
    return table


def _txh():
    return "0x" + uuid.uuid4().hex + uuid.uuid4().hex


async def _post(handler, path, key, body):
    app = lab.isolated_app(handler)
    async with lab.client(app) as c:
        return await c.post(path, json=body, headers={"X-API-Key": key})


async def _balance(pool, did):
    async with pool.acquire() as conn:
        return await conn.fetchval("SELECT balance FROM credit_balances WHERE did = $1", did)


async def _claimed(pool, txh):
    async with pool.acquire() as conn:
        return await conn.fetchval("SELECT count(*) FROM usdc_deposits WHERE tx_hash = $1", txh)


async def _agent_with_wallet(pool, balance=0):
    acct = factory_b2.wallet()
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        key = await factory.key_for(conn, did, balance=balance)
        await factory_b2.bound_wallet(conn, did, acct.address)
    return did, key, acct.address


@pytest.mark.asyncio
async def test_c072_deposit_refused_for_non_owner(pool, receipts):
    """C072: a valid key of another DID claiming a deposit for this DID is 403 and nothing is credited; silence: the owner claims it."""
    did, key, wallet = await _agent_with_wallet(pool)
    _, k_other, _ = await _agent_with_wallet(pool)
    txh = _txh()
    receipts[txh] = _receipt(txh, sender=wallet)
    r = await _post("credits_deposit", DEPOSIT, k_other, {"tx_hash": txh, "did": did})
    assert r.status_code == 403
    assert await _claimed(pool, txh) == 0 and await _balance(pool, did) == 0
    r = await _post("credits_deposit", DEPOSIT, key, {"tx_hash": txh, "did": did})
    assert r.status_code == 200, r.text
    assert await _balance(pool, did) == 500


@pytest.mark.asyncio
async def test_c073_deposit_only_for_verified_usdc_transfer(pool, receipts):
    """C073: a nonexistent, reverted, wrong-token and wrong-recipient tx_hash credit nothing; silence: a USDC transfer to the deposit address is credited once."""
    did, key, wallet = await _agent_with_wallet(pool)
    bad = {}
    bad["missing"] = _txh()
    bad["reverted"] = _txh()
    receipts[bad["reverted"]] = _receipt(bad["reverted"], sender=wallet, status=0)
    bad["wrong_token"] = _txh()
    receipts[bad["wrong_token"]] = _receipt(bad["wrong_token"], sender=wallet, token="0x" + "77" * 20)
    bad["wrong_recipient"] = _txh()
    receipts[bad["wrong_recipient"]] = _receipt(bad["wrong_recipient"], sender=wallet, to="0x" + "66" * 20)
    for name, txh in bad.items():
        r = await _post("credits_deposit", DEPOSIT, key, {"tx_hash": txh, "did": did})
        assert r.status_code == 400, (name, r.status_code, r.text)
        assert await _claimed(pool, txh) == 0, name
    assert await _balance(pool, did) == 0
    good = _txh()
    receipts[good] = _receipt(good, sender=wallet, amount_usdc=3)
    r = await _post("credits_deposit", DEPOSIT, key, {"tx_hash": good, "did": did})
    assert r.status_code == 200, r.text
    assert r.json()["credits_granted"] == 300
    r = await _post("credits_deposit", DEPOSIT, key, {"tx_hash": good, "did": did})
    assert r.status_code == 409
    assert await _balance(pool, did) == 300


@pytest.mark.asyncio
async def test_c075_deposit_from_wallet_not_bound_to_claimant(pool, receipts):
    """C075: a transfer from an unbound wallet and from a wallet bound to another DID is refused; silence: a transfer from the claimant's bound wallet is credited."""
    did, key, wallet = await _agent_with_wallet(pool)
    _, _, foreign_wallet = await _agent_with_wallet(pool)
    stranger = factory_b2.wallet().address
    for sender in (stranger, foreign_wallet):
        txh = _txh()
        receipts[txh] = _receipt(txh, sender=sender)
        r = await _post("credits_deposit", DEPOSIT, key, {"tx_hash": txh, "did": did})
        assert r.status_code == 403
        assert await _claimed(pool, txh) == 0
    assert await _balance(pool, did) == 0
    txh = _txh()
    receipts[txh] = _receipt(txh, sender=wallet)
    assert (await _post("credits_deposit", DEPOSIT, key, {"tx_hash": txh, "did": did})).status_code == 200


@pytest.mark.asyncio
async def test_c076_transfer_refused_for_non_owner(pool):
    """C076: a valid key of another DID or of no DID cannot move credits out of from_did; silence: the owner of from_did transfers."""
    async with pool.acquire() as conn:
        victim = await factory.agent(conn)
        k_victim = await factory.key_for(conn, victim, balance=1000)
        thief = await factory.agent(conn)
        k_thief = await factory.key_for(conn, thief, balance=0)
        k_nobody = await factory.key_for(conn, None)
    body = {"from_did": victim, "to_did": thief, "amount": 400}
    for k in (k_thief, k_nobody):
        assert (await _post("credits_transfer", TRANSFER, k, body)).status_code == 403
    assert await _balance(pool, victim) == 1000 and await _balance(pool, thief) == 0
    r = await _post("credits_transfer", TRANSFER, k_victim, body)
    assert r.status_code == 200, r.text
    assert await _balance(pool, victim) == 600 and await _balance(pool, thief) == 400
