#!/usr/bin/env python3
"""The monthly pots in wallet_reconcile.py carry the figures CLAUDE.md states.

A payout script reads the pot from the code, a person reads the rule in
CLAUDE.md. Where the two differ, an approved payout stops on its pay day, or
more is paid than was approved.

Compared is every pot in BUDGETS with a monthly allowance against the line in
CLAUDE.md that opens its section, e.g.

    **50 USDC pro Monat, Januar bis März 2027, Deckel 150 USDC.**

by period, amount and cap. The cap also has to be the allowance times the
number of months, because a month's remainder expires.

    python -m scripts.check_pot_rules

The lines before the last name the findings, the last line is their number, or
UNREADABLE. Exit 0, 1, 2.
"""
from __future__ import annotations

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from scripts.wallet_reconcile import BUDGETS  # noqa: E402

MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
          "September", "Oktober", "November", "Dezember")
_NUMBER = r"(\d+(?:,\d+)?)"
_RULE = re.compile(rf"\*\*{_NUMBER}\s+USDC\s+pro\s+Monat,\s+(\w+)\s+bis\s+(\w+)\s+(\d{{4}}),"
                   rf"\s+(?:eigener\s+)?Deckel\s+{_NUMBER}\s+USDC\.\*\*")


def rules(text: str) -> dict[tuple[str, str], tuple[float, float]]:
    """{(first month, last month): (monthly, cap)} as CLAUDE.md states them."""
    found = {}
    for monthly, first, last, year, cap in _RULE.findall(text):
        period = tuple(f"{year}-{MONTHS.index(m) + 1:02d}" for m in (first, last))
        if period in found:
            raise ValueError(f"two rules for {period[0]} to {period[1]}")
        found[period] = (float(monthly.replace(",", ".")), float(cap.replace(",", ".")))
    return found


def _months(first: str, last: str) -> int:
    (y1, m1), (y2, m2) = (map(int, p.split("-")) for p in (first, last))
    return (y2 - y1) * 12 + m2 - m1 + 1


def findings(budgets: dict, stated: dict) -> list[str]:
    pots = {spec["period"]: (name, spec["monthly"], spec["cap"])
            for name, spec in budgets.items() if spec["monthly"] is not None}
    out = []
    for period, (name, monthly, cap) in sorted(pots.items()):
        if period not in stated:
            out.append(f"{name}: no rule in CLAUDE.md for {period[0]} to {period[1]}")
        elif stated[period] != (monthly, cap):
            out.append(f"{name}: code {monthly:g} a month, cap {cap:g}; "
                       f"CLAUDE.md {stated[period][0]:g} a month, cap {stated[period][1]:g}")
        if abs(cap - monthly * _months(*period)) > 1e-6:
            out.append(f"{name}: cap {cap:g} is not {monthly:g} x {_months(*period)} months")
    for period in sorted(stated.keys() - pots.keys()):
        out.append(f"CLAUDE.md states a pot for {period[0]} to {period[1]}, the code has none")
    return out


def main() -> int:
    try:
        with open(os.path.join(ROOT, "CLAUDE.md"), encoding="utf-8") as fh:
            stated = rules(fh.read())
    except (OSError, ValueError) as e:
        print(f"UNREADABLE {type(e).__name__}")
        return 2
    if not stated:
        print("UNREADABLE no pot rule found in CLAUDE.md")
        return 2
    found = findings(BUDGETS, stated)
    for line in found:
        print(line)
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
