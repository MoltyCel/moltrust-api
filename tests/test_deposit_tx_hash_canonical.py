"""/credits/deposit counts one transaction once, however its hash is spelled.

A Base node resolves a transaction hash as 32 bytes: 0xabc.., 0xABC.., abc.. and
ABC.. name the same transaction. The deposit row is the only thing that stops a
second claim (UNIQUE on usdc_deposits.tx_hash), so the hash has to reach that
row in one form. The canonical form is the poller's (monitor/hexutil.hex0x):
0x followed by 64 lower-case hex digits.

The chain is stubbed below app.usdc.w3_client, so verify_usdc_transfer runs for
real; the stub resolves a receipt by the 32 bytes of the hash, as a node does.
Everything after that runs against the CI database.
"""
import uuid

import pytest
from hexbytes import HexBytes

DEPOSIT_ADDR = "0x" + "5a" * 20


def _hash_with_letters() -> str:
    while True:
        h = "0x" + uuid.uuid4().hex + uuid.uuid4().hex
        if any(c in "abcdef" for c in h[2:]):
            return h


def _bytes32(h: str):
    h = h[2:] if h[:2] in ("0x", "0X") else h
    try:
        return bytes.fromhex(h) if len(h) == 64 else None
    except ValueError:
        return None


class _Eth:
    def __init__(self):
        self.receipts = {}
        self.block_number = 45_000_100
        self.calls = []

    def get_transaction_receipt(self, tx_hash):
        self.calls.append(tx_hash)
        return self.receipts.get(_bytes32(tx_hash))


class _W3:
    def __init__(self):
        self.eth = _Eth()


def _receipt(sender: str, usdc: int):
    from app.usdc import TRANSFER_TOPIC, USDC_CONTRACT

    def topic(addr):
        return HexBytes("0x" + "00" * 12 + addr.lower().removeprefix("0x"))
    return {
        "status": 1,
        "blockNumber": 45_000_000,
        "logs": [{
            "address": USDC_CONTRACT,
            "topics": [HexBytes(TRANSFER_TOPIC), topic(sender), topic(DEPOSIT_ADDR)],
            "data": HexBytes((usdc * 10 ** 6).to_bytes(32, "big")),
        }],
    }


@pytest.fixture
def chain(monkeypatch):
    import app.main as m
    import app.usdc as usdc
    w3 = _W3()
    monkeypatch.setenv("BASE_ADDR", DEPOSIT_ADDR)
    monkeypatch.setattr(usdc, "w3_client", lambda: w3)
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)
    return w3


async def _agent_with_wallet(credit_test_agent):
    import app.main as m
    did, key = await credit_test_agent(balance=0)
    wallet = "0x" + (uuid.uuid4().hex + uuid.uuid4().hex)[:40]
    async with m.db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE agents SET wallet_address = $1, wallet_chain = 'base' WHERE did = $2", wallet, did)
    return did, key, wallet


async def _rows(did):
    import app.main as m
    async with m.db_pool.acquire() as conn:
        return [r["tx_hash"] for r in await conn.fetch(
            "SELECT tx_hash FROM usdc_deposits WHERE to_did = $1 ORDER BY id", did)]


async def _balance(did):
    import app.main as m
    async with m.db_pool.acquire() as conn:
        return await conn.fetchval("SELECT balance FROM credit_balances WHERE did = $1", did)


async def _cleanup(did):
    import app.main as m
    async with m.db_pool.acquire() as conn:
        await conn.execute("DELETE FROM usdc_deposits WHERE to_did = $1", did)


async def _claim(client, key, did, tx_hash):
    return await client.post("/credits/deposit", json={"tx_hash": tx_hash, "did": did},
                             headers={"X-API-Key": key})


async def test_four_spellings_of_one_transaction_credit_once(async_client, credit_test_agent, chain):
    did, key, wallet = await _agent_with_wallet(credit_test_agent)
    h = _hash_with_letters()
    chain.eth.receipts[_bytes32(h)] = _receipt(wallet, 1)
    body = h[2:]
    try:
        codes = [(await _claim(async_client, key, did, s)).status_code
                 for s in (h, "0x" + body.upper(), body, body.upper())]
        assert codes == [200, 409, 409, 409], codes
        assert await _rows(did) == [h]
        assert await _balance(did) == 100
    finally:
        await _cleanup(did)


async def test_non_canonical_first_claim_is_stored_canonical(async_client, credit_test_agent, chain):
    did, key, wallet = await _agent_with_wallet(credit_test_agent)
    h = _hash_with_letters()
    chain.eth.receipts[_bytes32(h)] = _receipt(wallet, 2)
    try:
        r = await _claim(async_client, key, did, h[2:].upper())
        assert r.status_code == 200, r.text
        assert await _rows(did) == [h]
        # The poller's dedupe (monitor/poll_payments.py record_to_db) compares
        # its canonical hash with "=", so it has to find this row.
        import app.main as m
        async with m.db_pool.acquire() as conn:
            assert await conn.fetchval("SELECT 1 FROM usdc_deposits WHERE tx_hash = $1", h) == 1
        assert (await _claim(async_client, key, did, h)).status_code == 409
        assert await _balance(did) == 200
    finally:
        await _cleanup(did)


