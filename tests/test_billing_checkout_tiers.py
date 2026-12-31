"""Every checkout tier needs an API key (ops BILLING-SLOT-1216, 16.12.2026).

The positive list of checkout tiers lives in the invariant
docs/invariants/c-billing-refuses-anonymous.yaml (CHECKOUT_TIERS), which probes
the live API with it every day. This file holds that list against the tiers the
code accepts (billing.TIERS and subscriptions.SUBSCRIPTION_TIERS): a new tier
that is not on the list fails here, and every tier on the list must refuse a
request without a key before Stripe is called.

Origin: the tier "slot" went down the lookup_key path, which took requests
without a key.

No database and no network: tests/ads_fakes.py stands in for the tables.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import stripe
from fastapi.testclient import TestClient

import app.billing as billing
import app.main as main
from app import subscriptions as subs
from tests.ads_fakes import FakeDB

INVARIANT = Path(__file__).resolve().parent.parent / "docs" / "invariants" / "c-billing-refuses-anonymous.yaml"


def positive_list() -> list:
    m = re.search(r'^\s*CHECKOUT_TIERS="([^"]*)"', INVARIANT.read_text(), re.M)
    assert m, "CHECKOUT_TIERS missing from the invariant"
    return m.group(1).split()


def code_tiers() -> set:
    return set(billing.TIERS) | set(subs.SUBSCRIPTION_TIERS)


def test_positive_list_names_every_checkout_tier():
    listed = positive_list()
    assert len(listed) == len(set(listed)), listed
    missing = code_tiers() - set(listed)
    assert not missing, (f"checkout tiers not on the positive list in {INVARIANT.name}: "
                         f"{sorted(missing)}. Add them there; the live probe then checks them.")
    extra = set(listed) - code_tiers()
    assert not extra, f"positive list names tiers the checkout does not know: {sorted(extra)}"


def test_positive_list_has_the_tiers_of_the_report():
    # Silence probe for the list check: it is not empty and carries the tier of the report.
    assert {"slot", "base", "scale", "ads_pro"} <= set(positive_list())


@pytest.fixture
def client(monkeypatch):
    fake = FakeDB()
    monkeypatch.setattr(main, "db_pool", fake.pool())
    monkeypatch.setattr(main, "_api_keys_loaded", True)
    main.limiter.reset()
    yield TestClient(main.app, raise_server_exceptions=False)
    main.limiter.reset()


@pytest.fixture
def stripe_calls(monkeypatch):
    called = []
    for obj, name in ((stripe.Customer, "list"), (stripe.Customer, "create"),
                      (stripe.Customer, "modify"), (stripe.Price, "list"),
                      (stripe.checkout.Session, "create")):
        monkeypatch.setattr(obj, name, lambda *a, _n=name, **kw: called.append(_n))
    return called


@pytest.mark.parametrize("tier", sorted(code_tiers()))
def test_tier_refuses_a_request_without_key(client, stripe_calls, tier):
    body = {"tier": tier, "currency": "usd", "email": "someone@else.example",
            "payer_ref": "pyr_someone_else"}
    r = client.post("/billing/checkout", json=body)
    assert r.status_code == 401, (tier, r.status_code, r.text)
    assert "X-API-Key" in r.text
    r = client.post("/billing/checkout", json=body, headers={"X-API-Key": "mt_unknown_key_0000"})
    assert r.status_code == 403, (tier, r.status_code, r.text)
    assert stripe_calls == []


@pytest.mark.parametrize("tier", sorted(code_tiers()))
def test_probe_body_of_the_invariant_never_reaches_stripe(client, stripe_calls, tier):
    # The live probe sends currency "xxx" without a key. It must be refused for
    # the key, and must not reach Stripe on any path.
    r = client.post("/billing/checkout", json={"tier": tier, "currency": "xxx"})
    assert r.status_code == 401, (tier, r.status_code, r.text)
    assert stripe_calls == []


def test_unknown_tier_without_key_is_401_too(client, stripe_calls):
    r = client.post("/billing/checkout", json={"tier": "no_such_tier"})
    assert r.status_code == 401
    assert stripe_calls == []
