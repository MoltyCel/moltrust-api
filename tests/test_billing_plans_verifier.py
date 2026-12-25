"""Verifier plans and trial terms in GET /billing/plans (ops PREIS-SEITE-1216).

Origin: price decision by Lars on 2026-12-16, corrected the same day (variant A).
Two lines: agent plans (Base, Scale, unchanged) and verifier plans priced per
receipt. Verifier Free: 10,000 receipts a month without a card, above that
USD 1 per 10,000 with a card on file (verifier_usage). Verifier Pro: USD 399 for
1,000,000, USD 1 per 10,000 above, SLA 99.9 %, several users. 4-week trial on
Base, Scale and Pro, without a card, cancel monthly. The customer stores the
receipts and MolTrust keeps no copy, so no plan names a retention period.
moltrust.ch/pricing.html states the same numbers; moltrust-web
tests/test_pricing_consistency.py checks the web side.
"""
import asyncio

from app.billing import TIERS, TRIAL, VERIFIER_PLANS, list_plans

DECIDED = {
    "verifier_free": (0, 10_000, None),
    "verifier_usage": (0, 10_000, 1),
    "verifier_pro": (399, 1_000_000, 1),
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


def test_the_dropped_100k_step_is_caught():
    """Negative case: the 49 USD / 100,000 step of the first decision is gone."""
    plans = {k: dict(v) for k, v in VERIFIER_PLANS["plans"].items()}
    plans["verifier_100k"] = {"price": 49, "receipts_per_month": 100_000, "overage_per_10k_receipts": 1}
    assert _mismatches(plans)[0][0] == "keys"


def test_tier_keys_match_the_quota_module_names():
    """billing_subscriptions.tier values agreed in #31 (7764936589)."""
    assert set(VERIFIER_PLANS["plans"]) == {"verifier_free", "verifier_usage", "verifier_pro"}


def test_card_rules():
    plans = VERIFIER_PLANS["plans"]
    assert plans["verifier_free"]["card_required"] is False
    assert plans["verifier_free"]["overage_per_10k_receipts"] is None
    assert "402" in plans["verifier_free"]["above_quota"]
    assert plans["verifier_usage"]["card_required"] is True


def test_pro_terms():
    pro = VERIFIER_PLANS["plans"]["verifier_pro"]
    assert pro["sla"] == "99.9%"
    assert pro["multiple_users"] is True


def test_no_plan_promises_to_keep_receipts():
    """ops PLANS-FELDER-1223: retention_months and receipt_retention_months said 12,
    while MolTrust stores no receipt and pricing.html says so."""
    def retention_keys(node):
        if isinstance(node, dict):
            return [k for k in node if "retention" in k] + [
                hit for v in node.values() for hit in retention_keys(v)]
        return []

    assert retention_keys({"plans": {"base": {"retention_months": 12}}}) == ["retention_months"]
    assert retention_keys(_plans()) == []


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
    assert set(TRIAL["applies_to"]) == {"base", "scale", "verifier_pro"}
    assert "verifier_free" not in TRIAL["applies_to"]
    assert "verifier_usage" not in TRIAL["applies_to"]


def test_counting_rule_is_one_sentence():
    rule = VERIFIER_PLANS["counting"]
    assert rule.startswith("Each operation counts once")
    assert rule.count(".") == 1