@pytest.mark.parametrize("bad", ["0x" + "zz" * 32, "0X" + "ab" * 32, " " + "ab" * 32, "0x" + "ab" * 33])
async def test_malformed_hash_is_refused_before_the_chain(async_client, credit_test_agent, chain, bad):
    did, key, _wallet = await _agent_with_wallet(credit_test_agent)
    r = await _claim(async_client, key, did, bad)
    assert r.status_code in (400, 422), (r.status_code, r.text)
    assert chain.eth.calls == []
    assert await _rows(did) == []


def test_canonical_tx_hash():
    from app.usdc import canonical_tx_hash
    h = "0x" + "ab" * 32
    for s in (h, h.upper().replace("0X", "0x"), h[2:], h[2:].upper()):
        assert canonical_tx_hash(s) == h
    for bad in ("", "0x", "0X" + "ab" * 32, "ab" * 31, "0x" + "ab" * 33, "0x" + "g" * 64, None, 5):
        with pytest.raises(ValueError):
            canonical_tx_hash(bad)


async def test_record_deposit_does_not_report_other_errors_as_claimed():
    import asyncpg
    from app.usdc import record_deposit

    class _Broken:
        async def execute(self, *a, **kw):
            raise asyncpg.exceptions.ConnectionDoesNotExistError("connection lost")

    with pytest.raises(asyncpg.exceptions.ConnectionDoesNotExistError):
        await record_deposit(_Broken(), "0x" + "ab" * 32, "0x" + "11" * 20, "did:moltrust:x", 1.0, 100, 1)


_ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]
_INVARIANT = _ROOT / "docs/invariants/b-usdc-deposit-tx-hash-canonical.yaml"
_MIGRATION = _ROOT / "migrations/2026-12-19_usdc_deposits_tx_hash_canonical.sql"


class _Rollback(Exception):
    pass


async def _in_rollback(fn):
    """Run fn(conn) in a transaction that is always rolled back."""
    import app.main as m
    async with m.db_pool.acquire() as conn:
        try:
            async with conn.transaction():
                await fn(conn)
                raise _Rollback
        except _Rollback:
            pass


async def _insert(conn, tx_hash):
    await conn.execute(
        "INSERT INTO usdc_deposits (tx_hash, from_address, to_did, usdc_amount, credits_granted, block_number)"
        " VALUES ($1, '0x' || repeat('11', 20), 'did:moltrust:invprobe', 1, 100, 1)", tx_hash)


async def test_invariant_counts_spellings_and_stays_silent_on_canonical(app_with_lifespan):
    import yaml
    sql = yaml.safe_load(_INVARIANT.read_text())["abfrage"]["wert"]
    h = _hash_with_letters()
    out = {}

    async def probe(conn):
        await conn.execute("DELETE FROM usdc_deposits")
        out["empty"] = await conn.fetchval(sql)
        await _insert(conn, h)
        out["canonical"] = await conn.fetchval(sql)
        await _insert(conn, h[2:].upper())
        out["replayed"] = await conn.fetchval(sql)
    await _in_rollback(probe)
    assert out == {"empty": 0, "canonical": 0, "replayed": 2}, out


async def test_migration_refuses_non_canonical_rows_and_then_any_new_one(app_with_lifespan):
    import asyncpg
    sql = _MIGRATION.read_text()
    h = _hash_with_letters()

    async def dirty(conn):
        await _insert(conn, h.upper().replace("0X", "0x"))
        with pytest.raises(asyncpg.exceptions.RaiseError):
            async with conn.transaction():
                await conn.execute(sql)
    await _in_rollback(dirty)

    async def clean(conn):
        await conn.execute("DELETE FROM usdc_deposits WHERE tx_hash !~ '^0x[0-9a-f]{64}$'")
        await conn.execute(sql)
        await conn.execute(sql)  # idempotent
        await _insert(conn, h)
        with pytest.raises(asyncpg.exceptions.CheckViolationError):
            async with conn.transaction():
                await _insert(conn, h[2:])
    await _in_rollback(clean)


async def test_record_deposit_stores_the_canonical_form():
    from app.usdc import record_deposit
    seen = []

    class _Conn:
        async def execute(self, sql, *a):
            seen.append(a[0])

        async def fetchval(self, sql, *a):  # claim_transfer (K6-04)
            seen.append(a[0])
            return 1

    assert await record_deposit(_Conn(), "AB" * 32, "0x" + "11" * 20, "did:moltrust:x", 1.0, 100, 1)
    assert seen == ["0x" + "ab" * 32, "0x" + "ab" * 32]
