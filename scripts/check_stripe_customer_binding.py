#!/usr/bin/env python3
"""A Stripe customer is the one bound to the account, or a new one that gets bound
(ops FIX-RESELLER-KUNDE-1223).

Until 23.12.2026 app/reseller_invoice.py took the first Stripe customer with the
reseller's mail address. A mail address in Stripe proves nothing: any API key can
create a customer with any address through POST /billing/checkout. The same
lookup was removed from the checkout on 16.12.2026 (ops BILLING-SLOT-1216); the
reseller invoice was left out then.

Read from the source with the AST:

  lookup  no code calls Customer.list or Customer.search
  bind    every function in app/ that creates a customer also calls
          bind_stripe_customer

Last line is STRIPE CUSTOMERS BOUND TO THEIR ACCOUNT, or the number of problems.
Exit 0, 1, and 2 when a source cannot be read or no customer creation is found.
"""
from __future__ import annotations

import ast
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
FOLDERS = ("app", "agents", "scripts", "monitor")
LOOKUPS = ("list", "search")


def _customer_call(node: ast.AST) -> str | None:
    """The method name of a call on Stripe's customer resource: stripe.Customer.x
    or client.customers.x. None for every other node."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return None
    owner = node.func.value
    name = owner.attr if isinstance(owner, ast.Attribute) else getattr(owner, "id", "")
    return node.func.attr if name in ("Customer", "customers") else None


def _binds(function: ast.AST) -> bool:
    return any(isinstance(n, ast.Call)
               and (getattr(n.func, "attr", None) or getattr(n.func, "id", None)) == "bind_stripe_customer"
               for n in ast.walk(function))


def check_source(rel: str, source: str) -> tuple[list[str], int]:
    """Problems, and how many customer creations in app/ were seen."""
    tree, problems, created = ast.parse(source), [], 0
    functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    for node in ast.walk(tree):
        method = _customer_call(node)
        if method in LOOKUPS:
            problems.append(f"{rel}:{node.lineno}: looks a Stripe customer up with Customer.{method}")
        if method == "create" and rel.startswith("app/"):
            created += 1
            around = [f for f in functions if f.lineno <= node.lineno <= f.end_lineno]
            if not any(_binds(f) for f in around):
                problems.append(f"{rel}:{node.lineno}: creates a Stripe customer without bind_stripe_customer")
    return problems, created


def check_tree(root: pathlib.Path) -> tuple[list[str], int]:
    problems, created = [], 0
    for folder in FOLDERS:
        for path in sorted((root / folder).rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            if "ustomer" in source:
                found, seen = check_source(path.relative_to(root).as_posix(), source)
                problems += found
                created += seen
    return problems, created


def main() -> int:
    try:
        problems, created = check_tree(ROOT)
    except (OSError, SyntaxError, UnicodeDecodeError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    if not created:
        print("UNREADABLE: no Stripe customer creation found in app/")
        return 2
    for p in problems:
        print(f"  {p}")
    print(f"customer creations in app/: {created}")
    print(len(problems) if problems else "STRIPE CUSTOMERS BOUND TO THEIR ACCOUNT")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
