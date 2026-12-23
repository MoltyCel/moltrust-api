"""A reseller invoice brings its own Stripe key and leaves the process key alone
(ops DEFEKT-STRIPE-SCHLUESSEL-1223).

Until 23.12.2026 create_reseller_invoice wrote its key to stripe.api_key, which
app/billing.py sets once at import. After one test invoice every checkout of the
process ran with the test key until the next restart.

Stripe is replaced at its HTTP client, so the tests read the key that would have
gone out in the Authorization header. No network and no database.
"""
import asyncio
import json
import urllib.parse

import pytest
import stripe
from fastapi.testclient import TestClient

import app.main as main
from app import reseller_invoice
from tests.ads_fakes import FakeDB

PROCESS = "sk_live_process"
TEST = "sk_test_invoice"
INVOICE_LIVE = "sk_live_invoice"
BUYER = "mt_test_stripe_key_buyer_0000000"


class Recorder(stripe.HTTPClient):
    """Answers the calls of an invoice and a checkout. Records (method, path, key)
    and what stripe.api_key was at that moment."""

    name = "recorder"

    def __init__(self):
        super().__init__()
        self.sent = []
        self.process_key = []

    def request(self, method, url, headers, post_data=None, **kw):
        path = urllib.parse.urlparse(url).path
        key = headers["Authorization"].removeprefix("Bearer ")
        self.sent.append((method.upper(), path, key))
        self.process_key.append(stripe.api_key)
        kind = path.split("/")[-1]
        mode = "test" if "_test_" in key else "live"
        if method.upper() == "GET" and kind in ("prices", "tax_ids"):
            rows = [{"id": "price_1", "object": "price"}] if kind == "prices" else []
            body = {"object": "list", "data": rows, "has_more": False, "url": path}
        elif path.startswith("/v1/customers"):
            own = path.split("/")[3] if path.count("/") > 2 else f"cus_{mode}_{len(self.sent)}"
            body = {"id": own, "object": "customer"}
        elif path == "/v1/checkout/sessions":
            body = {"id": "cs_1", "object": "checkout.session", "url": "https://checkout.example/cs_1"}
        else:
            body = {"id": "in_1", "object": "invoice", "status": "draft", "total": 1200}
        return json.dumps(body), 200, {}

    def close(self):
        pass


@pytest.fixture
def wire(monkeypatch):
    recorder = Recorder()
    monkeypatch.setattr(stripe, "default_http_client", recorder)
    monkeypatch.setattr(stripe, "api_key", PROCESS)
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    monkeypatch.setenv("STRIPE_SECRET_KEY_TEST", TEST)
    monkeypatch.setenv("RESELLER_INVOICE_LIVE", "0")
    return recorder


def _invoice(**kw):
    kw = {"count": 3, "wholesale_price_cents": 400, "email": "billing@reseller.example",
          "display_name": "Reseller GmbH", "recipient_vat_id": "DE999999999", **kw}
    return asyncio.run(reseller_invoice.create_reseller_invoice(kw.pop("pool", None), "pyr_r", **kw))


def test_every_request_of_a_test_invoice_carries_the_test_key(wire):
    assert _invoice()["finalized"] is True
    assert [(m, p.split("/")[-1]) for m, p, _ in wire.sent] == [
        ("POST", "customers"), ("GET", "tax_ids"), ("POST", "tax_ids"),
        ("POST", "invoiceitems"), ("POST", "invoices"), ("POST", "finalize")]
    assert {key for _, _, key in wire.sent} == {TEST}


def test_the_process_key_is_the_same_during_and_after_a_test_invoice(wire):
    _invoice()
    assert set(wire.process_key) == {PROCESS}
    assert stripe.api_key == PROCESS


def test_a_checkout_after_a_test_invoice_stays_live(wire, monkeypatch):
    db = FakeDB()
    db.add_key(BUYER, payer_ref="pyr_buyer", email="buyer@buyer.example")
    monkeypatch.setattr(main, "API_KEYS", main.API_KEYS | {BUYER})
    monkeypatch.setattr(main, "db_pool", db.pool())
    main.limiter.reset()
    _invoice()
    wire.sent.clear()
    r = TestClient(main.app, raise_server_exceptions=False).post(
        "/billing/checkout", json={"tier": "slot"}, headers={"X-API-Key": BUYER})
    main.limiter.reset()
    assert r.status_code == 200, r.text
    assert [p for _, p, _ in wire.sent] == ["/v1/prices", "/v1/customers", "/v1/checkout/sessions"]
    assert {key for _, _, key in wire.sent} == {PROCESS}
    assert db.accounts["pyr_buyer"]["stripe_customer_id"].startswith("cus_live_")


def test_a_live_invoice_uses_its_own_key_for_the_bound_customer_too(wire, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY_TEST", INVOICE_LIVE)
    monkeypatch.setenv("RESELLER_INVOICE_LIVE", "1")
    assert _invoice(pool=object(), bound_customer_id="cus_bound")["customer"] == "cus_bound"
    assert wire.sent[0][:2] == ("GET", "/v1/customers/cus_bound")
    assert {key for _, _, key in wire.sent} == {INVOICE_LIVE}
    assert stripe.api_key == PROCESS


@pytest.mark.parametrize("key", ["sk_live_x", "rk_live_x", "sk_org_x", "pk_test_x", "x"])
def test_without_the_switch_only_a_test_key_is_taken(wire, monkeypatch, key):
    monkeypatch.setenv("STRIPE_SECRET_KEY_TEST", key)
    with pytest.raises(RuntimeError) as e:
        _invoice(pool=object(), bound_customer_id="cus_bound")
    assert wire.sent == [] and stripe.api_key == PROCESS
    assert key not in str(e.value).split()


@pytest.mark.parametrize("key,live", [
    ("sk_test_x", "0"), ("rk_test_x", "0"), ("sk_live_x", "1"), ("rk_live_x", "1")])
def test_silence_test_keys_and_the_switch_still_work(monkeypatch, key, live):
    monkeypatch.setenv("STRIPE_SECRET_KEY_TEST", key)
    monkeypatch.setenv("RESELLER_INVOICE_LIVE", live)
    assert reseller_invoice._resolve_key() == key
