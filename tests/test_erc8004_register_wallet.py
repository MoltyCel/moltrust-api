"""POST /identity/erc8004/register stores no wallet address (ops AUTHZ-6).

The route has no proof of control over a wallet. A wallet is bound only by
POST /identity/bind, which checks a signature over a nonce and writes
wallet_address together with wallet_bound_at. So: an address sent here
without a signature is not stored, the agent row is inserted without the
column, and the response says the wallet is not bound.

No database: stand-in pool that records every INSERT into agents.
"""
import contextlib
import uuid

import pytest
from fastapi.testclient import TestClient

import app.main as m
from app import erc8004

WALLET = "0x" + "1" * 40


class Conn:
    def __init__(self, db):
        self.db = db

    async def fetchval(self, sql, *args):
        return 0

    async def fetchrow(self, sql, *args):
        return None

    async def execute(self, sql, *args):
        if sql.lstrip().upper().startswith("INSERT INTO AGENTS"):
            self.db.inserts.append((sql, args))
        if "wallet_address" in sql and sql.lstrip().upper().startswith("UPDATE AGENTS"):
            self.db.wallet_updates.append((sql, args))
        return "OK"

    @contextlib.asynccontextmanager
    async def transaction(self):
        yield


class Pool:
    def __init__(self):
        self.inserts, self.wallet_updates = [], []

    @contextlib.asynccontextmanager
    async def acquire(self):
        yield Conn(self)


class Archive:
    async def archive(self, *a, **k):
        return None


@pytest.fixture
def env(monkeypatch, status_position):
    pool = Pool()

    async def none(*a, **k):
        return None

    async def anchor(platform, did, ts):
        return None, "not_anchored"

    monkeypatch.setattr(m, "db_pool", pool)
    # The route runs the per-key backoff since ops DEFEKT-API-1219-2; it is
    # tested in tests/test_erc8004_register_sybil_gate.py, not here.
    monkeypatch.setattr(m, "check_registration_rate", lambda *a, **k: None)
    monkeypatch.setattr(m, "anchor_registration", anchor)
    async def no_erc8004(platform, did):
        return {}

    monkeypatch.setattr(m, "erc8004_register_for_platform", no_erc8004)
    monkeypatch.setattr(m, "issue_credential",
                        lambda did, typ, claims, **kw: {"issuer": "did:web:api.moltrust.ch"})
    monkeypatch.setattr(m, "_vc_archive", Archive())
    monkeypatch.setattr(m, "link_api_key_to_did", none)
    monkeypatch.setattr(m, "ensure_balance_row", none)
    monkeypatch.setattr(m, "grant_credits", none)
    monkeypatch.setattr(m.limiter, "enabled", False)
    m.app.dependency_overrides[m.verify_api_key] = lambda: "mt_test_key"
    try:
        yield pool, TestClient(m.app)
    finally:
        m.app.dependency_overrides.pop(m.verify_api_key, None)


def _register(client, **extra):
    return client.post("/identity/erc8004/register", json={
        "name": f"ta-{uuid.uuid4().hex[:6]}", "platform": "base", **extra})


def _stored_wallets(pool):
    """Every value written into a wallet_address column by an INSERT."""
    found = []
    for sql, args in pool.inserts:
        cols = sql.split("(", 1)[1].split(")", 1)[0]
        names = [c.strip() for c in cols.split(",")]
        if "wallet_address" in names:
            found.append(args[names.index("wallet_address")])
    return found


def test_address_without_signature_is_not_stored(env):
    pool, client = env
    r = _register(client, wallet_address=WALLET)
    assert r.status_code == 200, r.text
    assert len(pool.inserts) == 1
    assert _stored_wallets(pool) == []
    assert WALLET not in pool.inserts[0][1]
    assert pool.wallet_updates == []
    assert r.json()["wallet"]["bound"] is False


def test_register_without_address_still_works(env):
    pool, client = env
    r = _register(client)
    assert r.status_code == 200, r.text
    assert len(pool.inserts) == 1
    assert _stored_wallets(pool) == []
    assert r.json()["moltrust_did"].startswith("did:moltrust:")


def test_malformed_address_is_still_rejected(env):
    pool, client = env
    r = _register(client, wallet_address="0x123")
    assert r.status_code == 422, r.text
    assert pool.inserts == []


def test_stored_wallets_helper_finds_a_wallet_column():
    """Negative case for the helper: an INSERT that does write the column."""
    pool = Pool()
    pool.inserts.append((
        "INSERT INTO agents (did, display_name, wallet_address) VALUES ($1, $2, $3)",
        ("did:moltrust:0000000000000000", "x", WALLET)))
    assert _stored_wallets(pool) == [WALLET]
