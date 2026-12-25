"""Evidence quota at the /enforce boundary (ops BELEG-ZAEHLUNG-1216, app/evidence_quota.py).

One test per counting rule, plus the silent normal case next to every threshold.
Invariant docs/invariants/c-evidence-quota-rules.yaml runs this file.

No database: tests/ads_fakes.py answers the statements of app/evidence_quota.py.
"""
from __future__ import annotations

import base64
import dataclasses

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

import app.main as main
from app import ads_demo
from app import evidence_quota as eq
from app.enforcement import receipt as R
from tests.ads_fakes import FakeDB

FREE_KEY = "mt_test_ev_free_00000000000000000"
PAID_KEY = "mt_test_ev_paid_00000000000000000"
BIG_KEY = "mt_test_ev_big_000000000000000000"
LEGACY_KEY = "mt_test_ev_legacy_000000000000000"
OPERATOR_KEY = "mt_test_ev_operator_0000000000000"
FOREIGN_DID = "did:moltrust:f0e1d2c3b4a59687"
OWN_DID = "did:moltrust:00aa11bb22cc33dd"
MK = eq.month_key()


@pytest.fixture
def db(monkeypatch):
    fake = FakeDB()
    fake.add_key(FREE_KEY, payer_ref="pyr_free", email="checker@example.com")
    fake.add_key(PAID_KEY, payer_ref="pyr_paid", email="paid@example.com", customer="cus_paid")
    fake.add_key(BIG_KEY, payer_ref="pyr_big", email="big@example.com")
    fake.add_key(LEGACY_KEY, payer_ref=None)
    fake.add_key(OPERATOR_KEY, payer_ref="pyr_operator", email="op@example.com")
    fake.add_sub("sub_paid", "pyr_paid", tier=eq.USAGE_PLAN)    # Free with a card on file
    fake.add_sub("sub_big", "pyr_big", tier=eq.PRO_PLAN)
    fake.bind_agent(OWN_DID, "pyr_operator")
    for k in (FREE_KEY, PAID_KEY, BIG_KEY, LEGACY_KEY, OPERATOR_KEY):
        main.API_KEYS.add(k)
    monkeypatch.setattr(main, "db_pool", fake.pool())
    main.limiter.reset()
    yield fake
    main.limiter.reset()


@pytest.fixture
def client(db):
    return TestClient(main.app, raise_server_exceptions=False)


@pytest.fixture
def mails(monkeypatch):
    sent = []

    async def fake_deliver(to, subject, text):
        sent.append({"to": to, "subject": subject, "text": text})
        return True

    monkeypatch.setattr(eq, "deliver_mail", fake_deliver)
    return sent


def _mandate(principal=FOREIGN_DID, disposition="allow"):
    """A plain (non-ads) mandate built from the ads demo grants, with its principal set."""
    m = ads_demo._sdk().build_mandate(ads_demo.profile())
    m.pop("profile", None)
    if principal is None:
        m.pop("principal", None)
    else:
        m["principal"] = {**(m.get("principal") or {}), "did": principal}
    if disposition != "allow":
        for g in m["grants"]:
            g["disposition"] = disposition
    return m


def _tx(budget_cents=18_000):
    ads = ads_demo._sdk()
    return {"action": ads.check_action("campaign_management-update_campaign_budget",
                                       "budget_daily"),
            "t_min": int(ads_demo.DECIDED_AT.timestamp()) // 60,
            "account_id": "ENTITYDEMO123", "brand": "Acme Outdoor",
            "daily_budget": budget_cents, "total_daily_budget": 57_000 - 12_000 + budget_cents}


def _check(client, headers, mandate=None, tx=None):
    return client.post("/enforce/check",
                       json={"mandate": _mandate() if mandate is None else mandate,
                             "transaction": tx or _tx()},
                       headers=headers)


