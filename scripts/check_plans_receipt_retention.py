#!/usr/bin/env python3
"""GET /billing/plans promises no storage of receipts (ops PLANS-FELDER-1223).

Until 24.12.2026 the answer said retention_months: 12 for three plans and
receipt_retention_months: 12 for Verifier Pro. MolTrust stores no receipts: the customer
keeps them, and pricing.html says so.

Problems are:

  - a field whose name contains "retention", with any value but 0 or null
  - a text that says receipts are kept, stored or retained for a number of months or years,
    or that names an archive of that length

An archive "by separate agreement" is an offer to one customer and passes (ops
WEB-ANGEBOT-PRUEFBERICHT-1231). It does not pass in a text that also calls it included.

Last line is PLANS PROMISE NO RETENTION, or the number of problems. Exit 0, 1, and 2 when
the answer cannot be read or lacks the plans or verifier block: then nothing was checked.
"""
from __future__ import annotations

import argparse
import re
import sys

# "You store the receipts" and "not kept for 12 months" name no promise of ours.
KEPT = re.compile(r"\breceipts?\b[^.;]{0,40}?\b(?:kept|stored|retained|archived)\b[^.;]{0,20}?"
                  r"\b\d+[- ](?:month|year)s?\b", re.I)
ARCHIVE = re.compile(r"\b(?:\d+|twelve)[- ](?:month|year)s?\s+(?:\w+\s+){0,2}archiv\w+", re.I)
AGREEMENT = re.compile(r"\bseparate (?:written )?agreement\b", re.I)
INCLUDED = re.compile(r"\b(?:included|includes?|comes? with|part of|every plan)\b", re.I)
NEGATION = re.compile(r"\b(?:not|never|no)\b", re.I)


def offered(text) -> bool:
    return isinstance(text, str) and bool(AGREEMENT.search(text)) and not INCLUDED.search(text)


def problems(node, at="") -> list[str]:
    if isinstance(node, dict):
        out = [f"{at}/{k}: {v!r}" for k, v in node.items()
               if "retention" in k.lower() and v not in (0, None) and not offered(v)]
        return out + [p for k, v in node.items() for p in problems(v, f"{at}/{k}")]
    if isinstance(node, list):
        return [p for i, v in enumerate(node) for p in problems(v, f"{at}/{i}")]
    if isinstance(node, str):
        hit = KEPT.search(node) or ARCHIVE.search(node)
        if hit and not NEGATION.search(node[max(0, hit.start() - 20):hit.end()]) and not offered(node):
            return [f"{at}: {hit.group(0)!r}"]
    return []


def check(doc: dict) -> list[str]:
    if not doc["plans"] or not doc["verifier"]["plans"]:
        raise ValueError("the answer names no plan")
    return problems(doc)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--live", metavar="BASE", required=True,
                    help="read /billing/plans at this address")
    a = ap.parse_args(argv)
    import httpx
    try:
        r = httpx.get(a.live.rstrip("/") + "/billing/plans", timeout=20)
        r.raise_for_status()
        found = check(r.json())
    except (httpx.HTTPError, AttributeError, KeyError, TypeError, ValueError) as exc:
        print(" ".join(f"UNREADABLE: {type(exc).__name__}: {exc}".split()))
        return 2
    for p in found:
        print(f"  {p}")
    print(len(found) if found else "PLANS PROMISE NO RETENTION")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
