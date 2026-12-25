"""The ERC-8004 identity register counts against ANCHOR_DAILY_BUDGET.

Class K1 (signing with a server key), ops KLASSEN-SWEEP-1219, 19.12.2026.
POST /identity/erc8004/register and POST /identity/register with
`erc8004: true` go through erc8004_register_for_platform ->
erc8004.register_onchain_agent, which mints with the registry signer (KMS
owner of the ERC-8004 IDs) and pays gas. The only check on that road was the
platform=test door; the IPR anchor next to it took a slot, the mint did not.

The registry signer is replaced by a recorder: nothing in this file reaches
KMS or a node. The budget counter runs for real through _claim_anchor_slot
against a stand-in pool whose counter the test sets. anchor_to_base is a
recorder too, so every claim counted here is the mint's.
"""
import contextlib
import logging
import uuid

import asyncpg
import pytest
from fastapi.testclient import TestClient

import app.main as m
from app import accounts, agent_profile, erc8004, referral

FAKE_TX = "0x" + "ab" * 32
AGENT_ID = 4242


class Budget:
    def __init__(self, count=0, fail=None):
        self.count = count
        self.fail = fail
        self.claims = 0


class Conn:
    def __init__(self, db):
        self.db = db

    async def fetchval(self, sql, *args):
        if "INSERT INTO anchor_budget" in sql:
            b = self.db.budget
            if b.fail is not None:
                raise b.fail
            b.claims += 1
            b.count += 1
            return b.count
        return None if "FROM api_keys" in sql else 0

    async def fetchrow(self, sql, *args):
        return None

    async def fetch(self, sql, *args):
        return []

    async def execute(self, sql, *args):
        if sql.startswith("UPDATE agents SET erc8004_agent_id"):
            self.db.erc8004_id[args[1]] = args[0]
        if sql.startswith("INSERT INTO agents"):
            self.db.agents.add(args[0])
        return "OK"

    @contextlib.asynccontextmanager
    async def transaction(self):
        yield


class Pool:
    def __init__(self, budget):
        self.budget = budget
        self.erc8004_id = {}
        self.agents = set()

    @contextlib.asynccontextmanager
    async def acquire(self):
        yield Conn(self)


class Archive:
    async def archive(self, *a, **k):
        return None


@pytest.fixture
def env(monkeypatch, status_position):
    minted = []

    async def none(*a, **k):
        return None

    async def anchor(payload, ts):
        return FAKE_TX

    def onchain(did):
        minted.append(did)
        return {"agent_id": AGENT_ID, "tx_hash": FAKE_TX, "chain": "base"}

    monkeypatch.setattr(m, "anchor_to_base", anchor)
    monkeypatch.setattr(erc8004, "register_onchain_agent", onchain)
    monkeypatch.setattr(m, "check_registration_rate", lambda *a, **k: None)
    monkeypatch.setattr(m, "issue_credential",
                        lambda did, typ, claims, **kw: {"issuer": "did:web:api.moltrust.ch"})
    monkeypatch.setattr(m, "vc_valid_from", lambda vc: "2026-12-19T00:00:00Z")
    monkeypatch.setattr(m, "vc_valid_until", lambda vc: "2027-12-19T00:00:00Z")
    monkeypatch.setattr(m, "get_primary_proof_value", lambda vc: "z")
    monkeypatch.setattr(m, "_vc_archive", Archive())
    monkeypatch.setattr(m, "link_api_key_to_did", none)
    monkeypatch.setattr(m, "ensure_balance_row", none)
    monkeypatch.setattr(m, "grant_credits", none)
    monkeypatch.setattr(accounts, "payer_ref_for_key", none)
    monkeypatch.setattr(agent_profile, "store_declared", none)
    monkeypatch.setattr(agent_profile, "enrich_in_background", none)
    monkeypatch.setattr(referral, "refresh_quietly", none)
    monkeypatch.setattr(m.limiter, "enabled", False)
    monkeypatch.setattr(m, "ANCHOR_DAILY_BUDGET", 3)
    m.app.dependency_overrides[m.verify_api_key] = lambda: "mt_test_key"
    try:
        yield minted, TestClient(m.app)
    finally:
        m.app.dependency_overrides.pop(m.verify_api_key, None)


