"""POST /reputation/rate counts its ERC-8004 giveFeedback against ANCHOR_DAILY_BUDGET.

Reported by kta1kri, 19.12.2026, against 774c6a9: a rating of an agent with an
erc8004_agent_id goes rate_agent -> reputation_feedback_for_agents ->
erc8004.post_reputation_feedback, which signs giveFeedback with BASE_WRITE_KEY
(0xD63f, the wallet that also pays the IPR, DID-key and music anchors). The only
check on that road was the platform=test door. No slot from the daily anchor
budget, and scripts/check_anchor_slot_before_signer.py did not see it, because
it only knew the names ipr_anchor_signer / anchor_signer.

Web3 is a stand-in and the key is a throwaway account created here: nothing in
this file signs with 0xD63f or reaches a node. The budget counter runs for real
through _claim_anchor_slot against a stand-in pool whose counter the test sets.
The stand-in database keeps (from_did, to_did) unique, as production does, so
every rating here comes from a different rater.
"""
import contextlib
import logging

import asyncpg
import pytest
from eth_account import Account
from fastapi.testclient import TestClient

import app.erc8004 as erc
import app.main as m

TARGET = "did:moltrust:" + "7a7e" * 4
RATERS = ["did:moltrust:" + f"{i:04x}" * 4 for i in range(1, 6)]
TEST_RATER = "did:moltrust:" + "7e57" * 4
AGENT_ID = 424242
FAKE_TX = b"\xcd" * 32
STATE = {}


# --- stand-ins -----------------------------------------------------------------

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
            b = self.db["budget"]
            if b.fail is not None:
                raise b.fail
            b.claims += 1
            b.count += 1
            return b.count
        if sql.startswith("SELECT platform FROM agents WHERE did"):
            return "test" if args[0] == TEST_RATER else "a2a"
        if "FROM api_keys" in sql:
            return STATE["caller"]
        return None

    async def fetchrow(self, sql, *args):
        if sql.startswith("SELECT erc8004_agent_id FROM agents WHERE did"):
            return {"erc8004_agent_id": AGENT_ID} if args[0] == TARGET else None
        return None

    async def fetch(self, sql, *args):
        return []

    async def execute(self, sql, *args):
        if sql.startswith("INSERT INTO ratings"):
            pair = (args[0], args[1])
            if pair in self.db["ratings"]:
                raise asyncpg.exceptions.UniqueViolationError("ratings_from_did_to_did_key")
            self.db["ratings"].add(pair)
        return "OK"

    @contextlib.asynccontextmanager
    async def transaction(self):
        yield


class Pool:
    def __init__(self, db):
        self.db = db

    @contextlib.asynccontextmanager
    async def acquire(self):
        yield Conn(self.db)


class FakeEth:
    gas_price = 1

    def __init__(self, signed):
        self.signed = signed
        self.account = self

    def get_transaction_count(self, addr, block):
        return 9

    def sign_transaction(self, tx, key):
        assert key == STATE["key"], "only the throwaway key signs here"
        self.signed.append(tx)

        class Signed:
            raw_transaction = b"\x01"
        return Signed()

    def send_raw_transaction(self, raw):
        return FAKE_TX


class FakeW3:
    def __init__(self, signed):
        self.eth = FakeEth(signed)

    def to_wei(self, value, unit):
        return 1

    def to_hex(self, value):
        return "0x" + value.hex()


class FakeCall:
    def __init__(self, args):
        self.args = args

    def build_transaction(self, params):
        return {"fn": "giveFeedback", "args": self.args, **params}


class FakeContract:
    class functions:  # noqa: N801 - mirrors web3's attribute name
        @staticmethod
        def giveFeedback(*args):  # noqa: N802
            return FakeCall(args)


@pytest.fixture
def signed(monkeypatch):
    out = []
    acct = Account.create()
    STATE["key"] = acct.key.hex()
    monkeypatch.setattr(erc, "_WRITE_KEY", STATE["key"])
    monkeypatch.setattr(erc, "_WRITE_ADDR", acct.address)
    monkeypatch.setattr(erc, "_get_w3", lambda: FakeW3(out))
    monkeypatch.setattr(erc, "_get_reputation_write_contract", lambda: FakeContract())
    monkeypatch.setattr(m.limiter, "enabled", False)

    async def no_refusal(conn, actor, parties=None):
        return None

    monkeypatch.setattr(m._revocation_guard, "refusal", no_refusal)
    return out


@pytest.fixture
def client():
    m.app.dependency_overrides[m.verify_api_key] = lambda: "mt_test_key"
    try:
        yield TestClient(m.app)
    finally:
        m.app.dependency_overrides.pop(m.verify_api_key, None)