def _seed(db, ref, used, kind=eq.KIND_EVIDENCE):
    db.ev_meter[(ref, MK, kind)] = {"used": used, "overage": 0, "warned_80_at": None}


# ── decision of 16.12.2026 ───────────────────────────────────────────────────

def test_quotas_are_the_decided_ones():
    """Variant A of 16.12.2026 (#31, comment 7764525298): no 100k tier."""
    assert eq.QUOTA == {"verifier_free": 10_000, "verifier_usage": 10_000,
                        "verifier_pro": 1_000_000}
    assert eq.OVERAGE_PLANS == {"verifier_usage", "verifier_pro"}
    assert eq.warn_at(10_000) == 8_000 and eq.warn_at(1_000_000) == 800_000
    assert eq.upgrade_link("verifier_free") == "https://moltrust.ch/pricing?plan=verifier_usage#verifier"
    assert eq.upgrade_link("verifier_usage") == "https://moltrust.ch/pricing?plan=verifier_pro#verifier"
    assert eq.upgrade_link("verifier_pro") == eq.ENTERPRISE_URL


# ── rule 1: foreign agent -> evidence quota ───────────────────────────────────

def test_receipt_about_a_foreign_agent_counts_on_the_evidence_quota(client, db):
    r = _check(client, {"X-API-Key": FREE_KEY})
    assert r.status_code == 200, r.text
    assert r.json()["verdict"] == "PERMIT"
    assert db.ev_used("pyr_free", MK) == 1
    assert db.ev_used("pyr_free", MK, eq.KIND_AGENT_PLAN) == 0
    assert r.headers["X-MolTrust-Receipt-Kind"] == "evidence"
    assert r.headers["X-MolTrust-Evidence-Used"] == "1"
    assert r.headers["X-MolTrust-Evidence-Limit"] == "10000"
    assert "X-MolTrust-Evidence-Upgrade" not in r.headers


def test_mandate_without_principal_counts_as_foreign(client, db):
    r = _check(client, {"X-API-Key": OPERATOR_KEY}, mandate=_mandate(principal=None))
    assert r.status_code == 200, r.text
    assert db.ev_used("pyr_operator", MK) == 1
    assert db.ev_used("pyr_operator", MK, eq.KIND_AGENT_PLAN) == 0


# ── rule 2: own agent -> agent plan ───────────────────────────────────────────

def test_operation_of_an_own_agent_counts_on_the_agent_plan(client, db):
    r = _check(client, {"X-API-Key": OPERATOR_KEY}, mandate=_mandate(principal=OWN_DID))
    assert r.status_code == 200, r.text
    assert db.ev_used("pyr_operator", MK, eq.KIND_AGENT_PLAN) == 1
    assert db.ev_used("pyr_operator", MK) == 0
    assert r.headers["X-MolTrust-Receipt-Kind"] == "agent_plan"


def test_own_agent_of_another_account_is_foreign(client, db):
    """OWN_DID belongs to pyr_operator; for pyr_free it is a foreign agent."""
    _check(client, {"X-API-Key": FREE_KEY}, mandate=_mandate(principal=OWN_DID))
    assert db.ev_used("pyr_free", MK) == 1
    assert db.ev_used("pyr_free", MK, eq.KIND_AGENT_PLAN) == 0


def test_did_header_alone_naming_itself_is_not_an_own_agent(client, db):
    """The header proves nothing (ops EVIDENCE-DID-QUOTA-1217): no agent plan, no DID
    bucket. The signed variant is in tests/test_evidence_did_header.py."""
    did = "did:moltrust:1234567890abcdef"
    r = _check(client, {"X-MolTrust-DID": did}, mandate=_mandate(principal=did))
    assert r.status_code == 200, r.text
    assert db.ev_used("did:" + did, MK, eq.KIND_AGENT_PLAN) == 0
    assert db.ev_used("did:" + did, MK) == 0
    assert r.headers["X-MolTrust-Receipt-Kind"] == "evidence"


