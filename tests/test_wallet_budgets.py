"""Two budgets share one wallet, and they are never netted against each other.

`0xd8f5` carries the original test/bounty budget (cap 21, closed for bounties
with 0.75 left) and, since 2026-09-21, the defect bounty (cap 30, 10 a month,
remainder expires). One balance, two ceilings — so every outflow has to be
attributed before either number means anything.
"""
import importlib.util
import os

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "wallet_reconcile", os.path.join(REPO, "scripts", "wallet_reconcile.py"))
wr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wr)

MONTH = "2026-10"


def flow(tx, usdc, ts=f"{MONTH}-05T12:00:00"):
    return {"tx": tx, "usdc": usdc, "ts": ts, "internal": False}


def booking(tx, purpose):
    return {"tx": tx, "purpose": purpose}


# ---------------------------------------------------------------------------
# Attribution
# ---------------------------------------------------------------------------

def test_a_defect_bounty_purpose_lands_in_the_defect_pot():
    assert wr.budget_of("defect-bounty 2026-10") == wr.DEFECT_BOUNTY_PREFIX


def test_case_does_not_matter():
    assert wr.budget_of("DEFECT-BOUNTY 2026-11") == wr.DEFECT_BOUNTY_PREFIX
    assert wr.budget_of("  Defect-Bounty 2026-12  ") == wr.DEFECT_BOUNTY_PREFIX


def test_the_german_bounty_round_purposes_stay_in_the_old_budget():
    """The trap this match is narrow for. Bounty round 1 booked 78 payouts on
    2026-09-21 with purposes like `Defekt-Bonus Bounty-Runde 1 (SUB-…)`. A
    looser match on "defekt" or "bonus" would move 5.25 USDC of already-spent
    money into a pot that has not paid out a cent."""
    for purpose in ("Defekt-Bonus Bounty-Runde 1 (SUB-PXDA3ZTH) -> 0x2E8dFc",
                    "Anerkennung Bounty-Runde 1 (SUB-QBMJA7AC) -> 0xf93A8a8",
                    "Defekt-Bounty-Vorbereitung",
                    "bonus defect"):
        assert wr.budget_of(purpose) == "test/bounty-r1", purpose


def test_an_unknown_purpose_falls_to_the_closed_budget():
    assert wr.budget_of("x402 self-payment") == "test/bounty-r1"
    assert wr.budget_of("") == "test/bounty-r1"
    assert wr.budget_of(None) == "test/bounty-r1"


# ---------------------------------------------------------------------------
# The split
# ---------------------------------------------------------------------------

def test_each_budget_counts_only_its_own_spending():
    out = wr.split_by_budget(
        [flow("0xa", 3.0), flow("0xb", 0.5)],
        [booking("0xa", "defect-bounty 2026-10"), booking("0xb", "Anerkennung Bounty-Runde 1")],
        MONTH,
    )
    assert out[wr.DEFECT_BOUNTY_PREFIX]["spent"] == 3.0
    assert out["test/bounty-r1"]["spent"] == 0.5
    assert out[wr.DEFECT_BOUNTY_PREFIX]["remaining"] == 27.0
    assert out["test/bounty-r1"]["remaining"] == 20.6


def test_the_two_budgets_are_never_netted():
    """Spending the defect pot must not make the closed one look roomier, and
    the other way round. They are separate ceilings on one balance."""
    out = wr.split_by_budget([flow("0xa", 10.0)],
                             [booking("0xa", "defect-bounty 2026-10")], MONTH)
    assert out["test/bounty-r1"]["spent"] == 0.0
    assert out["test/bounty-r1"]["remaining"] == 21.10


def test_an_unbooked_outflow_is_charged_to_the_closed_budget():
    """No booking means no purpose. Guessing it into the roomier pot would
    soften the one number that must not be soft, and an unattributed spend is
    already the alarm."""
    out = wr.split_by_budget([flow("0xmystery", 2.0)], [], MONTH)
    assert out["test/bounty-r1"]["spent"] == 2.0
    assert out[wr.DEFECT_BOUNTY_PREFIX]["spent"] == 0.0
    assert out["_unattributed"] == 2.0


# ---------------------------------------------------------------------------
# The month
# ---------------------------------------------------------------------------

