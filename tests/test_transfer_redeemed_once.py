"""K6-04 (ops KLASSEN-SWEEP-1219): one USDC transfer is redeemed once.

POST /credits/deposit, the USDC poller and MoltGuard's x402 rails all accept a
USDC transfer to the same address, BASE_ADDR (app/payment_address.py; the x402
payTo, compared live on 19.12.2026). Until this fix each rail had its own
replay table: usdc_deposits for the two deposit paths, x402_receipts for
MoltGuard. One transfer from a bound wallet could therefore buy a paid
MoltGuard answer and be credited again as 100 credits per USDC, in either
order, and the hourly poller credited every x402 payment from a bound wallet
without anyone asking.

The shared guard is x402_receipts.tx_hash (PRIMARY KEY, lower case). Both
deposit paths now claim the hash there, in the transaction that grants the
credits; MoltGuard's claimTxHash already inserts there with ON CONFLICT DO
NOTHING and refuses a hash it cannot claim.

The chain is stubbed; everything below it runs against the test database.
"""
import importlib
import uuid
from pathlib import Path

import pytest

DEPOSIT_PATH = "credits/deposit"
# MoltGuard's claim, verbatim from src/services/x402-verify.ts claimTxHash.
MOLTGUARD_CLAIM = (
    "INSERT INTO x402_receipts (tx_hash, path, amount_usdc) VALUES ($1, $2, $3) "
    "ON CONFLICT (tx_hash) DO NOTHING"
)
_ROOT = Path(__file__).resolve().parents[1]
_INVARIANT = _ROOT / "docs/invariants/b-usdc-transfer-redeemed-once.yaml"


def _tx() -> str:
    return "0x" + uuid.uuid4().hex + uuid.uuid4().hex


def _wallet() -> str:
    return "0x" + uuid.uuid4().hex[:40]


def _fake_transfer(from_address: str, credits: int = 100):
    async def _stub(tx_hash: str):
        return {
            "valid": True, "tx_hash": tx_hash.lower(), "from_address": from_address,
            "usdc_amount": credits / 100, "credits": credits,
            "block_number": 45_000_000, "error": None,
        }
    return _stub


@pytest.fixture(autouse=True)
def _no_rate_limit(monkeypatch):
    import app.main as m
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)


async def _bind_wallet(did: str, wallet: str):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE agents SET wallet_address = $1, wallet_chain = 'base' WHERE did = $2",
            wallet, did)


async def _cleanup(tx_hash: str):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        await conn.execute("DELETE FROM usdc_deposits WHERE tx_hash = $1", tx_hash.lower())
        await conn.execute("DELETE FROM x402_receipts WHERE tx_hash = $1", tx_hash.lower())
        await conn.execute("DELETE FROM payment_events WHERE tx_hash = $1", tx_hash.lower())


# ---------------------------------------------------------------------------
# /credits/deposit
# ---------------------------------------------------------------------------
async def test_deposit_refuses_a_transfer_moltguard_already_redeemed(
        async_client, credit_test_agent, monkeypatch):
    """x402 first, deposit second: the deposit is refused, no credits move."""
    import app.main as m
    did, key = await credit_test_agent(balance=0)
    wallet = _wallet()
    await _bind_wallet(did, wallet)
    monkeypatch.setattr(m, "verify_usdc_transfer", _fake_transfer(wallet))
    tx = _tx()
    try:
        async with m.db_pool.acquire() as conn:
            await conn.execute(MOLTGUARD_CLAIM, tx.lower(), "/api/credential/issue", 0.02)
        # The caller's spelling differs from the stored one; it is one transaction.
        resp = await async_client.post(
            "/credits/deposit", json={"tx_hash": "0x" + tx[2:].upper(), "did": did},
            headers={"X-API-Key": key})
        assert resp.status_code == 409, f"{resp.status_code} {resp.text[:200]}"
        async with m.db_pool.acquire() as conn:
            balance = await conn.fetchval("SELECT balance FROM credit_balances WHERE did = $1", did)
            dep = await conn.fetchval("SELECT 1 FROM usdc_deposits WHERE tx_hash = $1", tx.lower())
        assert balance == 0, f"credits granted for an x402 payment: {balance}"
        assert dep is None
    finally:
        await _cleanup(tx)


async def test_deposit_claims_the_shared_table_so_moltguard_refuses(
        async_client, credit_test_agent, monkeypatch):
    """Deposit first, x402 second: MoltGuard's own claim finds the hash taken."""
    import app.main as m
    did, key = await credit_test_agent(balance=0)
    wallet = _wallet()
    await _bind_wallet(did, wallet)
    monkeypatch.setattr(m, "verify_usdc_transfer", _fake_transfer(wallet))
    tx = _tx()
    try:
        resp = await async_client.post(
            "/credits/deposit", json={"tx_hash": tx, "did": did}, headers={"X-API-Key": key})
        assert resp.status_code == 200, f"{resp.status_code} {resp.text[:200]}"
        async with m.db_pool.acquire() as conn:
            path = await conn.fetchval("SELECT path FROM x402_receipts WHERE tx_hash = $1", tx)
            status = await conn.execute(MOLTGUARD_CLAIM, tx, "/api/credential/issue", 0.02)
        assert path == DEPOSIT_PATH
        assert status == "INSERT 0 0", f"MoltGuard could claim a deposited transfer: {status}"
    finally:
        await _cleanup(tx)