def test_did_header_alone_never_counts_on_the_bound_account(client, db):
    r = _check(client, {"X-MolTrust-DID": OWN_DID})
    assert r.status_code == 200, r.text
    assert db.ev_used("pyr_operator", MK) == 0
    assert [k[0] for k in db.ev_meter if k[0].startswith(eq.ADDRESS_PREFIX)]


# ── rule 3: every operation exactly once ──────────────────────────────────────

def test_same_operation_twice_counts_once(client, db):
    assert _check(client, {"X-API-Key": FREE_KEY}).status_code == 200
    again = _check(client, {"X-API-Key": FREE_KEY})
    assert again.status_code == 200
    assert db.ev_used("pyr_free", MK) == 1
    assert len(db.ev_ops) == 1


def test_two_operations_count_twice(client, db):
    """Silent normal case for the rule above: a different transaction is a new operation."""
    _check(client, {"X-API-Key": FREE_KEY}, tx=_tx(18_000))
    _check(client, {"X-API-Key": FREE_KEY}, tx=_tx(18_100))
    assert db.ev_used("pyr_free", MK) == 2


@pytest.mark.parametrize("disposition,verdict", [("forbid", "DENY"), ("hold", "PENDING")])
def test_deny_and_pending_count_like_permit(client, db, disposition, verdict):
    r = _check(client, {"X-API-Key": FREE_KEY}, mandate=_mandate(disposition=disposition))
    assert r.status_code == 200, r.text
    assert r.json()["verdict"] == verdict
    assert db.ev_used("pyr_free", MK) == 1


@pytest.fixture
def receipt_key(monkeypatch):
    key = Ed25519PrivateKey.generate()
    monkeypatch.setenv(R.KEY_VAR, key.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
        serialization.NoEncryption()).hex())
    monkeypatch.delenv(R.ALG_VAR, raising=False)
    return key


def test_check_and_check_with_evidence_for_one_operation_count_once(client, db, receipt_key):
    from tests.test_enforce_check_with_evidence import _body
    body = _body()
    first = client.post("/enforce/check-with-evidence", json=body, headers={"X-API-Key": FREE_KEY})
    assert first.status_code == 200, first.text
    assert first.headers["X-MolTrust-Evidence-Used"] == "1"
    second = client.post("/enforce/check",
                         json={"mandate": body["mandate"], "transaction": body["transaction"]},
                         headers={"X-API-Key": FREE_KEY})
    assert second.status_code == 200, second.text
    assert db.ev_used("pyr_free", MK) == 1


# ── rule 4: recomputing never counts ──────────────────────────────────────────

def test_ratify_never_counts(client, db):
    r = client.post("/enforce/ratify", headers={"X-API-Key": FREE_KEY},
                    json={"prior_record": {"core": {}}, "decision": "PERMIT",
                          "authority_proof": {"mandate": _mandate()}})
    assert r.status_code in (200, 422), r.text
    assert db.ev_meter == {} and db.ev_ops == {}
    assert not any("evidence_" in s for s in db.statements)


def test_trust_list_never_counts(client, db, receipt_key):
    assert client.get("/enforce/trust-list", headers={"X-API-Key": FREE_KEY}).status_code == 200
    assert db.ev_meter == {}
    assert not any("evidence_" in s for s in db.statements)


def test_ads_mandate_stays_on_the_ads_plan(client, db):
    m = ads_demo._sdk().build_mandate(ads_demo.profile())
    r = _check(client, {"X-API-Key": FREE_KEY}, mandate=m)
    assert r.status_code == 200, r.text
    assert db.ev_meter == {}
    assert list(db.meter.values()) == [1]


# ── quota: 80 % mail, 100 % 402 (free) or overage (paid) ──────────────────────

