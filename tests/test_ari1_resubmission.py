"""scripts/ari1_resubmission.py: the Monday ARI-1 line in the daily stats.

No database. Each threshold has a case that fires and the 01.12.2026 state,
which stays quiet.
"""
import datetime as dt

from scripts import ari1_resubmission as a

TODAY = dt.date(2026, 12, 7)  # a Monday


def runner(paid=0, checks=0, newest="2026-04-09"):
    answers = {a.Q_PAID: [[str(paid)]], a.Q_CHECKS: [[str(checks)]],
               a.Q_ERC8004_NEWEST: [[newest]]}
    return lambda sql: answers[sql]


def test_state_of_01_12_meets_no_threshold():
    line = a.check_line(runner(paid=0, checks=7), TODAY)
    assert line.startswith("ARI-1 re-submission: no threshold met")
    assert "paid foreign 7d 0/50" in line and "ERC-8004 newest 2026-04-09" in line


def test_fifty_paid_calls_fire():
    assert "THRESHOLD MET (paid)" in a.check_line(runner(paid=50), TODAY)
    assert "no threshold met" in a.check_line(runner(paid=49), TODAY)


def test_thousand_foreign_checks_fire():
    assert "THRESHOLD MET (checks)" in a.check_line(runner(checks=1000), TODAY)
    assert "no threshold met" in a.check_line(runner(checks=999), TODAY)


def test_fresh_erc8004_inventory_fires():
    assert "THRESHOLD MET (erc8004)" in a.check_line(runner(newest="2026-12-01"), TODAY)
    assert "no threshold met" in a.check_line(runner(newest="2026-11-29"), TODAY)


def test_empty_inventory_is_not_fresh():
    assert "ERC-8004 newest none" in a.check_line(runner(newest=""), TODAY)


def test_met_line_names_the_next_step():
    assert "Submit ops/ari-1/machbarkeit.md to Lars again." in a.check_line(
        runner(paid=60, checks=2000), TODAY)


def test_own_wallets_and_hosts_are_excluded():
    assert "0xd8f5bb747f7459bf3e1cc1ad041e2ca57b946c38" in a.Q_PAID
    assert "NOT LIKE '46.225.175.%'" in a.Q_CHECKS
    assert "NOT LIKE '57.129.23.%'" in a.Q_CHECKS
