"""Lab DEFEKT-REPUTATION-1219: POST /reputation/rate against the daily anchor budget.

Independent re-run of the kta1kri report of 19.12.2026 (against 774c6a9). It
follows the report's road through the real handler: rate_agent ->
reputation_feedback_for_agents -> erc8004.post_reputation_feedback, with the
chain stubbed (stand-in Web3, throwaway key made here, no node, no request to
api.moltrust.ch, nothing ever signed with 0xD63f).

Expected on every commit: a rating signs giveFeedback only with a slot from
ANCHOR_DAILY_BUDGET, so with the budget used up nothing is signed and every
signature has a slot behind it. Each case prints one LAB line for the run log.

Cases
  R1 report as written: one rater, one target, three ratings (repo schema,
     no UNIQUE on ratings), budget used up.
  R2 production schema (UNIQUE(from_did, to_did)): three raters, budget used up.
  R3 signatures never exceed slots: budget 200 with 199 used, five raters.
  K1 control: budget free, one rating, signs exactly once (lab is live).
  K2 control: ERC8004_REPUTATION_ENABLED is not consulted on this road; the
     gated writer erc8004_reputation.publish_verdict is never called.
"""
import contextlib

import asyncpg
import pytest
from eth_account import Account
from fastapi.testclient import TestClient

import app.erc8004 as erc
import app.main as m

TARGET = "did:moltrust:" + "a1b2" * 4
RATERS = ["did:moltrust:" + f"{0xc000 + i:04x}" * 4 for i in range(6)]
AGENT_ID = 424242
FAKE_TX = b"\xab" * 32
STATE = {}


class DB:
    def __init__(self, used, unique):
        self.used = used
        self.claims = 0
        self.unique = unique
        self.ratings = []


class Conn:
    def __init__(self, db):
        self.db = db

    async def fetchval(self, sql, *args):
        if "INSERT INTO anchor_budget" in sql:
            self.db.claims += 1
            self.db.used += 1
            return self.db.used
        if sql.startswith("SELECT platform FROM agents WHERE did"):
            return "a2a"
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
            if self.db.unique and pair in self.db.ratings:
                raise asyncpg.exceptions.UniqueViolationError("ratings_from_did_to_did_key")
            self.db.ratings.append(pair)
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
        return 1

    def sign_transaction(self, tx, key):
        assert key == STATE["key"], "only the throwaway key signs in this lab"
        self.signed.append(tx)

        class Signed:
            raw_transaction = b"\x02"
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
    class functions:  # noqa: N801
        @staticmethod
        def giveFeedback(*args):  # noqa: N802
            return FakeCall(args)


@pytest.fixture
def lab(monkeypatch):
    signed = []
    verdicts = []
    acct = Account.create()
    STATE["key"] = acct.key.hex()
    monkeypatch.setattr(erc, "_WRITE_KEY", STATE["key"])
    monkeypatch.setattr(erc, "_WRITE_ADDR", acct.address)
    monkeypatch.setattr(erc, "_get_w3", lambda: FakeW3(signed))
    monkeypatch.setattr(erc, "_get_reputation_write_contract", lambda: FakeContract())
    monkeypatch.setattr(m.limiter, "enabled", False)
    monkeypatch.delenv("ERC8004_REPUTATION_ENABLED", raising=False)

    import app.erc8004_reputation as rep

    def no_verdict(*a, **k):
        verdicts.append(a)
        raise AssertionError("gated writer reached")

    monkeypatch.setattr(rep, "publish_verdict", no_verdict)

    async def no_refusal(conn, actor, parties=None):
        return None

    monkeypatch.setattr(m._revocation_guard, "refusal", no_refusal)
    m.app.dependency_overrides[m.verify_api_key] = lambda: "mt_lab_key"
    try:
        yield {"client": TestClient(m.app), "signed": signed, "verdicts": verdicts,
               "mp": monkeypatch}
    finally:
        m.app.dependency_overrides.pop(m.verify_api_key, None)


def _setup(lab, used, cap, unique):
    db = DB(used=used, unique=unique)
    lab["mp"].setattr(m, "db_pool", Pool(db))
    lab["mp"].setattr(m, "ANCHOR_DAILY_BUDGET", cap)
    return db


def _rate(lab, rater):
    STATE["caller"] = rater
    r = lab["client"].post("/reputation/rate",
                           json={"from_did": rater, "to_did": TARGET, "score": 5})
    assert r.status_code == 200, r.text
    return r.json()


def _log(case, lab, db, n):
    print(f"LAB {case}: ratings={n} signed={len(lab['signed'])} "
          f"slot_claims={db.claims} publish_verdict_calls={len(lab['verdicts'])}")


def test_r1_report_as_written_same_pair_three_times_budget_used_up(lab):
    db = _setup(lab, used=200, cap=200, unique=False)
    for _ in range(3):
        _rate(lab, RATERS[0])
    _log("R1", lab, db, 3)
    assert lab["signed"] == [], f"{len(lab['signed'])} giveFeedback signed over the daily budget"


def test_r2_production_schema_three_raters_budget_used_up(lab):
    db = _setup(lab, used=200, cap=200, unique=True)
    for rater in RATERS[:3]:
        _rate(lab, rater)
    _log("R2", lab, db, 3)
    assert lab["signed"] == [], f"{len(lab['signed'])} giveFeedback signed over the daily budget"


def test_r3_signatures_never_exceed_slots(lab):
    db = _setup(lab, used=199, cap=200, unique=True)
    for rater in RATERS[:5]:
        _rate(lab, rater)
    _log("R3", lab, db, 5)
    assert db.claims == 5, f"{db.claims} slot claims for 5 ratings that would sign"
    assert len(lab["signed"]) == 1, f"{len(lab['signed'])} signed with 1 slot left"


def test_k1_control_free_budget_signs_once(lab):
    db = _setup(lab, used=0, cap=200, unique=True)
    body = _rate(lab, RATERS[5])
    _log("K1", lab, db, 1)
    assert len(lab["signed"]) == 1
    assert lab["signed"][0]["args"][0] == AGENT_ID
    assert body["erc8004_tx"] == "0x" + FAKE_TX.hex()


def test_k2_control_gated_writer_not_on_this_road(lab):
    db = _setup(lab, used=0, cap=200, unique=True)
    _rate(lab, RATERS[4])
    _log("K2", lab, db, 1)
    assert lab["verdicts"] == []
