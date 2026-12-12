"""POST /anchors/batch and the admin IPR batch count against ANCHOR_DAILY_BUDGET.

Reported by kta1kri, 01.12.2026: anchors_batch -> anchor_calldata_for_agents
-> anchor_single_calldata signed with ipr_anchor_signer (BASE_WRITE_KEY,
0xD63f) without _claim_anchor_slot, so the daily budget held for
anchor_to_base and not for this path. And _claim_anchor_slot answered
(True, 0) with no pool and on any exception.

Web3 is a stand-in and the key is a throwaway account created here: nothing in
this file signs with 0xD63f or reaches a node. The budget counter runs for
real through _claim_anchor_slot against a stand-in pool whose counter the test
sets, so what is under test is the code between the route and the signature.
"""
import contextlib
import logging

import asyncpg
import pytest
import web3 as web3_module
from eth_account import Account
from fastapi.testclient import TestClient

import app.main as m
from app import anchor_guard, chain_keys
from app.provenance import anchor as prov_anchor

CALLER = "did:moltrust:" + "a2a0" * 4
KEY = "mt_test_key"
# Filled per test by the `signed` fixture: a module body defines, it does not act.
THROWAWAY = {}
FAKE_TX = b"\xab" * 32


# --- stand-ins -----------------------------------------------------------------

class Budget:
    """The anchor_budget row for today, as the stand-in database holds it."""

    def __init__(self, count=0, fail=None):
        self.count = count
        self.fail = fail
        self.claims = 0


class Conn:
    def __init__(self, budget):
        self.budget = budget

    async def fetchval(self, sql, *args):
        if "INSERT INTO anchor_budget" in sql:
            if self.budget.fail is not None:
                raise self.budget.fail
            self.budget.claims += 1
            self.budget.count += 1
            return self.budget.count
        if sql.startswith("SELECT platform FROM agents WHERE did"):
            return "a2a"
        if "FROM api_keys" in sql:
            return CALLER
        return None

    async def execute(self, sql, *args):
        return "OK"

    async def fetchrow(self, sql, *args):
        return None

    async def fetch(self, sql, *args):
        return []

    @contextlib.asynccontextmanager
    async def transaction(self):
        yield


class Pool:
    def __init__(self, budget):
        self.budget = budget

    @contextlib.asynccontextmanager
    async def acquire(self):
        yield Conn(self.budget)


class FakeEth:
    def __init__(self, signed):
        self.signed = signed
        self.gas_price = 1
        self.account = self

    def get_transaction_count(self, addr, block):
        return 7

    def sign_transaction(self, tx, key):
        assert key == THROWAWAY["key"], "only the throwaway key signs here"
        self.signed.append(tx)

        class Signed:
            raw_transaction = b"\x01"
        return Signed()

    def send_raw_transaction(self, raw):
        return FAKE_TX


class FakeWeb3:
    signed: list = []

    class HTTPProvider:
        def __init__(self, url):
            self.url = url

    def __init__(self, provider):
        self.eth = FakeEth(FakeWeb3.signed)

    def is_connected(self):
        return True

    def to_bytes(self, text=None, hexstr=None):
        return text.encode() if text is not None else bytes.fromhex(hexstr[2:])

    def to_wei(self, value, unit):
        return 1

    def to_hex(self, value):
        return "0x" + value.hex()


@pytest.fixture
def signed(monkeypatch):
    FakeWeb3.signed = []
    acct = Account.create()
    THROWAWAY["key"], THROWAWAY["address"] = acct.key.hex(), acct.address
    monkeypatch.setattr(web3_module, "Web3", FakeWeb3)
    monkeypatch.setattr(chain_keys, "ipr_anchor_signer",
                        lambda: (THROWAWAY["key"], THROWAWAY["address"]))
    monkeypatch.setattr(m.limiter, "enabled", False)
    return FakeWeb3.signed


@pytest.fixture
def client():
    m.app.dependency_overrides[m.verify_api_key] = lambda: KEY
    try:
        yield TestClient(m.app)
    finally:
        m.app.dependency_overrides.pop(m.verify_api_key, None)


def _use(monkeypatch, budget):
    monkeypatch.setattr(m, "db_pool", Pool(budget))
    monkeypatch.setattr(m, "ANCHOR_DAILY_BUDGET", 3)


def _batch(client):
    return client.post("/anchors/batch", json={
        "hashes": ["ab" * 32, "cd" * 32], "submit_onchain": True})


# --- /anchors/batch --------------------------------------------------------------

def test_batch_with_the_budget_used_up_does_not_sign(monkeypatch, signed, client):
    budget = Budget(count=3)
    _use(monkeypatch, budget)
    r = _batch(client)
    assert r.status_code == 200, r.text
    body = r.json()
    assert signed == [], "a batch over the daily budget signed a transaction"
    assert body["tx_hash"] is None
    assert body["anchor_status"] == "submit_unavailable"
    assert body["anchor_reason"] == "daily_anchor_budget"
    assert body["merkle_root"] and len(body["proofs"]) == 2
    assert budget.count == 4, "the refused claim still shows on the counter"


