"""The pots in the code and the rules in CLAUDE.md name the same figures
(ops FIX-TOPF-50-1225)."""
import copy

import pytest

from scripts import check_pot_rules as c

AUTUMN = ("2026-10", "2026-12")
SPRING = ("2027-01", "2027-03")
STATED = {AUTUMN: (10.0, 30.0), SPRING: (50.0, 150.0)}


def _budgets(**pot_2027):
    budgets = copy.deepcopy(c.BUDGETS)
    budgets["defect-bounty-2027"].update(pot_2027)
    return budgets


def test_code_and_rules_agree_in_the_repo(capsys):
    rc = c.main()
    out = capsys.readouterr().out
    assert rc == 0, out
    assert out.strip().splitlines()[-1] == "0"


def test_the_rules_are_read_from_claude_md():
    with open(f"{c.ROOT}/CLAUDE.md", encoding="utf-8") as fh:
        assert c.rules(fh.read()) == STATED


def test_the_old_figures_are_a_finding():
    found = c.findings(_budgets(monthly=20.0, cap=60.0), STATED)
    assert found == ["defect-bounty-2027: code 20 a month, cap 60; CLAUDE.md 50 a month, cap 150"]


def test_a_raised_month_with_the_old_cap_is_a_finding():
    stated = {**STATED, SPRING: (50.0, 60.0)}
    assert c.findings(_budgets(cap=60.0), stated) == ["defect-bounty-2027: cap 60 is not 50 x 3 months"]


def test_a_pot_without_a_rule_and_a_rule_without_a_pot_are_findings():
    assert len(c.findings(_budgets(), {AUTUMN: (10.0, 30.0)})) == 1
    assert len(c.findings(_budgets(), {**STATED, ("2027-04", "2027-06"): (50.0, 150.0)})) == 1


def test_a_rule_broken_over_two_lines_is_read():
    text = "**50 USDC pro Monat, Januar bis März 2027,\nDeckel 150 USDC.** Mehr Text."
    assert c.rules(text) == {SPRING: (50.0, 150.0)}


def test_an_amount_in_running_text_is_no_rule():
    assert c.rules("Der Topf zahlt nicht mehr 20 USDC pro Monat, Januar bis März 2027.") == {}


@pytest.mark.parametrize("text", ["", "**50 USDC pro Monat, Jenner bis März 2027, Deckel 150 USDC.**"])
def test_rules_that_cannot_be_read_are_not_zero_findings(text, tmp_path, monkeypatch, capsys):
    (tmp_path / "CLAUDE.md").write_text(text, encoding="utf-8")
    monkeypatch.setattr(c, "ROOT", str(tmp_path))
    assert c.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")