async def test_a_refused_deposit_leaves_no_claim_behind(
        async_client, credit_test_agent, monkeypatch):
    """Silence probe: a deposit refused for another reason does not burn the hash."""
    import app.main as m
    did, key = await credit_test_agent(balance=0)
    monkeypatch.setattr(m, "verify_usdc_transfer", _fake_transfer(_wallet()))  # unbound sender
    tx = _tx()
    try:
        resp = await async_client.post(
            "/credits/deposit", json={"tx_hash": tx, "did": did}, headers={"X-API-Key": key})
        assert resp.status_code == 403, f"{resp.status_code} {resp.text[:200]}"
        async with m.db_pool.acquire() as conn:
            claimed = await conn.fetchval("SELECT 1 FROM x402_receipts WHERE tx_hash = $1", tx)
        assert claimed is None
    finally:
        await _cleanup(tx)


# ---------------------------------------------------------------------------
# the poller
# ---------------------------------------------------------------------------
@pytest.fixture
def poller(monkeypatch, tmp_path):
    pp = importlib.import_module("monitor.poll_payments")
    importlib.reload(pp)
    monkeypatch.setenv("BASE_ADDR", "0x" + "11" * 20)
    monkeypatch.setenv("BASE_RPC", "https://base-rpc.invalid/test")
    monkeypatch.setattr(pp, "STATE_FILE", tmp_path / "poll_state.json")
    return pp


async def _db():
    import asyncpg
    import os
    return await asyncpg.connect(
        host="localhost", database=os.getenv("DB_NAME", "moltstack_sandbox"), user="moltstack")


async def _poll_agent(conn, wallet):
    did = f"did:moltrust:{uuid.uuid4().hex[:16]}"
    await conn.execute(
        "INSERT INTO agents (did, display_name, platform, agent_type, wallet_address) "
        "VALUES ($1, $2, 'test', 'external', $3)", did, f"tc-k604-{did[-6:]}", wallet)
    await conn.execute("INSERT INTO credit_balances (did, balance) VALUES ($1, 0)", did)
    return did


async def _poll_cleanup(conn, did, tx):
    await conn.execute("DELETE FROM graph_edges WHERE from_did = $1", did)
    await conn.execute("DELETE FROM usdc_deposits WHERE tx_hash = $1", tx)
    await conn.execute("DELETE FROM x402_receipts WHERE tx_hash = $1", tx)
    await conn.execute("DELETE FROM payment_events WHERE tx_hash = $1", tx)
    await conn.execute("DELETE FROM credit_balances WHERE did = $1", did)
    await conn.execute("DELETE FROM agents WHERE did = $1", did)


async def test_poller_does_not_credit_an_x402_payment(poller):
    wallet, tx = _wallet(), _tx()
    conn = await _db()
    did = await _poll_agent(conn, wallet)
    try:
        await conn.execute(MOLTGUARD_CLAIM, tx, "/api/credential/issue", 1.0)
        await poller.record_to_db(tx, wallet, 1.0, 45_000_000, 1_756_000_000)
        bal = await conn.fetchval("SELECT balance FROM credit_balances WHERE did = $1", did)
        dep = await conn.fetchval("SELECT 1 FROM usdc_deposits WHERE tx_hash = $1", tx)
        ev = await conn.fetchval("SELECT 1 FROM payment_events WHERE tx_hash = $1", tx)
        assert bal == 0, f"the poller credited an x402 payment: {bal}"
        assert dep is None
        assert ev == 1, "the payment itself is still recorded"
    finally:
        await _poll_cleanup(conn, did, tx)
        await conn.close()


async def test_poller_deposit_claims_the_shared_table(poller):
    wallet, tx = _wallet(), _tx()
    conn = await _db()
    did = await _poll_agent(conn, wallet)
    try:
        assert await poller.record_to_db(tx, wallet, 1.0, 45_000_000, 1_756_000_000) is True
        bal = await conn.fetchval("SELECT balance FROM credit_balances WHERE did = $1", did)
        path = await conn.fetchval("SELECT path FROM x402_receipts WHERE tx_hash = $1", tx)
        assert bal == 100
        assert path == DEPOSIT_PATH
    finally:
        await _poll_cleanup(conn, did, tx)
        await conn.close()


# ---------------------------------------------------------------------------
# the invariant
# ---------------------------------------------------------------------------
class _Rollback(Exception):
    pass


async def test_invariant_counts_unclaimed_and_double_redeemed_deposits(app_with_lifespan):
    import yaml
    import app.main as m
    sql = yaml.safe_load(_INVARIANT.read_text())["abfrage"]["wert"]
    out = {}

    async def dep(conn, tx):
        await conn.execute(
            "INSERT INTO usdc_deposits (tx_hash, from_address, to_did, usdc_amount, credits_granted, block_number)"
            " VALUES ($1, '0x' || repeat('11', 20), 'did:moltrust:invprobe', 1, 100, 1)", tx)

    async with m.db_pool.acquire() as conn:
        try:
            async with conn.transaction():
                await conn.execute("DELETE FROM usdc_deposits")
                out["empty"] = await conn.fetchval(sql)
                a, b, c = _tx(), _tx(), _tx()
                await dep(conn, a)
                await conn.execute(MOLTGUARD_CLAIM, a, DEPOSIT_PATH, 1)
                out["claimed"] = await conn.fetchval(sql)
                await dep(conn, b)
                out["unclaimed"] = await conn.fetchval(sql)
                await dep(conn, c)
                await conn.execute(MOLTGUARD_CLAIM, c, "/api/credential/issue", 1)
                out["double"] = await conn.fetchval(sql)
                raise _Rollback
        except _Rollback:
            pass
    assert out == {"empty": 0, "claimed": 0, "unclaimed": 1, "double": 2}, out
