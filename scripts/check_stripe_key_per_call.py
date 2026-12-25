#!/usr/bin/env python3
"""The Stripe key of the API process has one writer (ops DEFEKT-STRIPE-SCHLUESSEL-1223).

stripe.api_key is one value for the whole process. app/billing.py sets it once at
import, and every checkout uses it. Until 23.12.2026 app/reseller_invoice.py
wrote its own test key there, so one test invoice moved all later checkouts to
the Stripe test mode until the next restart.

Read from the source with the AST:

  writer  in app/ stripe.api_key is set at the module level of app/billing.py only
  key     every Stripe call in app/reseller_invoice.py passes api_key=; without it
          the call would fall back to the process key, which is the live one

Last line is STRIPE KEY SET ONCE, or the number of problems. Exit 0, 1, and 2 when
a source cannot be read, billing.py sets no key or the invoice makes no call.
"""
from __future__ import annotations

import ast
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
WRITER = "app/billing.py"
OWN_KEY = "app/reseller_invoice.py"


def _names(tree: ast.AST) -> set[str]:
    """What the stripe module is called in this file."""
    return {"stripe"} | {a.asname for n in ast.walk(tree) if isinstance(n, ast.Import)
                         for a in n.names if a.name == "stripe" and a.asname}


def _is_module(node: ast.AST, names: set[str]) -> bool:
    """stripe, or stripe reached through another module (billing.stripe)."""
    return (isinstance(node, ast.Name) and node.id in names
            or isinstance(node, ast.Attribute) and node.attr == "stripe")


def _writes_key(node: ast.AST, names: set[str]) -> bool:
    if isinstance(node, ast.Attribute):
        return (node.attr == "api_key" and not isinstance(node.ctx, ast.Load)
                and _is_module(node.value, names))
    return (isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("setattr", "delattr")
            and len(node.args) > 1 and _is_module(node.args[0], names)
            and getattr(node.args[1], "value", None) == "api_key")


def _is_stripe_call(node: ast.AST, names: set[str]) -> bool:
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return False
    owner = node.func.value
    while isinstance(owner, ast.Attribute) and not _is_module(owner, names):
        owner = owner.value
    return _is_module(owner, names)


def check_source(rel: str, source: str) -> tuple[list[str], int, int]:
    """Problems, allowed writes of the process key, Stripe calls that need their own key."""
    tree = ast.parse(source)
    names, problems, written, calls = _names(tree), [], 0, 0
    inside = {id(n) for f in ast.walk(tree)
              if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
              for n in ast.walk(f)}
    for node in ast.walk(tree):
        if _writes_key(node, names):
            if rel == WRITER and id(node) not in inside:
                written += 1
            else:
                problems.append(f"{rel}:{node.lineno}: sets stripe.api_key for the whole process")
        if rel == OWN_KEY and _is_stripe_call(node, names):
            calls += 1
            if not any(k.arg == "api_key" for k in node.keywords):
                problems.append(f"{rel}:{node.lineno}: Stripe call without api_key=")
    return problems, written, calls


def check_tree(root: pathlib.Path) -> tuple[list[str], int, int]:
    problems, written, calls = [], 0, 0
    for path in sorted((root / "app").rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if "stripe" in source:
            found, w, c = check_source(path.relative_to(root).as_posix(), source)
            problems += found
            written += w
            calls += c
    return problems, written, calls


def main() -> int:
    try:
        problems, written, calls = check_tree(ROOT)
    except (OSError, SyntaxError, UnicodeDecodeError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    if not written or not calls:
        print(f"UNREADABLE: {WRITER} sets the key {written} times, {OWN_KEY} makes {calls} Stripe calls")
        return 2
    for p in problems:
        print(f"  {p}")
    print(f"key set in {WRITER}: {written}, Stripe calls in {OWN_KEY}: {calls}")
    print(len(problems) if problems else "STRIPE KEY SET ONCE")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