def test_free_quota_used_up_is_402_with_the_upgrade_link(client, db, monkeypatch):
    _seed(db, "pyr_free", 9_999)
    called = []
    real = main.enforce_check
    monkeypatch.setattr(main, "enforce_check", lambda *a, **k: called.append(1) or real(*a, **k))

    last = _check(client, {"X-API-Key": FREE_KEY}, tx=_tx(18_000))
    assert last.status_code == 200 and last.json()["verdict"] == "PERMIT"
    over = _check(client, {"X-API-Key": FREE_KEY}, tx=_tx(18_100))
    assert over.status_code == 402
    body = over.json()
    assert body["error"] == "evidence_quota_exhausted"
    assert body["plan"] == "verifier_free" and body["limit"] == 10_000 and body["used"] == 10_000
    assert body["upgrade"] == eq.upgrade_link("verifier_free")
    assert [o["tier"] for o in body["checkout"]["options"]] == ["verifier_usage", "verifier_pro"]
    assert "verdict" not in body
    assert called == [1]                          # the kernel was not asked for the refused call
    assert db.ev_used("pyr_free", MK) == 10_000   # nothing counted for the refused call


def test_free_quota_refuses_new_operations_but_repeats_a_counted_one(client, db):
    _check(client, {"X-API-Key": FREE_KEY})
    db.ev_meter[("pyr_free", MK, eq.KIND_EVIDENCE)]["used"] = 10_000
    assert _check(client, {"X-API-Key": FREE_KEY}).status_code == 200
    assert _check(client, {"X-API-Key": FREE_KEY}, tx=_tx(18_100)).status_code == 402


def test_own_agents_are_not_stopped_by_the_evidence_quota(client, db):
    _seed(db, "pyr_operator", 10_000)
    r = _check(client, {"X-API-Key": OPERATOR_KEY}, mandate=_mandate(principal=OWN_DID))
    assert r.status_code == 200, r.text


def test_mail_at_80_percent_once_with_the_same_link(client, db, mails):
    _seed(db, "pyr_free", 7_998)
    _check(client, {"X-API-Key": FREE_KEY}, tx=_tx(18_000))       # 7,999: silent
    assert mails == []
    r = _check(client, {"X-API-Key": FREE_KEY}, tx=_tx(18_100))   # 8,000: mail
    assert len(mails) == 1
    assert mails[0]["to"] == "checker@example.com"
    assert eq.upgrade_link("verifier_free") in mails[0]["text"]
    assert r.headers["X-MolTrust-Evidence-Upgrade"] == eq.upgrade_link("verifier_free")
    _check(client, {"X-API-Key": FREE_KEY}, tx=_tx(18_200))       # 8,001: no second mail
    assert len(mails) == 1


def test_an_unconfirmed_address_gets_the_link_and_no_notice(client, db, mails, monkeypatch):
    """The same flow against Postgres: tests/test_signup_foreign_mail.py."""
    links = []

    async def link(to, subject, text):
        links.append({"to": to, "text": text})
        return True

    from app import subscriptions
    monkeypatch.setattr(subscriptions, "deliver_mail", link)
    db.confirmed.discard("pyr_free")
    _seed(db, "pyr_free", 7_999)
    _check(client, {"X-API-Key": FREE_KEY}, tx=_tx(18_000))
    _check(client, {"X-API-Key": FREE_KEY}, tx=_tx(18_100))
    assert mails == []
    assert [x["to"] for x in links] == ["checker@example.com"]
    assert "/billing/confirm-email?token=" in links[0]["text"]
    assert eq.upgrade_link("verifier_free") not in links[0]["text"]


def test_failed_mail_is_retried_on_the_next_call(client, db, monkeypatch):
    attempts = []

    async def failing(to, subject, text):
        attempts.append(to)
        return len(attempts) > 1

    monkeypatch.setattr(eq, "deliver_mail", failing)
    _seed(db, "pyr_free", 7_999)
    _check(client, {"X-API-Key": FREE_KEY}, tx=_tx(18_000))
    assert db.ev_meter[("pyr_free", MK, eq.KIND_EVIDENCE)]["warned_80_at"] is None
    _check(client, {"X-API-Key": FREE_KEY}, tx=_tx(18_100))
    assert len(attempts) == 2
    assert db.ev_meter[("pyr_free", MK, eq.KIND_EVIDENCE)]["warned_80_at"] is not None