def test_the_monthly_allowance_counts_only_this_month():
    out = wr.split_by_budget(
        [flow("0xa", 4.0, "2026-10-02T09:00:00"),
         flow("0xb", 6.0, "2026-09-30T23:59:00")],
        [booking("0xa", "defect-bounty 2026-10"),
         booking("0xb", "defect-bounty 2026-09")],
        "2026-10",
    )
    d = out[wr.DEFECT_BOUNTY_PREFIX]
    assert d["spent"] == 10.0, "the cumulative cap sees both"
    assert d["month_spent"] == 4.0, "the month sees only October"
    assert d["month_remaining"] == 6.0


def test_last_months_remainder_does_not_carry():
    """3 USDC paid in October leaves 10 in November, not 17."""
    october = wr.split_by_budget([flow("0xa", 3.0, "2026-10-10T12:00:00")],
                                 [booking("0xa", "defect-bounty 2026-10")], "2026-10")
    november = wr.split_by_budget([flow("0xa", 3.0, "2026-10-10T12:00:00")],
                                  [booking("0xa", "defect-bounty 2026-10")], "2026-11")
    assert october[wr.DEFECT_BOUNTY_PREFIX]["month_remaining"] == 7.0
    assert november[wr.DEFECT_BOUNTY_PREFIX]["month_remaining"] == 10.0


def test_the_closed_budget_has_no_monthly_allowance():
    out = wr.split_by_budget([], [], MONTH)
    assert "monthly" not in out["test/bounty-r1"]
    assert out[wr.DEFECT_BOUNTY_PREFIX]["monthly"] == 10.0


# ---------------------------------------------------------------------------
# The caps themselves
# ---------------------------------------------------------------------------

def test_the_caps_are_what_lars_set():
    assert wr.BUDGETS["test/bounty-r1"]["cap"] == 21.10
    assert wr.BUDGETS[wr.DEFECT_BOUNTY_PREFIX]["cap"] == 30.0
    assert wr.BUDGETS[wr.DEFECT_BOUNTY_PREFIX]["monthly"] == 10.0


# ---------------------------------------------------------------------------
# The 2027 pot (Jan-Mar; Freigabe Lars 2026-12-10: 20 a month, raised to 50 on
# 2026-12-16; cap 150 = 3 x 50, derived)
# ---------------------------------------------------------------------------

def test_a_january_booking_lands_in_the_2027_pot():
    assert wr.budget_of("defect-bounty 2027-01") == wr.DEFECT_BOUNTY_2027
    assert wr.budget_of("Defect-Bounty 2027-03 FANT-SETTLE") == wr.DEFECT_BOUNTY_2027


def test_a_december_booking_does_not_land_in_the_2027_pot():
    """Paid in January, booked for December: still the autumn pot. The month
    in the purpose is the month of the find, not of the transfer."""
    assert wr.budget_of("defect-bounty 2026-12") == wr.DEFECT_BOUNTY_PREFIX
    assert wr.budget_of("defect-bounty 2026-12", "2027-01-04T10:00:00") == wr.DEFECT_BOUNTY_PREFIX


def test_a_purpose_without_month_falls_back_to_the_booking_date():
    assert wr.budget_of("defect-bounty", "2027-02-01T00:00:00") == wr.DEFECT_BOUNTY_2027
    assert wr.budget_of("defect-bounty", "2026-12-31T23:59:00") == wr.DEFECT_BOUNTY_PREFIX
    assert wr.budget_of("defect-bounty") == wr.DEFECT_BOUNTY_PREFIX


def test_the_2027_prefix_does_not_widen_the_match():
    """The German round-1 purposes stay out of both defect pots, even with a
    2027 date next to them."""
    assert wr.budget_of("Defekt-Bonus 2027-01") == "test/bounty-r1"
    assert wr.budget_of("bounty-zusatz 2027-01") not in (
        wr.DEFECT_BOUNTY_PREFIX, wr.DEFECT_BOUNTY_2027)


def test_january_and_december_split_into_two_pots():
    out = wr.split_by_budget(
        [flow("0xjan", 4.0, "2027-01-10T12:00:00"),
         flow("0xdec", 8.0, "2027-01-02T09:00:00")],
        [booking("0xjan", "defect-bounty 2027-01"),
         booking("0xdec", "defect-bounty 2026-12")],
        "2027-01",
    )
    new, old = out[wr.DEFECT_BOUNTY_2027], out[wr.DEFECT_BOUNTY_PREFIX]
    assert new["spent"] == 4.0
    assert new["remaining"] == 146.0
    assert new["month_spent"] == 4.0
    assert new["month_remaining"] == 46.0
    assert old["spent"] == 8.0
    assert out["test/bounty-r1"]["spent"] == 0.0


