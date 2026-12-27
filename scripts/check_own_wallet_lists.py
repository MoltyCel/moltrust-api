#!/usr/bin/env python3
"""Our own wallets are listed in app/own_addresses.py and nowhere beside it.

A reader with its own copy keeps the state of the day it was copied. The
adoption comparison held three wallet prefixes while the list had grown to seven
addresses; a payment from Lars' wallet would have stood in it as "Fremde Zahler"
(ops FIX-ADOPT-EIGENE-1224).

Reported is every tracked Python file outside tests/ whose string literals name
two or more of our wallets, in full or as a prefix of at least four hex digits.
Comments and docstrings do not count, and one wallet is no list: a script that
pays from the test wallet names it. KNOWN holds the files that name several for
another purpose.

    python -m scripts.check_own_wallet_lists

The lines before the last name the files, the last line is their number, or
UNREADABLE. Exit 0, 1, 2.
"""
from __future__ import annotations

import ast
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.own_addresses import OWN_ADDRESSES  # noqa: E402

SOURCE = "app/own_addresses.py"
KNOWN = {
    "app/provenance/reconcile.py": "the two signers of MolTrust/IPR/v1 anchors, no payers",
    "scripts/bazaar_index_check.py": "search terms for our entries in a foreign catalogue",
    "scripts/gate_measure.py":
        "subjects of a lookup; tests/test_poller_own_addresses.py holds it against the list",
    "scripts/runden_auswertung.py":
        "submitters of a bounty round; tests/test_poller_own_addresses.py holds it against the list",
    "scripts/wallet_reconcile.py": "the two wallets the console may spend from, with their pools",
}
_HEX = re.compile(r"0x[0-9a-fA-F]{4,40}")


def own_wallets_named(source: str) -> set[str]:
    """Our wallets named in the string literals of a Python source."""
    tree = ast.parse(source)
    docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                  if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                  and n.body and isinstance(n.body[0], ast.Expr)}
    named = {h.lower() for n in ast.walk(tree)
             if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docstrings
             for h in _HEX.findall(n.value)}
    return {own for own in OWN_ADDRESSES if any(own.startswith(h) for h in named)}


def lists(root: str = ROOT) -> dict[str, int]:
    """{file: number of our wallets it names}, for every file naming two or more."""
    out = subprocess.run(["git", "ls-files", "-z", "*.py"], cwd=root, capture_output=True, check=True)
    found = {}
    for path in out.stdout.decode().split("\0"):
        if not path or path == SOURCE or path.startswith("tests/"):
            continue
        with open(os.path.join(root, path), encoding="utf-8") as fh:
            n = len(own_wallets_named(fh.read()))
        if n >= 2:
            found[path] = n
    return found


def main() -> int:
    try:
        found = lists()
    except (OSError, ValueError, SyntaxError, subprocess.CalledProcessError) as e:
        print(f"UNREADABLE {type(e).__name__}")
        return 2
    if not KNOWN.keys() <= found.keys():
        # A known file no longer seen: moved, cleaned up, or the scan reads nothing.
        print(f"UNREADABLE known files without a hit: {', '.join(sorted(KNOWN.keys() - found.keys()))}")
        return 2
    new = sorted(found.keys() - KNOWN.keys())
    for path in new:
        print(f"{path} names {found[path]} of our wallets itself: read OWN_ADDRESSES from {SOURCE}")
    print(len(new))
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main())