def test_free_with_card_over_quota_goes_on_as_overage_event(client, db, mails):
    _seed(db, "pyr_paid", 10_000)
    r = _check(client, {"X-API-Key": PAID_KEY})
    assert r.status_code == 200, r.text
    assert r.headers["X-MolTrust-Evidence-Overage"] == "1"
    assert r.headers["X-MolTrust-Evidence-Plan"] == "verifier_usage"
    assert r.headers["X-MolTrust-Evidence-Limit"] == "10000"
    row = db.ev_meter[("pyr_paid", MK, eq.KIND_EVIDENCE)]
    assert row["used"] == 10_001 and row["overage"] == 1
    assert len(db.ev_overage) == 1 and db.ev_overage[0][:2] == ("pyr_paid", MK)


def test_free_with_card_within_quota_records_no_overage(client, db):
    _seed(db, "pyr_paid", 5_000)
    r = _check(client, {"X-API-Key": PAID_KEY})
    assert r.status_code == 200
    assert "X-MolTrust-Evidence-Overage" not in r.headers
    assert db.ev_overage == []


def test_pro_over_one_million_goes_on_as_overage_event(client, db, mails):
    _seed(db, "pyr_big", 1_000_000)
    r = _check(client, {"X-API-Key": BIG_KEY})
    assert r.status_code == 200, r.text
    assert r.headers["X-MolTrust-Evidence-Plan"] == "verifier_pro"
    assert r.headers["X-MolTrust-Evidence-Overage"] == "1"
    assert db.ev_overage[0][:2] == ("pyr_big", MK)


def test_pro_limit_and_enterprise_link(client, db, mails):
    _seed(db, "pyr_big", 799_999)
    r = _check(client, {"X-API-Key": BIG_KEY})
    assert r.headers["X-MolTrust-Evidence-Limit"] == "1000000"
    assert "X-MolTrust-Evidence-Overage" not in r.headers
    assert len(mails) == 1 and eq.ENTERPRISE_URL in mails[0]["text"]


# ── no fallback in the permitting direction ───────────────────────────────────

def test_no_database_is_503_never_an_uncounted_verdict(monkeypatch):
    monkeypatch.setattr(main, "db_pool", None)
    main.API_KEYS.add(FREE_KEY)
    main.limiter.reset()
    r = TestClient(main.app).post("/enforce/check", headers={"X-API-Key": FREE_KEY},
                                  json={"mandate": _mandate(), "transaction": _tx()})
    assert r.status_code == 503
    assert r.json()["error"] == "evidence_meter_unavailable"
    assert "verdict" not in r.json()


# ── usage endpoint (customer, Stripe hand-off) ────────────────────────────────

def test_usage_endpoint_reports_both_meters(client, db):
    _check(client, {"X-API-Key": OPERATOR_KEY})
    _check(client, {"X-API-Key": OPERATOR_KEY}, mandate=_mandate(principal=OWN_DID))
    r = client.get("/evidence/usage", headers={"X-API-Key": OPERATOR_KEY})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["account"] == "pyr_operator" and b["month"] == MK and b["plan"] == "verifier_free"
    assert b["evidence"]["used"] == 1 and b["evidence"]["limit"] == 10_000
    assert b["evidence"]["remaining"] == 9_999
    assert b["agent_plan"]["operations"] == 1
    assert b["upgrade"] == eq.upgrade_link("verifier_free")


def test_usage_endpoint_needs_auth_and_a_valid_month(client, db):
    assert client.get("/evidence/usage").status_code == 401
    assert client.get("/evidence/usage?month=2026-13",
                      headers={"X-API-Key": FREE_KEY}).status_code == 422