def test_each_pot_has_an_allowance_only_in_its_own_period():
    december = wr.split_by_budget([], [], "2026-12")
    january = wr.split_by_budget([], [], "2027-01")
    april = wr.split_by_budget([], [], "2027-04")
    assert december[wr.DEFECT_BOUNTY_PREFIX]["monthly"] == 10.0
    assert december[wr.DEFECT_BOUNTY_2027]["monthly"] == 0.0
    assert not december[wr.DEFECT_BOUNTY_2027]["expired"]
    assert january[wr.DEFECT_BOUNTY_PREFIX]["monthly"] == 0.0
    assert january[wr.DEFECT_BOUNTY_PREFIX]["expired"]
    assert january[wr.DEFECT_BOUNTY_2027]["monthly"] == 50.0
    assert april[wr.DEFECT_BOUNTY_2027]["monthly"] == 0.0
    assert april[wr.DEFECT_BOUNTY_2027]["expired"]


def test_the_2027_pot_is_what_lars_set():
    b = wr.BUDGETS[wr.DEFECT_BOUNTY_2027]
    assert (b["cap"], b["monthly"], b["period"]) == (150.0, 50.0, ("2027-01", "2027-03"))


def test_january_carries_what_is_approved_for_it():
    """The January payout scripts refuse when the month in the code is below
    their total: "Monatsbudget im Code 20.0 < 35.0" (ops FIX-TOPF-50-1225)."""
    out = wr.split_by_budget([flow("0xjan", 35.0, "2027-01-01T09:00:00")],
                             [booking("0xjan", "defect-bounty 2027-01")], "2027-01")
    pot = out[wr.DEFECT_BOUNTY_2027]
    assert pot["month_remaining"] == 15.0
    assert pot["remaining"] == 115.0


def test_the_defect_pot_is_released_on_the_day_lars_named():
    """Lars set the release to the pot's approval day on 2026-12-12, so the
    approved payouts are spending and not a rule break. Changing it again is
    his call, not a code cleanup."""
    assert wr.DEFECT_BOUNTY_RELEASED_ON == "2026-09-21"


# ---------------------------------------------------------------------------
# Single approvals outside the pots (Freigabe Lars 2026-12-10: 3 USDC extra)
# ---------------------------------------------------------------------------

def test_an_extra_payout_lands_in_its_own_pot():
    assert wr.budget_of("bounty-zusatz 2026-12 (Freigabe Lars 10.12.)") == wr.BOUNTY_EXTRA_PREFIX
    assert wr.budget_of("  Bounty-Zusatz 2027-01") == wr.BOUNTY_EXTRA_PREFIX


def test_the_extra_match_stays_narrow():
    """Only the exact prefix. A purpose that merely mentions an extra stays
    where it was, so nothing already booked moves."""
    assert wr.budget_of("x402 self-payment, kein bounty-zusatz") == "test/bounty-r1"
    assert wr.budget_of("Zusatz-Bounty 2026-12") == "test/bounty-r1"
    assert wr.budget_of("defect-bounty 2026-12 bounty-zusatz") == wr.DEFECT_BOUNTY_PREFIX


def test_pot_and_extra_split_without_touching_the_closed_budget():
    """The December case: 2 from the defect pot, 3 on top. Neither counts
    against test/bounty-r1, which is closed for bounties."""
    out = wr.split_by_budget(
        [flow("0xpot", 2.0, "2026-12-14T03:00:00"),
         flow("0xextra", 3.0, "2026-12-14T03:01:00"),
         flow("0xtest", 0.01, "2026-12-01T10:00:00")],
        [booking("0xpot", "defect-bounty 2026-12"),
         booking("0xextra", "bounty-zusatz 2026-12 (Freigabe Lars 10.12.)"),
         booking("0xtest", "x402 self-payment")],
        "2026-12",
    )
    assert out[wr.DEFECT_BOUNTY_PREFIX]["spent"] == 2.0
    assert out[wr.DEFECT_BOUNTY_PREFIX]["month_remaining"] == 8.0
    assert out[wr.BOUNTY_EXTRA_PREFIX]["spent"] == 3.0
    assert out[wr.BOUNTY_EXTRA_PREFIX]["remaining"] == 0.0
    assert out["test/bounty-r1"]["spent"] == 0.01
    assert out["_unattributed"] == 0.0


# ---------------------------------------------------------------------------
# The round on BasedAgents (ops WM-3-TESTRUNDE, paid 2026-12-28, 10 x 0.25)
# ---------------------------------------------------------------------------

