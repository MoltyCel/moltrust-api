"""Verifier plans and trial terms in GET /billing/plans (ops PREIS-SEITE-1216).

Origin: price decision by Lars on 2026-12-16. Two lines: agent plans (Base,
Scale, unchanged) and verifier plans priced per receipt. 4-week trial on every
paid plan, without a card, cancel monthly. moltrust.ch/pricing.html states the
same numbers; moltrust-web tests/test_pricing_consistency.py checks the web side.
"""
import asyncio

from app.billing import TIERS, TRIAL, VERIFIER_PLANS, list_plans

DECIDED = {
    "verifier_free": (0, 10_000, None),
    "verifier_100k": (49, 100_000, 1),
    "verifier_1m": (399, 1_000_000, 1),
}


def _plans():
    return asyncio.run(list_plans())


def test_plans_endpoint_carries_verifier_and_trial():
    body = _plans()
    assert body["verifier"] is VERIFIER_PLANS
    assert body["trial"] is TRIAL


def _mismatches(plans):
    out = []
    if set(plans) != set(DECIDED):
        out.append(("keys", sorted(plans)))
    for key, (price, quota, overage) in DECIDED.items():
        p = plans.get(key, {})
        got = (p.get("price"), p.get("receipts_per_month"), p.get("overage_per_10k_receipts"))
        if got != (price, quota, overage):
            out.append((key, got))
    return out


def test_verifier_numbers_match_the_decision():
    assert _mismatches(VERIFIER_PLANS["plans"]) == []


def test_a_changed_number_is_caught():
    """Negative case: the check above must fail on the old proposal's free quota."""
    plans = {k: dict(v) for k, v in VERIFIER_PLANS["plans"].items()}
    plans["verifier_free"]["receipts_per_month"] = 1_000
    assert _mismatches(plans) == [("verifier_free", (0, 1_000, None))]


def test_verifier_plans_are_not_checkout_tiers():
    """TIERS feeds POST /billing/checkout. Until the Stripe products exist
    (CHECKOUT-API-1216) a verifier tier there would end in a 400."""
    for key in DECIDED:
        assert key not in TIERS
    assert VERIFIER_PLANS["checkout"] is False


def test_agent_plans_unchanged():
    assert (TIERS["base"]["price"], TIERS["base"]["included_slots"], TIERS["base"]["addon_slot_price"]) == (19, 2, 6)
    assert (TIERS["scale"]["price"], TIERS["scale"]["included_slots"], TIERS["scale"]["overage_per_slot"]) == (299, 75, 3.5)


def test_trial_terms():
    assert TRIAL["days"] == 28
    assert TRIAL["card_required_to_start"] is False
    assert TRIAL["without_card_at_trial_end"] == "pause"
    assert TRIAL["cancel"] == "monthly"
    assert set(TRIAL["applies_to"]) == {"base", "scale", "verifier_100k", "verifier_1m"}
    assert "verifier_free" not in TRIAL["applies_to"]


def test_counting_rule_is_one_sentence():
    rule = VERIFIER_PLANS["counting"]
    assert rule.startswith("Each operation counts once")
    assert rule.count(".") == 1