def test_usage_endpoint_is_in_openapi(client):
    spec = client.get("/openapi.json").json()
    op = spec["paths"]["/evidence/usage"]["get"]
    assert "200" in op["responses"]
    schema = spec["components"]["schemas"]["EvidenceUsageResponse"]
    assert {"account", "month", "plan", "evidence", "agent_plan", "upgrade"} <= set(schema["properties"])
    assert "/evidence/charge" in spec["paths"]


def test_admin_meter_lists_accounts_for_the_stripe_hand_off(client, db, monkeypatch):
    monkeypatch.setenv("ADMIN_KEY", "test-admin-key")
    _seed(db, "pyr_paid", 100_000)
    _check(client, {"X-API-Key": PAID_KEY})
    assert client.get("/admin/evidence/meter").status_code == 401
    r = client.get(f"/admin/evidence/meter?month={MK}", headers={"x-admin-key": "test-admin-key"})
    assert r.status_code == 200, r.text
    rows = {a["account_ref"]: a for a in r.json()["accounts"]}
    assert rows["pyr_paid"]["overage"] == 1
    assert rows["pyr_paid"]["overage_events_unreported"] == 1
    assert rows["pyr_paid"]["stripe_customer_id"] == "cus_paid"


# ── x402 route paid from the quota ────────────────────────────────────────────

MOLCHECK = "POST /guard/api/molcheck/check"


def _charge(client, key, op="a" * 64, route=MOLCHECK):
    return client.post("/evidence/charge", json={"route": route, "op": op},
                       headers={"X-API-Key": key} if key else {})


def test_plan_key_pays_molcheck_from_the_quota(client, db):
    r = _charge(client, FREE_KEY)
    assert r.status_code == 200, r.text
    assert r.json()["covered"] is True and r.json()["counted"] is True
    assert db.ev_used("pyr_free", MK) == 1
    again = _charge(client, FREE_KEY)                 # same call: once
    assert again.json()["counted"] is False
    assert db.ev_used("pyr_free", MK) == 1


def test_key_without_account_falls_back_to_x402(client, db):
    r = _charge(client, LEGACY_KEY)
    assert r.status_code == 403 and r.json()["error"] == "not_a_plan_key"
    assert db.ev_meter == {}


def test_charge_refuses_uncovered_routes_and_missing_key(client, db):
    assert _charge(client, FREE_KEY, route="GET /guard/api/agent/score").status_code == 422
    assert _charge(client, FREE_KEY, op="xyz").status_code == 422
    assert _charge(client, None).status_code == 401
    assert db.ev_meter == {}


def test_charge_over_free_quota_is_402(client, db):
    _seed(db, "pyr_free", 10_000)
    r = _charge(client, FREE_KEY)
    assert r.status_code == 402
    assert r.json()["upgrade"] == eq.upgrade_link("verifier_free")


# ── MolCheck's forwarded call: paid at moltguard, not counted again ───────────

OPERATOR_DID = "did:moltrust:214298170282752d"
TOKEN = "t" * 48


@pytest.mark.parametrize("presented,granted", [
    (TOKEN, True),
    (TOKEN[:-1] + "x", False),      # last character differs
    ("x" + TOKEN[1:], False),       # first character differs
    (TOKEN[:-1], False),
    (TOKEN + "t", False),
    ("\u00fc" * 48, False),         # not ASCII: refused, no exception
    ("\udcff" * 48, False),         # lone surrogate
])
def test_the_internal_token_is_compared_in_full(monkeypatch, presented, granted):
    monkeypatch.setenv(eq.PREPAID_TOKEN_VAR, TOKEN)
    assert eq.prepaid_by_internal_token(presented) is granted


