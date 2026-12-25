#!/usr/bin/env python3
"""Run the CHECKOUT-API-1216 path against Stripe's TEST mode and report what Stripe did.

Refuses any key that is not a test-mode key (sk_test_ / rk_test_). Creates its own
test-mode catalogue (products, prices, a meter, a portal configuration), drives the
real app through FastAPI's TestClient with in-memory tables (tests/subscriptions_fakes.py),
and replays the events Stripe generated back into POST /billing/webhook, signed.

Parts:
  checkout   POST /billing/checkout for verifier_pro (trial), a second address of
             the same domain (no trial) and verifier_usage; the sessions as Stripe
             stores them.
  lifecycle  a test clock runs a 28-day trial without a card: created,
             trial_will_end, paused; then a card and resume; then cancel. Every
             event Stripe sent for that subscription goes through the webhook.
  cli        events made by `stripe trigger` (Stripe CLI) since --cli-since, replayed
             the same way. Optional.
  meter      three overage rows to the meter, read back from Stripe's event summary.
  agents     five agents on Base: the extra-agent item carries quantity 3.

Prints a JSON report without key material and without customer data (the only
mail address is a synthetic one at example.com, and it is not printed).

  STRIPE_SECRET_KEY_TEST=sk_test_... python -m scripts.stripe_testmode_proof \
      [--out report.json] [--cli-since UNIX_TS] [--parts checkout,lifecycle,meter,agents]
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time

PROOF_DOMAIN = "proof-acme.example.com"
REDACT_KEYS = {"email", "customer_email", "customer_details", "name", "phone", "address",
               "shipping", "shipping_details", "client_secret", "url"}


def redact(obj):
    if isinstance(obj, dict):
        return {k: ("<redacted>" if k in REDACT_KEYS and v else redact(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    return obj


def _env_for_app(key: str, whsec: str) -> None:
    os.environ["STRIPE_SECRET_KEY"] = key
    os.environ["STRIPE_WEBHOOK_SECRET"] = whsec
    for k, v in {"MOLTRUST_API_KEYS": "mt_proof_placeholder_key", "NONCE_SECRET": "proof-nonce",
                 "MOLTSTACK_DB_PW": "proof", "BASESCAN_WEBHOOK_SECRET": "proof",
                 "MOLTRUST_ADMIN_USERS": "proof:admin:$2b$12$proofplaceholderhashthatnevermatchesanything.proofhash",
                 "MOLTRUST_ENV": "ci", "MOLTRUST_NOTIFY": "off", "SMTP_PASS": "proof"}.items():
        os.environ.setdefault(k, v)


# ── catalogue in test mode ───────────────────────────────────────────────────

def ensure_catalogue(stripe) -> dict:
    event_name = "moltrust_receipts_proof"
    meter = next((m for m in stripe.billing.Meter.list(limit=100).auto_paging_iter()
                  if m.event_name == event_name and m.status == "active"), None)
    if meter is None:
        meter = stripe.billing.Meter.create(
            display_name="MolTrust receipts over quota (proof)", event_name=event_name,
            default_aggregation={"formula": "sum"},
            customer_mapping={"type": "by_id", "event_payload_key": "stripe_customer_id"},
            value_settings={"event_payload_key": "value"})

    def price(lookup, product_name, **kw):
        found = stripe.Price.list(lookup_keys=[lookup], active=True, limit=1).data
        if found:
            return found[0].id
        prod = stripe.Product.create(name=product_name, metadata={"proof": "checkout-api-1216"})
        return stripe.Price.create(product=prod.id, currency="usd", lookup_key=lookup, **kw).id

    monthly = {"interval": "month"}
    env = {
        "STRIPE_PRICE_BASE_MONTHLY": price("proof_base", "MolTrust Base (proof)", unit_amount=1900, recurring=monthly),
        "STRIPE_PRICE_SCALE_MONTHLY": price("proof_scale", "MolTrust Scale (proof)", unit_amount=29900, recurring=monthly),
        "STRIPE_PRICE_VERIFIER_PRO_MONTHLY": price("proof_verifier_pro", "MolTrust Verifier Pro (proof)",
                                           unit_amount=39900, recurring=monthly),
        # USD 1 per 10,000 receipts = 0.01 cent per receipt.
        "STRIPE_PRICE_RECEIPT_OVERAGE": price("proof_receipt_overage", "MolTrust receipts over quota (proof)",
                                              unit_amount_decimal="0.01",
                                              recurring={"interval": "month", "usage_type": "metered",
                                                         "meter": meter.id}),
        "STRIPE_PRICE_BASE_EXTRA_AGENT": price("proof_base_extra_agent", "MolTrust Base extra agent (proof)",
                                               unit_amount=600, recurring=monthly),
        "STRIPE_PRICE_SCALE_OVERAGE_SLOT": price("proof_scale_extra_agent", "MolTrust Scale extra agent (proof)",
                                                unit_amount=350, recurring=monthly),
        "STRIPE_METER_EVENT_RECEIPTS": event_name,
    }
    portal = next((c for c in stripe.billing_portal.Configuration.list(limit=100).auto_paging_iter()
                   if (c.to_dict().get("metadata") or {}).get("proof") == "checkout-api-1216"
                   and c.active), None)
    if portal is None:
        portal = stripe.billing_portal.Configuration.create(
            business_profile={"headline": "MolTrust (test mode)"},
            features={"payment_method_update": {"enabled": True},
                      "invoice_history": {"enabled": True},
                      "subscription_cancel": {"enabled": True, "mode": "at_period_end"}},
            login_page={"enabled": True}, metadata={"proof": "checkout-api-1216"})
    env["STRIPE_PORTAL_LOGIN_URL"] = portal.login_page.url
    for k, v in env.items():
        os.environ[k] = v
    return {"meter": meter.id, "env_names": sorted(env), "portal_configuration": portal.id,
            "portal_login_page": bool(portal.login_page.url)}


# ── app harness ──────────────────────────────────────────────────────────────

class Harness:
    def __init__(self, whsec: str):
        import app.main as main
        from app import subscriptions as subs
        from fastapi.testclient import TestClient
        from tests.subscriptions_fakes import SubsDB
        self.main, self.subs, self.whsec = main, subs, whsec
        self.db = SubsDB()
        self.mails: list = []
        self.sent_params: list = []

        async def capture(to, subject, text):
            self.mails.append({"to_domain": to.rsplit("@", 1)[-1], "subject": subject, "text": text})
            return True

        subs.deliver_mail = capture
        main.db_pool = self.db.pool()
        self.client = TestClient(main.app, raise_server_exceptions=False)

    def key(self, payer_ref: str, local: str) -> str:
        k = "mt_proof_" + secrets.token_hex(12)
        self.db.add_key(k, payer_ref=payer_ref, email=f"{local}@{PROOF_DOMAIN}")
        self.main.API_KEYS.add(k)
        return k

    def sign(self, payload: bytes, secret: str = None):
        t = int(time.time())
        sig = hmac.new((secret or self.whsec).encode(), f"{t}.".encode() + payload, hashlib.sha256).hexdigest()
        return {"Stripe-Signature": f"t={t},v1={sig}", "Content-Type": "application/json"}

    def replay(self, event: dict) -> dict:
        payload = json.dumps(event, default=str).encode()
        r = self.client.post("/billing/webhook", content=payload, headers=self.sign(payload))
        obj = event["data"]["object"]
        row = self.db.subs.get(obj.get("id")) or {}
        return {"event": event["id"], "type": event["type"], "http": r.status_code,
                "account_plan_active": row.get("active"), "stripe_status": row.get("status"),
                "mails_so_far": len(self.mails)}


# ── parts ────────────────────────────────────────────────────────────────────

def part_checkout(stripe, h: Harness) -> dict:
    real_create = stripe.checkout.Session.create

    def spy(**kw):
        h.sent_params.append({k: kw[k] for k in ("mode", "payment_method_collection", "subscription_data",
                                                 "line_items", "currency")})
        return real_create(**kw)

    stripe.checkout.Session.create = spy
    out = {}
    try:
        k1 = h.key("pyr_proof_1", "ops")
        r = h.client.post("/billing/checkout", json={"tier": "verifier_pro"}, headers={"X-API-Key": k1})
        out["first_call"] = {"http": r.status_code, "status": r.json().get("status")}
        token = re.search(r"token=([A-Za-z0-9_\-]+)", h.mails[-1]["text"]).group(1)
        out["confirm"] = h.client.post("/billing/confirm-email", params={"token": token}).status_code
        sessions = []
        for label, key, tier in (("verifier_pro, confirmed address", k1, "verifier_pro"),):
            sessions.append((label, key, tier))
        k2 = h.key("pyr_proof_2", "dev")
        h.client.post("/billing/checkout", json={"tier": "verifier_pro"}, headers={"X-API-Key": k2})
        t2 = re.search(r"token=([A-Za-z0-9_\-]+)", h.mails[-1]["text"]).group(1)
        h.client.post("/billing/confirm-email", params={"token": t2})
        sessions.append(("verifier_pro, second address of the same domain", k2, "verifier_pro"))
        k3 = h.key("pyr_proof_3", "usage")
        sessions.append(("verifier_usage", k3, "verifier_usage"))
        out["sessions"] = []
        for label, key, tier in sessions:
            r = h.client.post("/billing/checkout", json={"tier": tier}, headers={"X-API-Key": key})
            body = r.json()
            entry = {"case": label, "http": r.status_code,
                     "answer": {k: body.get(k) for k in ("tier", "trial_days", "card_required",
                                                         "without_card_at_trial_end")}}
            if r.status_code == 200:
                s = stripe.checkout.Session.retrieve(body["session_id"], expand=["line_items"]).to_dict()
                entry["sent_to_stripe"] = h.sent_params[-1]
                entry["session"] = redact({k: s.get(k) for k in (
                    "id", "object", "mode", "status", "payment_status", "payment_method_collection",
                    "currency", "livemode", "expires_at", "metadata")})
                entry["session"]["line_items"] = [
                    {"price": li["price"]["id"], "quantity": li.get("quantity")}
                    for li in (s.get("line_items") or {}).get("data", [])]
                entry["session"]["url_host"] = (s.get("url") or "").split("/")[2] if s.get("url") else None
                stripe.checkout.Session.expire(s["id"])
            out["sessions"].append(entry)
    finally:
        stripe.checkout.Session.create = real_create
    return out


def _wait_clock(stripe, clock_id, timeout=180):
    end = time.time() + timeout
    while time.time() < end:
        c = stripe.test_helpers.TestClock.retrieve(clock_id)
        if c.status == "ready":
            return
        time.sleep(3)
    raise RuntimeError("test clock not ready in time")


def _events_for(stripe, object_id, types, since):
    found = []
    for ev in stripe.Event.list(limit=100, created={"gte": since - 60}).auto_paging_iter():
        d = ev.to_dict()
        if d["type"] in types and d["data"]["object"].get("id") == object_id:
            found.append(d)
        if len(found) > 50:
            break
    return sorted(found, key=lambda e: (e["created"], e["id"]))


def part_lifecycle(stripe, h: Harness) -> dict:
    from app import subscriptions as subs
    from app.subscriptions import CatalogConfig
    started = int(time.time())
    clock = stripe.test_helpers.TestClock.create(frozen_time=started, name="checkout-api-1216 proof")
    out = {"test_clock": clock.id}
    try:
        cus = stripe.Customer.create(test_clock=clock.id, email=f"lifecycle@{PROOF_DOMAIN}",
                                     metadata={"payer_ref": "pyr_proof_1"})
        h.db.accounts.setdefault("pyr_proof_1", {"stripe_customer_id": cus.id,
                                                 "email": f"ops@{PROOF_DOMAIN}"})
        p = subs.session_params("verifier_pro", cus.id, "pyr_proof_1", True, CatalogConfig.from_env())
        sd = p["subscription_data"]
        sub = stripe.Subscription.create(
            customer=cus.id, items=[{k: v for k, v in li.items()} for li in p["line_items"]],
            trial_period_days=sd["trial_period_days"], trial_settings=sd["trial_settings"],
            payment_settings={"save_default_payment_method": "on_subscription"},
            metadata=sd["metadata"])
        out["subscription_created"] = {"status": sub.status,
                                       "trial_settings": sub.to_dict().get("trial_settings")}
        day = 86400
        stripe.test_helpers.TestClock.advance(clock.id, frozen_time=started + 26 * day)
        _wait_clock(stripe, clock.id)
        stripe.test_helpers.TestClock.advance(clock.id, frozen_time=started + 29 * day)
        _wait_clock(stripe, clock.id)
        out["after_trial_without_card"] = stripe.Subscription.retrieve(sub.id).status
        pm = stripe.PaymentMethod.attach("pm_card_visa", customer=cus.id)
        stripe.Customer.modify(cus.id, invoice_settings={"default_payment_method": pm.id})
        resumed = stripe.Subscription.resume(sub.id, billing_cycle_anchor="now").to_dict()
        # Stripe: the invoice of a resume must be paid before the subscription is active again.
        inv = resumed.get("latest_invoice")
        inv_id = inv.get("id") if isinstance(inv, dict) else inv
        if inv_id:
            invoice = stripe.Invoice.retrieve(inv_id)
            if invoice.status == "draft":
                invoice = stripe.Invoice.finalize_invoice(inv_id)
            if invoice.status == "open":
                stripe.Invoice.pay(inv_id, payment_method=pm.id)
            out["resume_invoice"] = stripe.Invoice.retrieve(inv_id).status
        stripe.test_helpers.TestClock.advance(clock.id, frozen_time=started + 29 * day + 7200)
        _wait_clock(stripe, clock.id)
        out["after_resume"] = stripe.Subscription.retrieve(sub.id).status
        out["overage_item_after_trial"] = subs.ensure_overage_item(sub.id)
        out["overage_item_again"] = subs.ensure_overage_item(sub.id)
        items = stripe.Subscription.retrieve(sub.id).to_dict()["items"]["data"]
        out["items_after"] = [{"metered": (i["price"].get("recurring") or {}).get("usage_type") == "metered",
                               "is_overage_price": i["price"]["id"] == os.environ["STRIPE_PRICE_RECEIPT_OVERAGE"]}
                              for i in items]
        stripe.Subscription.cancel(sub.id)
        time.sleep(5)
        types = {"customer.subscription.created", "customer.subscription.updated",
                 "customer.subscription.trial_will_end", "customer.subscription.paused",
                 "customer.subscription.resumed", "customer.subscription.deleted"}
        events = _events_for(stripe, sub.id, types, started)
        out["events"] = [h.replay(e) for e in events]
        out["reminder_mail"] = [{"to_domain": m["to_domain"], "subject": m["subject"],
                                 "portal_link_in_text": os.environ["STRIPE_PORTAL_LOGIN_URL"] in m["text"]}
                                for m in h.mails if m["subject"].startswith("Your MolTrust trial ends")]
        if events:
            payload = json.dumps(events[0], default=str).encode()
            bad = h.client.post("/billing/webhook", content=payload,
                                headers=h.sign(payload, secret="whsec_wrong_" + secrets.token_hex(8)))
            out["wrong_signature_http"] = bad.status_code
    finally:
        stripe.test_helpers.TestClock.delete(clock.id)
    return out


def part_cli(stripe, h: Harness, since: int) -> dict:
    types = ("customer.subscription.trial_will_end", "customer.subscription.paused",
             "customer.subscription.resumed", "customer.subscription.updated",
             "customer.subscription.deleted", "checkout.session.expired")
    out = []
    for ev in stripe.Event.list(limit=100, created={"gte": since}).auto_paging_iter():
        d = ev.to_dict()
        if d["type"] not in types:
            continue
        obj = d["data"]["object"]
        if d["type"].startswith("customer.subscription."):
            # `stripe trigger` fixtures carry no metadata; bind them to a proof account.
            obj.setdefault("metadata", {})
            obj["metadata"].setdefault("payer_ref", "pyr_proof_1")
            obj["metadata"].setdefault("tier", "verifier_pro")
        out.append(h.replay(d))
        if len(out) >= 30:
            break
    return {"since": since, "events": out}


def part_meter(stripe, h: Harness) -> dict:
    from app import subscriptions as subs
    from tests.subscriptions_fakes import _Conn
    cus = stripe.Customer.create(email=f"meter@{PROOF_DOMAIN}", metadata={"payer_ref": "pyr_proof_m"})
    pm = stripe.PaymentMethod.attach("pm_card_visa", customer=cus.id)
    stripe.Customer.modify(cus.id, invoice_settings={"default_payment_method": pm.id})
    p = subs.session_params("verifier_usage", cus.id, "pyr_proof_m", False, subs.CatalogConfig.from_env())
    sub = stripe.Subscription.create(customer=cus.id, items=p["line_items"],
                                     metadata=p["subscription_data"]["metadata"])
    h.db.accounts["pyr_proof_m"] = {"stripe_customer_id": cus.id, "email": None}
    # Row ids unique per run: the meter identifier is derived from them.
    base = int(time.time()) * 10
    h.db.overage += [{"id": base + i, "account_ref": "pyr_proof_m", "month_key": time.strftime("%Y-%m"),
                      "reported_at": None} for i in (1, 2, 3)]
    first = asyncio.run(subs.report_overage(_Conn(h.db)))
    again = asyncio.run(subs.report_overage(_Conn(h.db)))
    # A run that sent and stopped before marking: the same rows again.
    for e in h.db.overage:
        if e["account_ref"] == "pyr_proof_m":
            e["reported_at"] = None
    resent = asyncio.run(subs.report_overage(_Conn(h.db)))
    meter_id = next(m.id for m in stripe.billing.Meter.list(limit=100).auto_paging_iter()
                    if m.event_name == os.environ["STRIPE_METER_EVENT_RECEIPTS"])
    now = int(time.time())
    start, end = (now // 60 - 60) * 60, (now // 60 + 2) * 60
    total = None
    for _ in range(40):
        rows = stripe.billing.Meter.list_event_summaries(meter_id, customer=cus.id,
                                                         start_time=start, end_time=end).data
        total = sum(float(r.aggregated_value) for r in rows)
        if total >= 3:
            break
        time.sleep(15)
    out = {"subscription_status": sub.status, "first_run": first, "second_run": again,
           "same_rows_unmarked_again": resent,
           "meter_summary_value": total,
           "rows_marked_reported": sum(1 for e in h.db.overage if e["account_ref"] == "pyr_proof_m"
                                       and e["reported_at"] is not None)}
    stripe.Subscription.cancel(sub.id)
    return out


def part_agents(stripe, h: Harness) -> dict:
    from app import subscriptions as subs
    from tests.subscriptions_fakes import _Conn
    cus = stripe.Customer.create(email=f"agents@{PROOF_DOMAIN}", metadata={"payer_ref": "pyr_proof_a"})
    p = subs.session_params("base", cus.id, "pyr_proof_a", True, subs.CatalogConfig.from_env())
    sd = p["subscription_data"]
    sub = stripe.Subscription.create(customer=cus.id, items=p["line_items"],
                                     trial_period_days=sd["trial_period_days"],
                                     trial_settings=sd["trial_settings"], metadata=sd["metadata"])
    h.db.subs[sub.id] = {"stripe_subscription_id": sub.id, "payer_ref": "pyr_proof_a",
                         "tier": "base", "active": True}
    h.db.agents["pyr_proof_a"] = 5
    first = asyncio.run(subs.sync_agent_quantity(_Conn(h.db), "pyr_proof_a"))
    second = asyncio.run(subs.sync_agent_quantity(_Conn(h.db), "pyr_proof_a"))
    items = stripe.Subscription.retrieve(sub.id).to_dict()["items"]["data"]
    stripe.Subscription.cancel(sub.id)
    return {"first_run": first, "second_run": second,
            "stripe_items": [{"price_is_extra_agent": i["price"]["id"] == os.environ["STRIPE_PRICE_BASE_EXTRA_AGENT"],
                              "quantity": i["quantity"]} for i in items]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    ap.add_argument("--cli-since", type=int)
    ap.add_argument("--parts", default="checkout,lifecycle,meter,agents")
    a = ap.parse_args()
    key = os.environ.get("STRIPE_SECRET_KEY_TEST", "")
    if not key.startswith(("sk_test_", "rk_test_")):
        print("refused: STRIPE_SECRET_KEY_TEST is missing or not a test-mode key")
        return 2
    whsec = "whsec_proof_" + secrets.token_hex(16)
    _env_for_app(key, whsec)
    import stripe
    stripe.api_key = key
    report = {"mode": "test", "catalogue": ensure_catalogue(stripe)}
    h = Harness(whsec)
    parts = [p.strip() for p in a.parts.split(",") if p.strip()]
    if a.cli_since:
        parts.append("cli")
    failed = False
    for part in parts:
        try:
            if part == "cli":
                report["cli"] = part_cli(stripe, h, a.cli_since)
            else:
                report[part] = {"checkout": part_checkout, "lifecycle": part_lifecycle,
                                "meter": part_meter, "agents": part_agents}[part](stripe, h)
        except Exception as e:  # noqa: BLE001 - every part reports, a failure is named
            report[part] = {"error": f"{type(e).__name__}: {str(e)[:300]}"}
            failed = True
    text = json.dumps(report, indent=2, default=str)
    if key in text or whsec in text:
        print("refused: report would contain key material")
        return 3
    print(text)
    if a.out:
        with open(a.out, "w") as f:
            f.write(text)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