def _use(monkeypatch, budget):
    pool = Pool(budget)
    monkeypatch.setattr(m, "db_pool", pool)
    return pool


def _dual_register(client, platform="base"):
    return client.post("/identity/erc8004/register", json={
        "name": f"k1-{uuid.uuid4().hex[:6]}", "platform": platform})


def _register(client, platform="a2a"):
    return client.post("/identity/register", json={
        "display_name": f"k1-{uuid.uuid4().hex[:6]}", "platform": platform, "erc8004": True})


# --- budget used up: the DID is registered, the mint is not signed ----------------

def test_dual_register_with_the_budget_used_up_does_not_mint(monkeypatch, env):
    minted, client = env
    pool = _use(monkeypatch, Budget(count=3))
    r = _dual_register(client)
    assert r.status_code == 200, r.text
    assert minted == [], "the registry signer was reached with the budget used up"
    body = r.json()
    assert body["moltrust_did"] in pool.agents, "the DID itself is still registered"
    assert body["erc8004_agent_id"] is None
    assert body["erc8004"]["status"] == "daily_anchor_budget"
    assert pool.erc8004_id == {}
    assert pool.budget.count == 4, "the refused claim still shows on the counter"


def test_register_with_erc8004_and_the_budget_used_up_does_not_mint(monkeypatch, env):
    minted, client = env
    pool = _use(monkeypatch, Budget(count=3))
    r = _register(client)
    assert r.status_code == 200, r.text
    assert minted == [], "the registry signer was reached with the budget used up"
    body = r.json()
    assert body["status"] == "registered"
    assert body["erc8004"]["status"] == "daily_anchor_budget"
    assert body["erc8004"]["agent_id"] is None
    assert pool.erc8004_id == {}


@pytest.mark.parametrize("error", [
    asyncpg.exceptions.ConnectionDoesNotExistError("gone"),
    asyncpg.exceptions.UndefinedTableError("anchor_budget"),
    OSError("connection refused"),
])
def test_dual_register_with_the_counter_down_does_not_mint(monkeypatch, env, error):
    minted, client = env
    _use(monkeypatch, Budget(fail=error))
    r = _dual_register(client)
    assert r.status_code == 200, r.text
    assert minted == [], "the registry signer was reached while the counter was unreadable"
    assert r.json()["erc8004"]["status"] == "anchor_budget_unavailable"


# --- budget left: one claim, one mint -----------------------------------------------

def test_dual_register_with_budget_left_mints_once_and_counts(monkeypatch, env, caplog):
    minted, client = env
    pool = _use(monkeypatch, Budget(count=0))
    with caplog.at_level(logging.WARNING):
        r = _dual_register(client)
    assert r.status_code == 200, r.text
    did = r.json()["moltrust_did"]
    assert minted == [did]
    assert r.json()["erc8004_agent_id"] == AGENT_ID
    assert pool.erc8004_id == {did: AGENT_ID}
    assert pool.budget.claims == 1
    # Schweigeprobe: normal operation logs no refusal.
    assert "refusing anchor" not in caplog.text
    assert "without on-chain anchor" not in caplog.text


def test_a_test_platform_takes_no_slot_and_mints_nothing(monkeypatch, env):
    minted, client = env
    pool = _use(monkeypatch, Budget(count=0))
    r = _dual_register(client, platform="test")
    assert r.status_code == 200, r.text
    assert minted == [] and pool.budget.claims == 0


# --- the door itself ----------------------------------------------------------------

async def test_the_door_refuses_before_the_signer_is_reached(monkeypatch):
    _use(monkeypatch, Budget(count=3))
    monkeypatch.setattr(m, "ANCHOR_DAILY_BUDGET", 3)

    def signer(*a, **k):
        raise AssertionError("register_onchain_agent was reached with the budget used up")

    monkeypatch.setattr(erc8004, "register_onchain_agent", signer)
    result = await m.erc8004_register_for_platform("a2a", "did:moltrust:" + "0123" * 4)
    assert result == {"agent_id": None, "tx_hash": None, "status": "daily_anchor_budget"}