def test_the_wm3_round_does_not_count_against_the_closed_budget():
    """The state after the payout: 20.60 of 21.10 were used, and the ten
    payments would have shown as an overrun of a cap they never belonged to."""
    paid = [flow(f"0x{i}", 0.25, "2026-12-28T11:38:00") for i in range(10)]
    out = wr.split_by_budget(
        [flow("0xold", 20.6)] + paid,
        [booking("0xold", "Anerkennung Bounty-Runde 1")]
        + [booking(f["tx"], "wm3-bounty-1 task_5qsq0r40NPwM8tdg2Qd2f") for f in paid],
        "2026-12",
    )
    assert (out["test/bounty-r1"]["spent"], out["test/bounty-r1"]["remaining"]) == (20.6, 0.5)
    assert (out[wr.WM3_BOUNTY_PREFIX]["spent"], out[wr.WM3_BOUNTY_PREFIX]["remaining"]) == (2.5, 0.0)
    assert out["_unattributed"] == 0.0


def test_the_wm3_match_stays_narrow():
    """Only the exact prefix: a purpose that mentions the round stays put."""
    assert wr.budget_of("Umbuchung fuer wm3-bounty-1") == "test/bounty-r1"
    assert wr.budget_of("wm3 bounty") == "test/bounty-r1"
    assert wr.budget_of("defect-bounty 2026-12 wm3-bounty-1") == wr.DEFECT_BOUNTY_PREFIX


def test_the_wm3_cap_is_what_lars_approved():
    b = wr.BUDGETS[wr.WM3_BOUNTY_PREFIX]
    assert (b["cap"], b["monthly"]) == (2.5, None)


def test_the_extra_cap_is_the_sum_of_the_approvals():
    b = wr.BUDGETS[wr.BOUNTY_EXTRA_PREFIX]
    assert (b["cap"], b["monthly"]) == (3.0, None)


# ---------------------------------------------------------------------------
# Two transfers to the escrow wallet do not count (Lars 2026-12-26: "Deckel
# ohne Umbuchungen", on a question about these two, with 20.60 of 21.10 as the
# figure after it)
# ---------------------------------------------------------------------------

ROUND_2 = "0x8b221e00ccdfa909802d52f769df9b18b82328e034bd24074fedc6ce1bc3f2af"
TOP_UP = "0x55f7fe1a900bbafc9dce6ac927b75ec07ebcd39067334b8392f509548d254fa2"


def own(tx, usdc):
    row = flow(tx, usdc)
    row["internal"] = True
    return row


def test_the_two_named_transfers_do_not_count_against_the_cap():
    """The figures of 2026-12-26: 10.55 paid to others, 24.05 moved to 0xa175,
    14.00 of it exempt. The hash is compared whatever its case."""
    out = wr.split_by_budget(
        [flow("0xpaid", 10.55), own("0xfirst", 10.0), own("0xsmall", 0.05),
         own(ROUND_2, 11.0), own("0x" + TOP_UP[2:].upper(), 3.0)],
        [booking("0xpaid", "Anerkennung Bounty-Runde 1"), booking("0xsmall", "Umbuchung"),
         booking(ROUND_2, "Umbuchung")],
        MONTH,
    )
    pot = out["test/bounty-r1"]
    assert pot["spent"] == 20.6
    assert pot["remaining"] == 0.5
    assert pot["internal"] == 10.05
    assert pot["exempt"] == 14.0


def test_any_other_own_transfer_still_counts():
    """No rule for own transfers in general: a new one uses up the cap until
    Lars names it."""
    pot = wr.split_by_budget([own("0xnew", 5.0)], [booking("0xnew", "Umbuchung")], MONTH)["test/bounty-r1"]
    assert (pot["spent"], pot["exempt"]) == (5.0, 0.0)


def test_the_exemption_is_only_for_own_transfers():
    """A payment to somebody else counts, whatever its hash says."""
    pot = wr.split_by_budget([flow(ROUND_2, 11.0)], [], MONTH)["test/bounty-r1"]
    assert (pot["spent"], pot["exempt"]) == (11.0, 0.0)


def test_exactly_two_transfers_are_exempt():
    assert set(wr.CAP_EXEMPT_TRANSFERS) == set((ROUND_2, TOP_UP))


def test_the_legacy_cap_name_still_resolves():
    """Other code reads TEST_WALLET_CAP_USDC; it must not drift from BUDGETS."""
    assert wr.TEST_WALLET_CAP_USDC == wr.BUDGETS["test/bounty-r1"]["cap"]
