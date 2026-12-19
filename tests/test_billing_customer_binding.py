"""A checkout binds the key's own account to its own Stripe customer (ops BILLING-SLOT-1216).

Negative cases: no key, a foreign mail address, a foreign payer_ref in the body,
a webhook that names another account, an account that already holds a customer.
Silence: the key's own checkout goes through and binds once.

No database and no network: tests/ads_fakes.py stands in for the tables, Stripe
calls are monkeypatched and recorded, webhook events are signed with the
process's test secret and go through stripe.Webhook.construct_event.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from types import SimpleNamespace

import pytest
import stripe
from fastapi.testclient import TestClient

import app.billing as billing
import app.main as main
from app import accounts
from tests.ads_fakes import FakeDB

KEY_A = "mt_test_bind_a_00000000000000000"     # attacker / ordinary buyer, no customer yet
KEY_V = "mt_test_bind_v_00000000000000000"     # victim, bound to cus_victim
KEY_LEGACY = "mt_test_bind_legacy_000000000000"
VICTIM_MAIL = "victim@victim-corp.example"


@pytest.fixture
def db(monkeypatch):
    fake = FakeDB()
    fake.add_key(KEY_A, payer_ref="pyr_a", email="a@attacker.example")
    fake.add_key(KEY_V, payer_ref="pyr_v", email=VICTIM_MAIL, customer="cus_victim")
    fake.add_key(KEY_LEGACY, payer_ref=None)
    for k in (KEY_A, KEY_V, KEY_LEGACY):
        main.API_KEYS.add(k)
    monkeypatch.setattr(main, "db_pool", fake.pool())
    main.limiter.reset()
    yield fake
    main.limiter.reset()


@pytest.fixture
def client(db):
    return TestClient(main.app, raise_server_exceptions=False)


@pytest.fixture
def st(monkeypatch):
    rec = SimpleNamespace(listed=[], created=[], sessions=[], portals=[])

    def c_list(**kw):
        rec.listed.append(kw)
        found = [SimpleNamespace(id="cus_victim", to_dict=lambda: {"metadata": {}})] \
            if kw.get("email") == VICTIM_MAIL else []
        return SimpleNamespace(data=found)

    def c_create(**kw):
        cid = f"cus_new{len(rec.created) + 1}"
        rec.created.append((cid, kw))
        return SimpleNamespace(id=cid)

    def s_create(**kw):
        rec.sessions.append(kw)
        return SimpleNamespace(id=f"cs_test_{len(rec.sessions)}", url="https://checkout/x")

    monkeypatch.setattr(stripe.Customer, "list", c_list)
    monkeypatch.setattr(stripe.Customer, "create", c_create)
    monkeypatch.setattr(stripe.Customer, "modify", lambda *a, **kw: None)
    monkeypatch.setattr(stripe.Customer, "retrieve",
                        lambda *a, **kw: SimpleNamespace(to_dict=lambda: {"metadata": {}}))
    monkeypatch.setattr(stripe.Price, "list", lambda **kw: SimpleNamespace(
        data=[SimpleNamespace(id="price_slot", tax_behavior=None)]))
    monkeypatch.setattr(stripe.checkout.Session, "create", s_create)
    monkeypatch.setattr(stripe.billing_portal.Session, "create",
                        lambda **kw: rec.portals.append(kw["customer"])
                        or SimpleNamespace(url="https://portal/" + kw["customer"]))
    return rec


def _signed(event: dict):
    payload = json.dumps(event).encode()
    ts = int(time.time())
    sig = hmac.new(billing.WEBHOOK_SECRET.encode(), f"{ts}.".encode() + payload,
                   hashlib.sha256).hexdigest()
    return payload, {"Stripe-Signature": f"t={ts},v1={sig}", "Content-Type": "application/json"}


def _sub_created(customer, payer_ref, sid="sub_bind_1"):
    return {"id": "evt_" + sid, "type": "customer.subscription.created",
            "data": {"object": {"id": sid, "customer": customer, "status": "active",
                                "current_period_end": int(time.time()) + 86400,
                                "metadata": {"tier": "slot", "payer_ref": payer_ref,
                                             "referral_source": "t"},
                                "items": {"data": [{"quantity": 1}]}}}}


# ── checkout ──────────────────────────────────────────────────────────────────

def test_slot_without_key_is_401_and_reaches_no_stripe_call(client, st):
    r = client.post("/billing/checkout", json={"tier": "slot", "email": VICTIM_MAIL, "payer_ref": "pyr_a"})
    assert r.status_code == 401
    assert st.listed == [] and st.sessions == [] and st.created == []


def test_foreign_mail_is_never_looked_up(client, db, st):
    r = client.post("/billing/checkout", json={"tier": "slot", "email": VICTIM_MAIL},
                    headers={"X-API-Key": KEY_A})
    assert r.status_code == 200, r.text
    assert st.listed == []
    s = st.sessions[0]
    assert s["customer"] == "cus_new1" != "cus_victim"
    assert s["metadata"]["payer_ref"] == "pyr_a"
    assert s["subscription_data"]["metadata"]["payer_ref"] == "pyr_a"
    assert s["client_reference_id"] == "pyr_a"
    assert db.accounts["pyr_a"]["stripe_customer_id"] == "cus_new1"
    assert db.accounts["pyr_v"]["stripe_customer_id"] == "cus_victim"


def test_foreign_payer_ref_in_body_is_403(client, db, st):
    r = client.post("/billing/checkout", json={"tier": "slot", "payer_ref": "pyr_v"},
                    headers={"X-API-Key": KEY_A})
    assert r.status_code == 403
    assert "payer_ref" in r.json()["detail"]
    assert st.sessions == [] and st.created == []


@pytest.mark.parametrize("tier", ["base", "ads_pro", "verifier_usage"])
def test_foreign_payer_ref_is_403_on_every_path(client, st, tier):
    r = client.post("/billing/checkout", json={"tier": tier, "payer_ref": "pyr_v"},
                    headers={"X-API-Key": KEY_A})
    assert r.status_code == 403, (tier, r.status_code, r.text)
    assert st.sessions == []


def test_silence_own_checkout_reuses_the_bound_customer(client, db, st):
    r = client.post("/billing/checkout", json={"tier": "slot", "payer_ref": "pyr_v"},
                    headers={"X-API-Key": KEY_V})
    assert r.status_code == 200, r.text
    assert st.created == [] and st.listed == []
    assert st.sessions[0]["customer"] == "cus_victim"
    assert st.sessions[0]["metadata"]["payer_ref"] == "pyr_v"


def test_silence_legacy_key_gets_an_account_and_a_new_customer(client, db, st):
    r = client.post("/billing/checkout", json={"tier": "slot"}, headers={"X-API-Key": KEY_LEGACY})
    assert r.status_code == 200, r.text
    payer = db.api_keys[KEY_LEGACY]["payer_ref"]
    assert payer.startswith("pyr_")
    assert st.sessions[0]["metadata"]["payer_ref"] == payer
    assert db.accounts[payer]["stripe_customer_id"] == "cus_new1"


# ── webhook ───────────────────────────────────────────────────────────────────

def test_webhook_does_not_bind_a_customer_of_another_account(client, db, st):
    payload, headers = _signed(_sub_created("cus_victim", "pyr_a"))
    r = client.post("/billing/webhook", content=payload, headers=headers)
    assert r.status_code == 200
    assert db.accounts["pyr_a"]["stripe_customer_id"] is None
    assert db.accounts["pyr_v"]["stripe_customer_id"] == "cus_victim"
    # booked without account: the subscription grants pyr_a nothing
    assert db.subs["sub_bind_1"]["payer_ref"] is None
    r = client.post("/billing/portal", json={}, headers={"X-API-Key": KEY_A})
    assert r.status_code == 404 and st.portals == []


def test_webhook_does_not_overwrite_an_existing_binding(client, db, st):
    payload, headers = _signed(_sub_created("cus_other", "pyr_v", sid="sub_bind_2"))
    assert client.post("/billing/webhook", content=payload, headers=headers).status_code == 200
    assert db.accounts["pyr_v"]["stripe_customer_id"] == "cus_victim"
    assert db.subs["sub_bind_2"]["payer_ref"] is None


def test_silence_webhook_binds_the_accounts_own_new_customer(client, db, st):
    payload, headers = _signed(_sub_created("cus_own", "pyr_a", sid="sub_bind_3"))
    assert client.post("/billing/webhook", content=payload, headers=headers).status_code == 200
    assert db.accounts["pyr_a"]["stripe_customer_id"] == "cus_own"
    assert db.subs["sub_bind_3"]["payer_ref"] == "pyr_a"
    r = client.post("/billing/portal", json={}, headers={"X-API-Key": KEY_A})
    assert r.status_code == 200 and st.portals == ["cus_own"]


# ── bind_stripe_customer itself ───────────────────────────────────────────────

def _bind(db, payer_ref, customer):
    async def run():
        async with db.pool().acquire() as conn:
            return await accounts.bind_stripe_customer(conn, payer_ref, customer)
    return asyncio.run(run())


def test_bind_outcomes():
    db = FakeDB()
    db.add_key("k1", payer_ref="pyr_1")
    db.add_key("k2", payer_ref="pyr_2", customer="cus_2")
    assert _bind(db, "pyr_1", "cus_1") == accounts.BIND_BOUND
    assert _bind(db, "pyr_1", "cus_1") == accounts.BIND_ALREADY
    assert _bind(db, "pyr_1", "cus_9") == accounts.BIND_ACCOUNT_HAS_OTHER
    assert _bind(db, "pyr_1", "cus_2") == accounts.BIND_CUSTOMER_ELSEWHERE
    assert _bind(db, "pyr_missing", "cus_3") == accounts.BIND_NO_ACCOUNT
    assert db.accounts["pyr_1"]["stripe_customer_id"] == "cus_1"
    assert db.accounts["pyr_2"]["stripe_customer_id"] == "cus_2"
    assert "pyr_missing" not in db.accounts


CHECKOUT_MODULES = ("billing.py", "subscriptions.py", "accounts.py")


def test_no_stripe_customer_lookup_by_mail_in_checkout_modules():
    # The lookup that bound a stranger's customer stays out of every module that
    # makes a checkout or writes accounts.stripe_customer_id. (app/reseller_invoice.py
    # still looks up by mail; it is an admin path that writes no binding.)
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "app"
    texts = {name: (root / name).read_text(encoding="utf-8") for name in CHECKOUT_MODULES}
    assert all("stripe" in t for t in texts.values())
    hits = [name for name, t in texts.items() if "Customer.list(" in t]
    assert hits == [], hits


def test_only_accounts_writes_the_binding():
    # One writer for accounts.stripe_customer_id, the one with the rules above.
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "app"
    writers = sorted(str(p.relative_to(root)) for p in root.rglob("*.py")
                     if "SET stripe_customer_id" in p.read_text(encoding="utf-8"))
    assert writers == ["accounts.py"], writers