@pytest.mark.parametrize("answer", [True, False])
@pytest.mark.parametrize("presented", [TOKEN, "x" * 48, "x"])
def test_only_the_constant_time_compare_decides(monkeypatch, presented, answer):
    # The answer of hmac.compare_digest is the result, for a right token as for a
    # wrong one. A plain == before it or instead of it would show in the response
    # time how much of the token matched, and it fails here.
    seen = []
    monkeypatch.setenv(eq.PREPAID_TOKEN_VAR, TOKEN)
    monkeypatch.setattr(eq.hmac, "compare_digest", lambda a, b: seen.append({a, b}) or answer)
    assert eq.prepaid_by_internal_token(presented) is answer
    assert seen == [{presented.encode(), TOKEN.encode()}]


def test_molcheck_forward_with_the_internal_token_is_not_counted(client, db, monkeypatch):
    monkeypatch.setenv(eq.PREPAID_TOKEN_VAR, TOKEN)
    r = _check(client, {"X-MolTrust-DID": OPERATOR_DID, eq.PREPAID_HEADER: TOKEN})
    assert r.status_code == 200, r.text
    assert r.headers["X-MolTrust-Receipt-Kind"] == "prepaid"
    assert db.ev_meter == {} and db.ev_ops == {}


@pytest.mark.parametrize("configured,presented", [
    (TOKEN, "wrong" * 10),      # wrong token
    (TOKEN, None),              # no header
    ("", ""),                   # nothing configured, empty header
    ("short", "short"),         # configured token too short to count as a secret
])
def test_without_the_right_token_the_operator_call_counts(client, db, monkeypatch,
                                                          configured, presented):
    monkeypatch.setenv(eq.PREPAID_TOKEN_VAR, configured)
    headers = {"X-MolTrust-DID": OPERATOR_DID}
    if presented is not None:
        headers[eq.PREPAID_HEADER] = presented
    r = _check(client, headers)
    assert r.status_code == 200, r.text
    # Counted under the client address: the header alone reaches no DID or account.
    assert [v["used"] for k, v in db.ev_meter.items()
            if k[0].startswith(eq.ADDRESS_PREFIX)] == [1]


# ── example answers, word for word (docs/evidence-quota.md) ───────────────────

EXAMPLE_402 = {
    "error": "evidence_quota_exhausted",
    "message": ("The free verifier plan includes 10000 receipts per calendar month (UTC); "
                "2027-01 is used up. With a card on file further receipts cost USD 1 per "
                "10,000; Verifier Pro includes 1,000,000. Receipts about your own agents stay "
                "on the agent plan, and recomputing a receipt is always free. Next step: "
                "https://moltrust.ch/pricing?plan=verifier_usage#verifier"),
    "plan": "verifier_free",
    "month": "2027-01",
    "used": 10000,
    "limit": 10000,
    "upgrade": "https://moltrust.ch/pricing?plan=verifier_usage#verifier",
    "next_plan": "verifier_usage",
    "checkout": {"endpoint": "POST https://api.moltrust.ch/billing/checkout",
                 "auth": "X-API-Key",
                 "options": [{"tier": "verifier_usage", "body": {"tier": "verifier_usage"}},
                             {"tier": "verifier_pro", "body": {"tier": "verifier_pro"}}]},
    "usage": "GET https://api.moltrust.ch/evidence/usage",
}


def test_example_402_body():
    assert eq._exhausted_body({}, "verifier_free", "2027-01", 10_000, 10_000) == EXAMPLE_402


def test_example_80_percent_mail():
    subject, text = eq.warning_mail({}, {"plan": "verifier_free", "limit": 10_000, "used": 8_000,
                                         "month": "2027-01", "kind": eq.KIND_EVIDENCE})
    assert subject == "MolTrust: 8000 of 10000 receipts used in 2027-01"
    assert text.splitlines()[0] == ("Your account has used 8000 of the 10000 receipts "
                                    "Verifier Free includes for 2027-01 (UTC calendar month).")
    assert "Next plan: https://moltrust.ch/pricing?plan=verifier_usage#verifier" in text
    assert "HTTP 402" in text