def test_batch_with_budget_left_signs_once_and_counts(monkeypatch, signed, client, caplog):
    budget = Budget(count=2)
    _use(monkeypatch, budget)
    with caplog.at_level(logging.WARNING):
        r = _batch(client)
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(signed) == 1
    assert signed[0]["data"] == f"MolTrust/anchors/v1/{body['merkle_root']}".encode()
    assert body["tx_hash"] == "0x" + FAKE_TX.hex()
    assert body["anchor_status"] == "anchored"
    assert body["anchor_reason"] is None
    assert budget.claims == 1 and budget.count == 3
    # Schweigeprobe: normal operation logs no refusal.
    assert "refusing anchor" not in caplog.text
    assert "without on-chain anchor" not in caplog.text


@pytest.mark.parametrize("error", [
    asyncpg.exceptions.ConnectionDoesNotExistError("gone"),
    asyncpg.exceptions.UndefinedTableError("anchor_budget"),
    OSError("connection refused"),
])
def test_batch_with_the_counter_down_does_not_sign(monkeypatch, signed, client, caplog, error):
    _use(monkeypatch, Budget(fail=error))
    with caplog.at_level(logging.WARNING):
        r = _batch(client)
    assert r.status_code == 200, r.text
    assert signed == [], "a batch signed while the budget counter was unreadable"
    assert r.json()["tx_hash"] is None
    assert r.json()["anchor_status"] == "submit_unavailable"
    assert r.json()["anchor_reason"] == "anchor_budget_unavailable"
    assert "anchor budget check failed, refusing anchor: " + type(error).__name__ in caplog.text


def test_batch_with_an_unexpected_counter_error_fails_and_does_not_sign(monkeypatch, signed):
    _use(monkeypatch, Budget(fail=RuntimeError("not a database error")))
    m.app.dependency_overrides[m.verify_api_key] = lambda: KEY
    try:
        r = TestClient(m.app, raise_server_exceptions=False).post(
            "/anchors/batch", json={"hashes": ["ab" * 32], "submit_onchain": True})
    finally:
        m.app.dependency_overrides.pop(m.verify_api_key, None)
    assert r.status_code == 500
    assert signed == []


def test_batch_without_submit_takes_no_slot(monkeypatch, signed, client):
    budget = Budget(count=0)
    _use(monkeypatch, budget)
    r = client.post("/anchors/batch", json={"hashes": ["ab" * 32]})
    assert r.status_code == 200, r.text
    assert r.json()["anchor_status"] == "computed"
    assert budget.claims == 0 and signed == []


# --- _claim_anchor_slot ------------------------------------------------------------

async def test_slot_is_refused_without_a_pool(monkeypatch, caplog):
    monkeypatch.setattr(m, "db_pool", None)
    with caplog.at_level(logging.WARNING):
        assert await m._claim_anchor_slot() == (False, None)
    assert "no database pool, refusing anchor" in caplog.text


async def test_slot_is_granted_with_a_working_counter(monkeypatch, caplog):
    _use(monkeypatch, Budget(count=0))
    with caplog.at_level(logging.WARNING):
        assert await m._claim_anchor_slot() == (True, 1)
    assert "refusing anchor" not in caplog.text


# --- anchor_single_calldata, both callers -------------------------------------------

async def test_single_calldata_raises_before_reading_the_key(monkeypatch):
    _use(monkeypatch, Budget(count=3))

    def key():
        raise AssertionError("the key was read with the budget used up")

    monkeypatch.setattr(chain_keys, "ipr_anchor_signer", key)
    with pytest.raises(anchor_guard.AnchorSlotRefused) as exc:
        await prov_anchor.anchor_single_calldata("MolTrust/IPR/v1/" + "00" * 32)
    assert exc.value.reason == "daily_anchor_budget"


class BatchConn:
    """anchor_batch's view of interaction_proof_records."""

    def __init__(self):
        self.executed = []

    async def fetch(self, sql, *args):
        return [{"id": i, "agent_did": CALLER, "output_hash": "%064x" % i,
                 "produced_at": "2026-12-12T00:00:00Z", "confidence": 0.9}
                for i in (1, 2)]

    async def execute(self, sql, *args):
        self.executed.append(sql)
        return "OK"

    async def fetchrow(self, sql, *args):
        return None


async def test_admin_ipr_batch_with_the_budget_used_up_does_not_sign(monkeypatch, signed):
    _use(monkeypatch, Budget(count=3))
    conn = BatchConn()
    result = await prov_anchor.anchor_batch(conn, prov_anchor.anchor_single_calldata)
    assert signed == []
    assert result == {"batched": 0, "status": "daily_anchor_budget", "pending": 2}
    assert conn.executed == [], "a full budget must not count as a failed anchor"


async def test_admin_ipr_batch_with_budget_left_signs_and_counts(monkeypatch, signed):
    budget = Budget(count=0)
    _use(monkeypatch, budget)
    conn = BatchConn()
    result = await prov_anchor.anchor_batch(conn, prov_anchor.anchor_single_calldata)
    assert len(signed) == 1
    assert signed[0]["data"].startswith(b"MolTrust/IPR/v1/")
    assert result["tx_hash"] == "0x" + FAKE_TX.hex() and result["batched"] == 2
    assert budget.claims == 1


async def test_music_anchor_with_the_budget_used_up_does_not_sign(monkeypatch):
    _use(monkeypatch, Budget(count=3))

    def key():
        raise AssertionError("the music anchor read the key with the budget used up")

    monkeypatch.setattr(m, "ipr_anchor_signer", key)
    await m._anchor_music_vc("ab" * 32, "cred-1")
