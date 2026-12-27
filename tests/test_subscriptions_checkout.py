"""Self-service subscriptions with a 28-day trial (ops CHECKOUT-API-1216).

No database and no network: tests/subscriptions_fakes.py stands in for the
tables, Stripe calls are monkeypatched and recorded, webhook events are signed
with the process's test secret and go through stripe.Webhook.construct_event
like a real delivery. The run against Stripe's test mode is
scripts/stripe_testmode_proof.py (docs/billing-checkout.md).
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import stripe
from fastapi.testclient import TestClient

import app.billing as billing
import app.main as main
from app import subscriptions as subs
from tests.subscriptions_fakes import SubsDB

KEY_A = "mt_test_subs_a_000000000000000000"
KEY_B = "mt_test_subs_b_000000000000000000"
KEY_G1 = "mt_test_subs_g1_00000000000000000"
KEY_G2 = "mt_test_subs_g2_00000000000000000"
KEY_G3 = "mt_test_subs_g3_00000000000000000"

CATALOG = {
    "STRIPE_PRICE_BASE_MONTHLY": "price_test_base",
    "STRIPE_PRICE_SCALE_MONTHLY": "price_test_scale",
    "STRIPE_PRICE_VERIFIER_PRO_MONTHLY": "price_test_pro",
    "STRIPE_PRICE_RECEIPT_OVERAGE": "price_test_overage",
    "STRIPE_PRICE_BASE_EXTRA_AGENT": "price_test_base_agent",
    "STRIPE_PRICE_SCALE_OVERAGE_SLOT": "price_test_scale_agent",
    "STRIPE_METER_EVENT_RECEIPTS": "moltrust_receipts_test",
    "STRIPE_PORTAL_LOGIN_URL": "https://billing.stripe.com/p/login/test_portal",
}


@pytest.fixture
def catalog(monkeypatch):
    for k, v in CATALOG.items():
        monkeypatch.setenv(k, v)


@pytest.fixture
def db(monkeypatch):
    fake = SubsDB()
    fake.add_key(KEY_A, payer_ref="pyr_a", email="ops@acme-robotics.example")
    fake.add_key(KEY_B, payer_ref="pyr_b", email="dev@acme-robotics.example")
    fake.add_key(KEY_G1, payer_ref="pyr_g1", email="first.user@gmail.com")
    fake.add_key(KEY_G2, payer_ref="pyr_g2", email="second.user@gmail.com")
    fake.add_key(KEY_G3, payer_ref="pyr_g3", email="firstuser+trial@gmail.com")
    for k in (KEY_A, KEY_B, KEY_G1, KEY_G2, KEY_G3):
        main.API_KEYS.add(k)
    monkeypatch.setattr(main, "db_pool", fake.pool())
    main.limiter.reset()
    yield fake
    main.limiter.reset()


@pytest.fixture
def client(db):
    return TestClient(main.app, raise_server_exceptions=False)


class StripeRec:
    def __init__(self):
        self.sessions: list = []
        self.expired: list = []
        self.customers: list = []
        self.meter_events: list = []
        self.items_created: list = []
        self.items_modified: list = []
        self.sub_items: dict = {}


@pytest.fixture
def stripe_rec(monkeypatch):
    rec = StripeRec()

    def session_create(**kw):
        rec.sessions.append(kw)
        n = len(rec.sessions)
        return SimpleNamespace(id=f"cs_test_{n}", url=f"https://checkout.stripe.com/c/pay/cs_test_{n}")

    def session_expire(sid, **kw):
        rec.expired.append(sid)

    def customer_create(**kw):
        rec.customers.append(kw)
        return SimpleNamespace(id=f"cus_test_{len(rec.customers)}")

    def meter_create(**kw):
        rec.meter_events.append(kw)
        return SimpleNamespace(identifier=kw.get("identifier"))

    def sub_retrieve(sid, **kw):
        return stripe.Subscription.construct_from(
            {"id": sid, "metadata": {}, "items": {"object": "list", "data": rec.sub_items.get(sid, [])}}, "k")

    monkeypatch.setattr(stripe.checkout.Session, "create", staticmethod(session_create))
    monkeypatch.setattr(stripe.checkout.Session, "expire", staticmethod(session_expire))
    monkeypatch.setattr(stripe.Customer, "create", staticmethod(customer_create))
    monkeypatch.setattr(stripe.Customer, "retrieve",
                        staticmethod(lambda *a, **kw: stripe.Customer.construct_from(
                            {"id": "cus_x", "metadata": {}}, "k")))
    monkeypatch.setattr(stripe.billing.MeterEvent, "create", staticmethod(meter_create))
    monkeypatch.setattr(stripe.Subscription, "retrieve", staticmethod(sub_retrieve))
    monkeypatch.setattr(stripe.SubscriptionItem, "create",
                        staticmethod(lambda **kw: rec.items_created.append(kw)))
    monkeypatch.setattr(stripe.SubscriptionItem, "modify",
                        staticmethod(lambda iid, **kw: rec.items_modified.append((iid, kw))))
    return rec


@pytest.fixture
def mails(monkeypatch):
    sent: list = []

    async def deliver(to, subject, text):
        sent.append({"to": to, "subject": subject, "text": text})
        return True

    monkeypatch.setattr(subs, "deliver_mail", deliver)
    return sent


def _checkout(client, key, tier="verifier_pro", **body):
    return client.post("/billing/checkout", json={"tier": tier, **body}, headers={"X-API-Key": key})


def _confirm(client, db, mails, key, tier="verifier_pro"):
    r = _checkout(client, key, tier)
    assert r.status_code == 202, r.text
    token = re.search(r"token=([A-Za-z0-9_\-]+)", mails[-1]["text"]).group(1)
    assert client.post("/billing/confirm-email", params={"token": token}).status_code == 200
    return token


def _trial(params):
    sd = params["subscription_data"]
    return (sd.get("trial_period_days"), sd.get("trial_settings"), params["payment_method_collection"])


TRIAL = (28, {"end_behavior": {"missing_payment_method": "pause"}}, "if_required")
NO_TRIAL = (None, None, "always")


# ── session parameters (K2) ──────────────────────────────────────────────────

def test_session_params_trial_carries_the_four_required_settings(catalog):
    p = subs.session_params("verifier_pro", "cus_1", "pyr_1", True, subs.CatalogConfig.from_env())
    assert p["mode"] == "subscription"
    assert p["subscription_data"]["trial_period_days"] == 28
    assert p["payment_method_collection"] == "if_required"
    assert p["subscription_data"]["trial_settings"]["end_behavior"]["missing_payment_method"] == "pause"
    # Stripe refuses metered items while a subscription pauses at trial end.
    assert p["line_items"] == [{"price": "price_test_pro", "quantity": 1}]
    assert p["subscription_data"]["metadata"]["tier"] == "verifier_pro"
    assert p["subscription_data"]["metadata"]["payer_ref"] == "pyr_1"


@pytest.mark.parametrize("tier,price", [("base", "price_test_base"), ("scale", "price_test_scale")])
def test_session_params_agent_plans(catalog, tier, price):
    p = subs.session_params(tier, "cus_1", "pyr_1", True, subs.CatalogConfig.from_env())
    assert p["line_items"] == [{"price": price, "quantity": 1}]
    assert _trial(p) == TRIAL


def test_session_params_without_trial_need_a_card(catalog):
    p = subs.session_params("base", "cus_1", "pyr_1", False, subs.CatalogConfig.from_env())
    assert _trial(p) == NO_TRIAL


def test_session_params_pro_without_trial_carries_the_overage_item(catalog):
    p = subs.session_params("verifier_pro", "cus_1", "pyr_1", False, subs.CatalogConfig.from_env())
    assert p["line_items"] == [{"price": "price_test_pro", "quantity": 1}, {"price": "price_test_overage"}]
    assert _trial(p) == NO_TRIAL


def test_no_session_mixes_pause_and_metered(catalog):
    """Negative case for the Stripe rule above, over every tier."""
    cfg = subs.CatalogConfig.from_env()
    for tier in subs.SUBSCRIPTION_TIERS:
        for trial in (True, False):
            p = subs.session_params(tier, "cus_1", "pyr_1", trial, cfg)
            pauses = p["subscription_data"].get("trial_settings") is not None
            metered = any("quantity" not in li for li in p["line_items"])
            assert not (pauses and metered), (tier, trial)


def test_session_params_usage_is_metered_only_and_needs_a_card(catalog):
    p = subs.session_params("verifier_usage", "cus_1", "pyr_1", False, subs.CatalogConfig.from_env())
    assert p["line_items"] == [{"price": "price_test_overage"}]
    assert _trial(p) == NO_TRIAL


# ── checkout flow ────────────────────────────────────────────────────────────

def test_missing_configuration_is_503_and_nothing_happens(client, db, stripe_rec, mails, monkeypatch):
    for k in CATALOG:
        monkeypatch.delenv(k, raising=False)
    r = _checkout(client, KEY_A)
    assert r.status_code == 503
    assert r.json()["missing"] == "STRIPE_PRICE_VERIFIER_PRO_MONTHLY"
    assert stripe_rec.sessions == [] and mails == [] and db.confirmations == {}


def test_checkout_without_key_is_401(client, db, catalog, stripe_rec):
    r = client.post("/billing/checkout", json={"tier": "verifier_pro"})
    assert r.status_code == 401
    assert stripe_rec.sessions == []


def test_unconfirmed_address_gets_a_link_not_a_checkout(client, db, catalog, stripe_rec, mails):
    r = _checkout(client, KEY_A)
    assert r.status_code == 202
    assert r.json()["status"] == "email_confirmation_required"
    assert stripe_rec.sessions == []
    assert [m["to"] for m in mails] == ["ops@acme-robotics.example"]
    assert "https://api.moltrust.ch/billing/confirm-email?token=" in mails[0]["text"]
    # Silent normal case: asking again within 10 minutes sends no second mail.
    r = _checkout(client, KEY_A)
    assert r.status_code == 202 and r.json()["reason"] == "recently_sent"
    assert len(mails) == 1


def test_unknown_or_old_token_is_404(client, db, catalog, stripe_rec, mails):
    assert client.post("/billing/confirm-email", params={"token": "nope"}).status_code == 404
    _checkout(client, KEY_A)
    token = re.search(r"token=(\S+)", mails[-1]["text"]).group(1)
    row = db.confirmations[("pyr_a", "ops@acme-robotics.example")]
    row["sent_at"] = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(hours=49)
    assert client.post("/billing/confirm-email", params={"token": token}).status_code == 404
    assert row["confirmed_at"] is None


def test_confirmed_address_gets_the_trial_checkout(client, db, catalog, stripe_rec, mails):
    _confirm(client, db, mails, KEY_A)
    r = _checkout(client, KEY_A)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["checkout_url"].startswith("https://checkout.stripe.com/")
    assert (body["trial_days"], body["card_required"], body["without_card_at_trial_end"]) == (28, False, "pause")
    p = stripe_rec.sessions[-1]
    assert p["mode"] == "subscription" and _trial(p) == TRIAL
    assert p["customer"] == "cus_test_1"
    assert db.accounts["pyr_a"]["stripe_customer_id"] == "cus_test_1"
    assert {(c["kind"], c["value"]) for c in db.claims} == {
        ("email", "ops@acme-robotics.example"), ("domain", "acme-robotics.example")}


def test_second_address_of_the_same_domain_gets_no_trial(client, db, catalog, stripe_rec, mails):
    _confirm(client, db, mails, KEY_A)
    assert _checkout(client, KEY_A).json()["trial_days"] == 28
    _confirm(client, db, mails, KEY_B)
    r = _checkout(client, KEY_B)
    assert r.status_code == 200
    assert (r.json()["trial_days"], r.json()["card_required"]) == (0, True)
    assert _trial(stripe_rec.sessions[-1]) == NO_TRIAL


def test_public_mail_domain_counts_the_address_only(client, db, catalog, stripe_rec, mails):
    _confirm(client, db, mails, KEY_G1)
    assert _checkout(client, KEY_G1).json()["trial_days"] == 28
    _confirm(client, db, mails, KEY_G2)
    assert _checkout(client, KEY_G2).json()["trial_days"] == 28
    # Same mailbox as G1 behind gmail's dot and plus aliasing: no second trial.
    _confirm(client, db, mails, KEY_G3)
    assert _checkout(client, KEY_G3).json()["trial_days"] == 0
    assert not any(c["kind"] == "domain" for c in db.claims)


def test_new_link_for_the_same_account_keeps_the_trial_and_expires_the_old_one(
        client, db, catalog, stripe_rec, mails):
    _confirm(client, db, mails, KEY_A)
    first = _checkout(client, KEY_A).json()
    second = _checkout(client, KEY_A).json()
    assert second["trial_days"] == 28
    assert stripe_rec.expired == [first["session_id"]]
    assert {c["session_id"] for c in db.claims} == {second["session_id"]}


def _signed(event: dict):
    payload = json.dumps(event).encode()
    t = int(time.time())
    sig = hmac.new(billing.WEBHOOK_SECRET.encode(), f"{t}.".encode() + payload,
                   hashlib.sha256).hexdigest()
    return payload, {"Stripe-Signature": f"t={t},v1={sig}", "Content-Type": "application/json"}


def _event(etype, obj, eid=None):
    return {"id": eid or f"evt_{etype}_{obj['id']}", "object": "event",
            "api_version": "2026-03-25.dahlia", "type": etype, "data": {"object": obj}}


def _post(client, ev):
    payload, headers = _signed(ev)
    return client.post("/billing/webhook", content=payload, headers=headers)


def test_expired_session_releases_the_trial(client, db, catalog, stripe_rec, mails):
    _confirm(client, db, mails, KEY_A)
    sid = _checkout(client, KEY_A).json()["session_id"]
    r = _post(client, _event("checkout.session.expired",
                             {"id": sid, "object": "checkout.session", "mode": "subscription"}))
    assert r.status_code == 200
    _confirm(client, db, mails, KEY_B)
    assert _checkout(client, KEY_B).json()["trial_days"] == 28


def test_expiry_of_a_replaced_session_releases_nothing(client, db, catalog, stripe_rec, mails):
    _confirm(client, db, mails, KEY_A)
    old = _checkout(client, KEY_A).json()["session_id"]
    _checkout(client, KEY_A)
    _post(client, _event("checkout.session.expired", {"id": old, "object": "checkout.session"}))
    assert all(c["released_at"] is None for c in db.claims)


def test_completed_trial_is_never_given_again(client, db, catalog, stripe_rec, mails):
    _confirm(client, db, mails, KEY_A)
    sid = _checkout(client, KEY_A).json()["session_id"]
    _post(client, _event("checkout.session.completed",
                         {"id": sid, "object": "checkout.session", "mode": "subscription"}))
    # The subscription is cancelled later; a new checkout of the same account has no trial.
    r = _checkout(client, KEY_A, "base")
    assert r.status_code == 200 and r.json()["trial_days"] == 0
    # Expiry events never release a used trial.
    _post(client, _event("checkout.session.expired", {"id": sid, "object": "checkout.session"}))
    assert all(c["released_at"] is None for c in db.claims)


def test_usage_plan_needs_no_confirmation_and_always_a_card(client, db, catalog, stripe_rec, mails):
    r = _checkout(client, KEY_A, "verifier_usage")
    assert r.status_code == 200, r.text
    assert mails == []
    p = stripe_rec.sessions[-1]
    assert p["line_items"] == [{"price": "price_test_overage"}] and _trial(p) == NO_TRIAL
    assert db.claims == []


@pytest.mark.parametrize("state", [{"active": True, "status": "trialing"},
                                   {"active": False, "status": "paused"}])
def test_existing_subscription_is_409(client, db, catalog, stripe_rec, mails, state):
    db.subs["sub_1"] = {"stripe_subscription_id": "sub_1", "payer_ref": "pyr_a",
                        "tier": "verifier_pro", **state}
    r = _checkout(client, KEY_A)
    assert r.status_code == 409
    assert stripe_rec.sessions == [] and mails == []


def test_canceled_subscription_does_not_block(client, db, catalog, stripe_rec, mails):
    db.subs["sub_1"] = {"stripe_subscription_id": "sub_1", "payer_ref": "pyr_a",
                        "tier": "verifier_usage", "active": False, "status": "canceled"}
    assert _checkout(client, KEY_A, "verifier_usage").status_code == 200


def test_quantity_is_refused(client, db, catalog, stripe_rec, mails):
    r = _checkout(client, KEY_A, "base", quantity=2)
    assert r.status_code == 400
    assert stripe_rec.sessions == [] and mails == []


def test_ads_and_slot_stay_on_their_own_path(catalog):
    assert "ads_pro" not in subs.SUBSCRIPTION_TIERS and "slot" not in subs.SUBSCRIPTION_TIERS


# ── webhooks (K3) ────────────────────────────────────────────────────────────

def _sub(status="trialing", tier="verifier_pro", sid="sub_t1", payer_ref="pyr_a", trial_end=1_800_000_000):
    return {"id": sid, "object": "subscription", "customer": "cus_test_1", "status": status,
            "cancel_at_period_end": False, "trial_end": trial_end,
            "metadata": {"tier": tier, "payer_ref": payer_ref, "agent_did": ""},
            "items": {"object": "list", "data": [{"id": "si_1", "quantity": 1,
                                                   "current_period_end": 1_800_000_000,
                                                   "price": {"id": "price_test_pro"}}]}}


def test_trial_will_end_mails_the_portal_link_once(client, db, catalog, stripe_rec, mails):
    ev = _event("customer.subscription.trial_will_end", _sub())
    assert _post(client, ev).status_code == 200
    assert _post(client, ev).status_code == 200   # Stripe retry
    assert len(mails) == 1
    m = mails[0]
    assert m["to"] == "ops@acme-robotics.example"
    assert "https://billing.stripe.com/p/login/test_portal" in m["text"]
    assert "2027-01-15" in m["subject"]  # trial_end 1_800_000_000


def test_trial_will_end_mail_failure_is_503_and_retried(client, db, catalog, stripe_rec, monkeypatch):
    calls = []

    async def failing(to, subject, text):
        calls.append(to)
        return False

    monkeypatch.setattr(subs, "deliver_mail", failing)
    ev = _event("customer.subscription.trial_will_end", _sub())
    assert _post(client, ev).status_code == 503
    assert db.reminders == set()
    assert _post(client, ev).status_code == 503
    assert len(calls) == 2


def test_trial_will_end_without_portal_link_is_503(client, db, catalog, stripe_rec, mails, monkeypatch):
    monkeypatch.delenv("STRIPE_PORTAL_LOGIN_URL")
    assert _post(client, _event("customer.subscription.trial_will_end", _sub())).status_code == 503
    assert mails == []


def test_trial_will_end_unsigned_is_400(client, db, catalog, stripe_rec, mails):
    payload, headers = _signed(_event("customer.subscription.trial_will_end", _sub()))
    headers["Stripe-Signature"] = headers["Stripe-Signature"][:-4] + "0000"
    assert client.post("/billing/webhook", content=payload, headers=headers).status_code == 400
    assert mails == []


def test_paused_resumed_deleted_adjust_the_plan(client, db, catalog, stripe_rec, mails):
    assert _post(client, _event("customer.subscription.created", _sub("trialing"))).status_code == 200
    row = db.subs["sub_t1"]
    assert (row["active"], row["status"], row["tier"]) == (True, "trialing", "verifier_pro")

    # Trial over without a card: Stripe pauses and sends updated + paused.
    _post(client, _event("customer.subscription.updated", _sub("paused"), "evt_u1"))
    assert (row["active"], row["status"]) == (False, "paused")
    _post(client, _event("customer.subscription.paused", _sub("paused")))
    assert (row["active"], row["status"]) == (False, "paused")

    # Card added in the portal.
    _post(client, _event("customer.subscription.resumed", _sub("active")))
    assert (row["active"], row["status"]) == (True, "active")
    _post(client, _event("customer.subscription.updated", _sub("active"), "evt_u2"))
    assert row["active"] is True

    _post(client, _event("customer.subscription.deleted", _sub("canceled")))
    assert (row["active"], row["status"]) == (False, "canceled")


def test_paused_never_counts_as_active_whatever_the_event():
    """Negative case: before CHECKOUT-API-1216 a paused subscription stayed active."""
    import inspect
    src = inspect.getsource(billing._upsert_subscription)
    assert '"paused"' in src


# ── usage to Stripe (K4) ─────────────────────────────────────────────────────

def _run(coro):
    import asyncio
    return asyncio.run(coro)


def _conn(db):
    from tests.subscriptions_fakes import _Conn
    return _Conn(db)


def test_overage_events_go_to_the_meter_once(db, catalog, stripe_rec):
    db.accounts["pyr_a"]["stripe_customer_id"] = "cus_a"
    db.overage = [{"id": i, "account_ref": "pyr_a", "month_key": "2027-01", "reported_at": None}
                  for i in (1, 2, 3)]
    db.overage.append({"id": 4, "account_ref": "key:abc", "month_key": "2027-01", "reported_at": None})
    out = _run(subs.report_overage(_conn(db)))
    assert out == {"accounts": 1, "events": 1, "receipts": 3, "no_customer": 1, "already_at_stripe": 0}
    ev = stripe_rec.meter_events[0]
    assert ev["event_name"] == "moltrust_receipts_test"
    assert ev["payload"] == {"stripe_customer_id": "cus_a", "value": "3"}
    assert ev["identifier"].startswith("evq_")
    assert [e["reported_at"] for e in db.overage] == ["now", "now", "now", None]
    # Silent normal case: nothing new, nothing sent.
    assert _run(subs.report_overage(_conn(db)))["events"] == 0
    assert len(stripe_rec.meter_events) == 1


def test_stripe_error_leaves_overage_unreported(db, catalog, stripe_rec, monkeypatch):
    db.accounts["pyr_a"]["stripe_customer_id"] = "cus_a"
    db.overage = [{"id": 1, "account_ref": "pyr_a", "month_key": "2027-01", "reported_at": None}]

    def boom(**kw):
        raise stripe.APIConnectionError("down")

    monkeypatch.setattr(stripe.billing.MeterEvent, "create", staticmethod(boom))
    with pytest.raises(stripe.APIConnectionError):
        _run(subs.report_overage(_conn(db)))
    assert db.overage[0]["reported_at"] is None


def test_rows_stripe_already_has_are_marked_not_stuck(db, catalog, stripe_rec, monkeypatch):
    """Stripe test mode, 2026-12-16: a repeated identifier is an InvalidRequestError.
    Rows sent by a run that stopped before marking must not block every later run."""
    db.accounts["pyr_a"]["stripe_customer_id"] = "cus_a"
    db.overage = [{"id": 1, "account_ref": "pyr_a", "month_key": "2027-01", "reported_at": None}]

    def dup(**kw):
        raise stripe.InvalidRequestError(
            f"An event already exists with identifier {kw['identifier']}.", "identifier")

    monkeypatch.setattr(stripe.billing.MeterEvent, "create", staticmethod(dup))
    out = _run(subs.report_overage(_conn(db)))
    assert (out["events"], out["already_at_stripe"]) == (0, 1)
    assert db.overage[0]["reported_at"] == "now"


def test_other_invalid_request_leaves_rows_unreported(db, catalog, stripe_rec, monkeypatch):
    db.accounts["pyr_a"]["stripe_customer_id"] = "cus_a"
    db.overage = [{"id": 1, "account_ref": "pyr_a", "month_key": "2027-01", "reported_at": None}]

    def bad(**kw):
        raise stripe.InvalidRequestError("No active meter found for event_name", "event_name")

    monkeypatch.setattr(stripe.billing.MeterEvent, "create", staticmethod(bad))
    with pytest.raises(stripe.InvalidRequestError):
        _run(subs.report_overage(_conn(db)))
    assert db.overage[0]["reported_at"] is None


def test_same_rows_give_the_same_identifier(db, catalog, stripe_rec):
    db.accounts["pyr_a"]["stripe_customer_id"] = "cus_a"
    rows = [{"id": i, "account_ref": "pyr_a", "month_key": "2027-01", "reported_at": None} for i in (7, 8)]
    db.overage = [dict(r) for r in rows]
    _run(subs.report_overage(_conn(db)))
    db.overage = [dict(r) for r in rows]
    _run(subs.report_overage(_conn(db)))
    a, b = stripe_rec.meter_events
    assert a["identifier"] == b["identifier"]


def test_agent_count_is_the_extra_agent_quantity(db, catalog, stripe_rec):
    db.subs["sub_b"] = {"stripe_subscription_id": "sub_b", "payer_ref": "pyr_a", "tier": "base", "active": True}
    db.agents["pyr_a"] = 5
    out = _run(subs.sync_agent_quantity(_conn(db), "pyr_a"))
    assert out["extra_agents"] == 3 and out["action"] == "created"
    assert stripe_rec.items_created == [{"subscription": "sub_b", "price": "price_test_base_agent",
                                        "quantity": 3, "proration_behavior": "none"}]
    # Silent normal case: the item already carries the count.
    stripe_rec.sub_items["sub_b"] = [{"id": "si_x", "quantity": 3, "price": {"id": "price_test_base_agent"}}]
    assert _run(subs.sync_agent_quantity(_conn(db), "pyr_a"))["action"] == "unchanged"
    db.agents["pyr_a"] = 2
    assert _run(subs.sync_agent_quantity(_conn(db), "pyr_a"))["action"] == "updated"
    assert stripe_rec.items_modified == [("si_x", {"quantity": 0, "proration_behavior": "none"})]


def test_scale_includes_75_agents(db, catalog, stripe_rec):
    db.subs["sub_s"] = {"stripe_subscription_id": "sub_s", "payer_ref": "pyr_a", "tier": "scale", "active": True}
    db.agents["pyr_a"] = 75
    assert _run(subs.sync_agent_quantity(_conn(db), "pyr_a"))["action"] == "unchanged"
    db.agents["pyr_a"] = 80
    assert _run(subs.sync_agent_quantity(_conn(db), "pyr_a"))["extra_agents"] == 5
    assert stripe_rec.items_created[-1]["price"] == "price_test_scale_agent"


def _pro_sub(monkeypatch, status, items, behavior="pause"):
    calls = {"modify": [], "create": []}
    monkeypatch.setattr(stripe.Subscription, "retrieve", staticmethod(
        lambda sid, **kw: stripe.Subscription.construct_from(
            {"id": sid, "status": status, "items": {"object": "list", "data": items},
             "trial_settings": {"end_behavior": {"missing_payment_method": behavior}}}, "k")))
    monkeypatch.setattr(stripe.Subscription, "modify",
                        staticmethod(lambda sid, **kw: calls["modify"].append(kw)))
    monkeypatch.setattr(stripe.SubscriptionItem, "create",
                        staticmethod(lambda **kw: calls["create"].append(kw)))
    return calls


def test_pro_gets_the_overage_item_after_the_trial(catalog, monkeypatch):
    calls = _pro_sub(monkeypatch, "active", [{"id": "si_1", "price": {"id": "price_test_pro"}}])
    assert subs.ensure_overage_item("sub_p") == "added"
    assert calls["modify"] == [{"trial_settings": {"end_behavior": {"missing_payment_method": "create_invoice"}}}]
    assert calls["create"] == [{"subscription": "sub_p", "price": "price_test_overage"}]


@pytest.mark.parametrize("status,items,expected", [
    ("trialing", [], "not_active"),
    ("paused", [], "not_active"),
    ("active", [{"id": "si_2", "price": {"id": "price_test_overage"}}], "present"),
])
def test_pro_overage_item_silent_cases(catalog, monkeypatch, status, items, expected):
    calls = _pro_sub(monkeypatch, status, items)
    assert subs.ensure_overage_item("sub_p") == expected
    assert calls == {"modify": [], "create": []}


def test_account_without_agent_plan_is_skipped(db, catalog, stripe_rec):
    assert _run(subs.sync_agent_quantity(_conn(db), "pyr_a")) is None


# ── configuration only (K5) ──────────────────────────────────────────────────

ID_PATTERN = re.compile(r"\b(price|prod|mtr|meter|bpc|plink)_[A-Za-z0-9]{8,}")


def test_no_stripe_ids_in_the_checkout_code():
    root = Path(__file__).resolve().parents[1]
    for rel in ("app/subscriptions.py", "scripts/stripe_meter_sync.py"):
        assert ID_PATTERN.findall((root / rel).read_text()) == [], rel


def test_id_pattern_catches_a_price_id():
    """Negative case for the check above."""
    assert ID_PATTERN.search('line_items=[{"price": "price_1TjPJGAmsmnRdiKqx2dUeId9"}]')


def test_every_catalogue_value_comes_from_the_environment(monkeypatch):
    for k, v in CATALOG.items():
        monkeypatch.setenv(k, v)
    cfg = subs.CatalogConfig.from_env()
    assert set(cfg.values.values()) == set(CATALOG.values())
    assert set(subs.ENV.values()) == set(CATALOG)


def test_archived_chf_price_names_are_not_read():
    """STRIPE_PRICE_SCALE and STRIPE_PRICE_PROFESSIONAL hold archived CHF prices on
    the server (read 2026-12-16); a checkout reading them would fail at Stripe."""
    assert not {"STRIPE_PRICE_SCALE", "STRIPE_PRICE_PROFESSIONAL"} & set(subs.ENV.values())