def _use(monkeypatch, budget, cap=3):
    db = {"budget": budget, "ratings": set()}
    monkeypatch.setattr(m, "db_pool", Pool(db))
    monkeypatch.setattr(m, "ANCHOR_DAILY_BUDGET", cap)
    return db


def _rate(client, rater, to=TARGET, score=5):
    STATE["caller"] = rater
    return client.post("/reputation/rate", json={"from_did": rater, "to_did": to, "score": score})


# --- the reported road -----------------------------------------------------------

def test_ratings_sign_no_more_than_the_budget_allows(monkeypatch, signed, client):
    """Five raters, one dual-registered target, budget 3 with 1 used: two sign."""
    budget = Budget(count=1)
    _use(monkeypatch, budget)
    statuses = []
    for rater in RATERS:
        r = _rate(client, rater)
        assert r.status_code == 200, r.text
        statuses.append(r.json().get("erc8004_status"))
    assert len(signed) == 2, f"{len(signed)} giveFeedback signed with 2 slots left"
    assert budget.claims == 5, "every rating that would sign asks for a slot"
    assert statuses == [None, None, "daily_anchor_budget", "daily_anchor_budget",
                        "daily_anchor_budget"], statuses


def test_a_rating_with_the_budget_used_up_does_not_sign(monkeypatch, signed, client):
    budget = Budget(count=3)
    _use(monkeypatch, budget)
    r = _rate(client, RATERS[0])
    assert r.status_code == 200, r.text
    assert signed == [], "a rating over the daily budget signed giveFeedback"
    body = r.json()
    assert body["status"] == "rated", "the rating itself is still stored"
    assert body["erc8004_tx"] is None
    assert body["erc8004_status"] == "daily_anchor_budget"
    assert budget.count == 4, "the refused claim still shows on the counter"


def test_a_rating_with_budget_left_signs_once_and_counts(monkeypatch, signed, client, caplog):
    budget = Budget(count=0)
    _use(monkeypatch, budget)
    with caplog.at_level(logging.WARNING):
        r = _rate(client, RATERS[0])
    assert r.status_code == 200, r.text
    assert len(signed) == 1
    assert signed[0]["args"][0] == AGENT_ID and signed[0]["args"][1] == 100
    assert r.json()["erc8004_tx"] == "0x" + FAKE_TX.hex()
    assert budget.claims == 1 and budget.count == 1
    # Schweigeprobe: normal operation logs no refusal.
    assert "refusing anchor" not in caplog.text
    assert "without on-chain anchor" not in caplog.text


@pytest.mark.parametrize("error", [
    asyncpg.exceptions.ConnectionDoesNotExistError("gone"),
    asyncpg.exceptions.UndefinedTableError("anchor_budget"),
    OSError("connection refused"),
])
def test_a_rating_with_the_counter_down_does_not_sign(monkeypatch, signed, client, error):
    _use(monkeypatch, Budget(fail=error))
    r = _rate(client, RATERS[0])
    assert r.status_code == 200, r.text
    assert signed == [], "a rating signed while the budget counter was unreadable"
    assert r.json()["erc8004_status"] == "anchor_budget_unavailable"


def test_a_test_rater_takes_no_slot_and_signs_nothing(monkeypatch, signed, client):
    budget = Budget(count=0)
    _use(monkeypatch, budget)
    r = _rate(client, TEST_RATER)
    assert r.status_code == 200, r.text
    assert r.json()["erc8004_status"] == "skipped: platform=test"
    assert signed == [] and budget.claims == 0


def test_a_target_without_erc8004_id_takes_no_slot(monkeypatch, signed, client):
    budget = Budget(count=0)
    _use(monkeypatch, budget)
    r = _rate(client, RATERS[0], to="did:moltrust:" + "0ff0" * 4)
    assert r.status_code == 200, r.text
    assert signed == [] and budget.claims == 0


# --- the door itself, for the second caller (/identity/erc8004/validate) -------------

async def test_the_door_refuses_before_the_signer_is_reached(monkeypatch):
    _use(monkeypatch, Budget(count=3))

    def signer(*a, **k):
        raise AssertionError("post_reputation_feedback was reached with the budget used up")

    monkeypatch.setattr(erc, "post_reputation_feedback", signer)
    result = await m.reputation_feedback_for_agents(
        Conn({"budget": Budget(), "ratings": set()}), [RATERS[0], TARGET], AGENT_ID, TARGET, 5)
    assert result == {"tx_hash": None, "status": "daily_anchor_budget"}
