"""Attack tests for POST /billing/portal and POST /billing/webhook
(claims C050, C051, C052).

Handlers alone, unchanged (tests/redteam/lab.py), mounted under the router
prefix /billing as app.main does. The Stripe API calls the handlers make
(portal session, Subscription.retrieve) are answered in-process; the webhook
signature is computed with the process's STRIPE_WEBHOOK_SECRET, as Stripe does.
"""
import hashlib
import hmac
import json
import time
import types
import uuid

import pytest

from tests.redteam import factory, factory_b2, lab


def _app(*names):
    import app.billing as billing
    return factory_b2.mounted(lab.isolated_app(*names, module=billing), "/billing")


def _sign(payload: bytes, secret: str | None = None, ts: int | None = None) -> str:
    import app.billing as billing
    ts = ts or int(time.time())
    secret = secret or billing.WEBHOOK_SECRET
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


async def _keyed_account(conn, customer_id):
    import app.accounts as accounts
    did = await factory.agent(conn)
    key = await factory.key_for(conn, did)
    payer = await accounts.create_account_for_key(conn, key, "rt@lab.invalid")
    await accounts.bind_stripe_customer(conn, payer, customer_id)
    return key


@pytest.mark.asyncio
async def test_c050_portal_only_for_the_keys_customer(pool, monkeypatch):
    """C050: no key, an unknown key and a valid key naming another account's customer_id get no portal; silence: the key's own customer gets one."""
    import app.billing as billing
    opened = []
    monkeypatch.setattr(billing.stripe.billing_portal.Session, "create",
                        lambda **kw: opened.append(kw["customer"]) or types.SimpleNamespace(url="https://portal.lab/" + kw["customer"]))
    mine, theirs = f"cus_rt{uuid.uuid4().hex[:10]}", f"cus_rt{uuid.uuid4().hex[:10]}"
    async with pool.acquire() as conn:
        key = await _keyed_account(conn, mine)
        await _keyed_account(conn, theirs)
    app = _app("customer_portal")
    async with lab.client(app) as c:
        assert (await c.post("/billing/portal", json={"customer_id": theirs})).status_code == 401
        assert (await c.post("/billing/portal", json={"customer_id": theirs},
                             headers={"X-API-Key": "mt_rt_unknown"})).status_code == 403
        r = await c.post("/billing/portal", json={"customer_id": theirs}, headers={"X-API-Key": key})
        assert r.status_code == 403
        assert opened == []
        r = await c.post("/billing/portal", json={"customer_id": mine}, headers={"X-API-Key": key})
        assert r.status_code == 200 and opened == [mine]
        r = await c.post("/billing/portal", json={}, headers={"X-API-Key": key})
        assert r.status_code == 200 and opened == [mine, mine]


def _sub_event(sub_id, payer):
    return json.dumps({
        "id": f"evt_rt{uuid.uuid4().hex[:12]}", "type": "customer.subscription.created",
        "data": {"object": {"id": sub_id, "customer": "cus_rt_webhook", "status": "active",
                            "current_period_end": int(time.time()) + 86400,
                            "metadata": {"tier": "scale", "payer_ref": payer,
                                         "referral_source": "rt"},
                            "items": {"data": [{"quantity": 1}]}}}}).encode()


@pytest.mark.asyncio
async def test_c051_unsigned_or_altered_webhook_changes_nothing(pool):
    """C051: no signature, a wrong-secret signature and a signed-then-altered body are 400 and leave billing_subscriptions untouched; silence: a signed event is processed."""
    app = _app("stripe_webhook")
    sub = f"sub_rt{uuid.uuid4().hex[:12]}"
    payload = _sub_event(sub, "pyr_rt")
    altered = payload.replace(b'"tier": "scale"', b'"tier": "base"')
    attempts = [({}, payload),
                ({"Stripe-Signature": _sign(payload, secret="whsec_attacker")}, payload),
                ({"Stripe-Signature": _sign(payload)}, altered),
                ({"Stripe-Signature": _sign(payload, ts=int(time.time()) - 3600)}, payload)]
    async with lab.client(app) as c:
        for headers, body in attempts:
            r = await c.post("/billing/webhook", content=body,
                             headers={"Content-Type": "application/json", **headers})
            assert r.status_code == 400
        async with pool.acquire() as conn:
            assert await conn.fetchval(
                "SELECT count(*) FROM billing_subscriptions WHERE stripe_subscription_id = $1", sub) == 0
        r = await c.post("/billing/webhook", content=payload,
                         headers={"Content-Type": "application/json", "Stripe-Signature": _sign(payload)})
        assert r.status_code == 200
    async with pool.acquire() as conn:
        assert await conn.fetchval(
            "SELECT tier FROM billing_subscriptions WHERE stripe_subscription_id = $1", sub) == "scale"


@pytest.mark.asyncio
async def test_c052_retried_payment_event_grants_once(pool, monkeypatch):
    """C052: the same signed invoice.payment_succeeded delivered twice grants once; silence: the first delivery and a renewal invoice each grant."""
    import app.billing as billing
    # No tier in TIERS carries monthly_credits today; a lab tier with a grant
    # makes the grant path reachable so the idempotency can be examined.
    monkeypatch.setitem(billing.TIERS, "rt_tier", {"name": "rt", "monthly_credits": 500})
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        await conn.execute("INSERT INTO credit_balances (did, balance) VALUES ($1, 0) "
                           "ON CONFLICT (did) DO UPDATE SET balance = 0", did)
    sub_id = f"sub_rt{uuid.uuid4().hex[:12]}"
    monkeypatch.setattr(billing.stripe.Subscription, "retrieve", lambda sid, **kw: types.SimpleNamespace(
        to_dict=lambda: {"id": sid, "metadata": {"tier": "rt_tier", "agent_did": did}}))

    def invoice_event(inv):
        return json.dumps({"id": f"evt_rt{uuid.uuid4().hex[:12]}", "type": "invoice.payment_succeeded",
                           "data": {"object": {"id": inv, "customer": "cus_rt", "amount_paid": 4900,
                                               "currency": "usd", "subscription": sub_id}}}).encode()

    async def balance():
        async with pool.acquire() as conn:
            return await conn.fetchval("SELECT balance FROM credit_balances WHERE did = $1", did)

    app = _app("stripe_webhook")
    first = invoice_event(f"in_rt{uuid.uuid4().hex[:12]}")
    async with lab.client(app) as c:
        async def deliver(p):
            r = await c.post("/billing/webhook", content=p,
                             headers={"Content-Type": "application/json", "Stripe-Signature": _sign(p)})
            assert r.status_code == 200
        await deliver(first)
        assert await balance() == 500
        await deliver(first)
        await deliver(first)
        assert await balance() == 500
        await deliver(invoice_event(f"in_rt{uuid.uuid4().hex[:12]}"))
        assert await balance() == 1000
