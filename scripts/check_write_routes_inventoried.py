#!/usr/bin/env python3
"""Every write route of the app is classified in config/write_routes.json.

Class K3 (ops KLASSEN-SWEEP-1219, 19.12.2026): a route that writes state has
to authenticate the caller and tie the write to that caller. Earlier checks
looked only at routes somebody had already listed, so a new route that claimed
no guard was never looked at. This check starts from the app instead:

  * every POST, PUT, PATCH and DELETE in ``app.routes`` (decorators,
    ``add_api_route`` and mounted Starlette routes alike) needs an entry;
  * an entry whose route is gone is stale, unless it says why the route may be
    absent (``optional``: mounted only outside production, or only with an
    optional package);
  * class A (authenticated, bound to the caller) and class D (admin or
    internal credential) name the helpers that do it in ``auth``, and every
    one of them has to be reachable from the handler: a dependency, or a call
    in the handler or in a function it calls, two levels deep. ``str:NAME``
    stands for a string literal, e.g. the ADMIN_KEY variable name;
  * C-public (open by intent) and R (no persistent write for the caller) need
    a ``reason``; C-public may name ``evidence`` (signature or password check)
    that is checked the same way;
  * verify_api_key_or_did takes a bare X-MolTrust-DID header as
    self-identification and counts as authentication only on the routes its
    docstring names (SELF_ID_ROUTES).

What it does not prove: that the owner comparison itself is correct. A names
the helper; the behaviour tests of each route show the 403.

Exit 0 when the inventory matches, 1 with problems (one per line, the count
last), 2 when the app or the inventory cannot be read.
"""
from __future__ import annotations

import ast
import inspect
import json
import os
import sys
import textwrap

WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")
CLASSES = ("A", "C-public", "D", "R")

# Helpers that authenticate a caller and resolve or check whom the write is for.
AUTH_HELPERS = {
    "verify_api_key": "X-API-Key known to the registry",
    "verify_api_key_or_signature": "X-API-Key or an RFC 9421 signature by the DID",
    "verify_api_key_or_did": "self-identification, SELF_ID_ROUTES only",
    "_require_key": "billing: X-API-Key required",
    "_account_for_key": "billing: the key's own account",
    "account_for": "evidence quota: the key's own account",
    "_require_api_key": "caep / canary: X-API-Key required",
    "_key": "caep subscriptions: X-API-Key required",
    "require_reseller": "reseller session token",
    "require_agent_consent": "the agent's own key before it is bound to a reseller",
    "require_bound_key": "an API key with an agent behind it (app/sign_guard.py)",
    "resolve_did_from_api_key": "owner DID of the presented key",
    "_require_did_owner_or_admin": "owner or admin (app/sign_guard.py)",
    "_require_operator_self": "operator DID is the caller",
    "create_interaction_proof": "resolves the key in the body to its owner DID",
    "issue_endorsement": "resolves the key in the body to its owner DID",
}

# Credentials that only admins or internal callers hold.
ADMIN_HELPERS = {
    "require_listed_admin": "admin session (reseller admin)",
    "require_reseller_admin": "elevated admin session (reseller admin)",
    "_get_admin_session": "admin session",
    "compare_digest": "constant-time comparison, together with the credential name",
    "str:ADMIN_KEY": "the ADMIN_KEY variable",
    "str:partner": "partner-tier API key",
    "same_host_only": "loopback peer without proxy headers (app/credential_revocation.py)",
}

# Checks that make an open route safe to call by anyone.
EVIDENCE_HELPERS = {
    "construct_event": "Stripe webhook signature",
    "compare_digest": "HMAC or shared secret, constant time",
    "_resolve_customer": "AWS Marketplace ResolveCustomer",
    "verify_challenge": "server challenge",
    "verify_pow": "proof of work",
    "verify_pop": "proof of possession of the key",
    "verify_password": "admin password",
    "_authenticate": "reseller password",
    "change_password": "reseller password, checked before the change",
}

# The routes on which a bare X-MolTrust-DID header may identify the caller
# (docstring of verify_api_key_or_did in app/main.py; /molcheck/foreign/check
# since #1280, app/foreign_proof/decision_routes.py, same receipt count).
SELF_ID_ROUTES = {
    "POST /molcheck/foreign/check",
    "POST /vc/aae/challenge",
    "POST /enforce/check",
    "POST /enforce/check-with-evidence",
    "POST /enforce/ratify",
}

FOLLOW_DEPTH = 2

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INVENTORY = os.path.join(_ROOT, "config", "write_routes.json")


def load_inventory(path: str = INVENTORY) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)["routes"]


def write_routes(app) -> dict:
    """``"METHOD path" -> route`` for every write method the app serves."""
    out = {}
    _collect(getattr(app, "routes", ()), "", out, 0)
    return out


def _collect(routes, prefix: str, out: dict, depth: int) -> None:
    # Included routers may sit in the table as one nested entry (a mount or an
    # included-router object) instead of being flattened into it; read through.
    if depth > 8:
        raise ValueError("route table nested deeper than 8 levels")
    for route in routes:
        methods = getattr(route, "methods", None)
        path = getattr(route, "path", None) or ""
        if methods and path:
            full = path if (not prefix or path.startswith(prefix)) else prefix + path
            for m in methods:
                if m.upper() in WRITE_METHODS:
                    out[f"{m.upper()} {full}"] = route
            continue
        inner, sub = _nested(route)
        if inner:
            sub = sub or path
            nested = sub if sub.startswith(prefix) else prefix + sub
            _collect(inner, nested, out, depth + 1)


def _nested(entry):
    """The routes and the path prefix of a nested table entry, whatever the
    attribute names (FastAPI's _IncludedRouter, Starlette's Mount)."""
    attrs = {}
    for name in dir(entry):
        if name.startswith("__"):
            continue
        try:
            attrs[name] = getattr(entry, name)
        except Exception:  # noqa: BLE001 - a property that cannot be read is not a table
            continue
    prefix = ""
    for name, val in attrs.items():
        if "prefix" in name.lower() and isinstance(val, str):
            prefix = val
            break
    for name, val in attrs.items():
        if isinstance(val, (list, tuple)) and val and any(
                getattr(r, "path", None) is not None or hasattr(r, "routes") for r in val):
            return list(val), prefix
    for name, val in attrs.items():
        if val is entry or callable(val) and not hasattr(val, "routes"):
            continue
        inner = getattr(val, "routes", None)
        if isinstance(inner, (list, tuple)) and inner:
            if not prefix:
                prefix = getattr(val, "prefix", "") or ""
            return list(inner), prefix
    return [], prefix


def _call_name(call: ast.Call):
    f = call.func
    if isinstance(f, ast.Attribute):
        return f.attr
    if isinstance(f, ast.Name):
        return f.id
    return None


def _resolve(call: ast.Call, glb: dict):
    """The function object a call names, if it can be found from globals."""
    f = call.func
    if isinstance(f, ast.Name):
        return glb.get(f.id)
    if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
        base = glb.get(f.value.id)
        return getattr(base, f.attr, None) if base is not None else None
    return None


def _names_in(fn, depth: int, seen: set, acc: set) -> None:
    """Call names and string literals in ``fn`` and in what it calls."""
    try:
        fn = inspect.unwrap(fn)
    except ValueError:
        return
    if not (inspect.isfunction(fn) or inspect.ismethod(fn)) or id(fn) in seen:
        return
    seen.add(id(fn))
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    except (OSError, TypeError, SyntaxError, IndentationError):
        return
    glb = getattr(fn, "__globals__", {})
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            acc.add("str:" + node.value)
        if isinstance(node, ast.Call):
            name = _call_name(node)
            if name:
                acc.add(name)
            if depth > 0:
                target = _resolve(node, glb)
                if target is not None and callable(target):
                    _names_in(target, depth - 1, seen, acc)


def _dependency_calls(dependant, out: list) -> None:
    for dep in getattr(dependant, "dependencies", None) or ():
        if getattr(dep, "call", None) is not None:
            out.append(dep.call)
        _dependency_calls(dep, out)


def reachable(route) -> set:
    """Everything the handler of ``route`` depends on or calls, by name."""
    acc: set = set()
    seen: set = set()
    calls: list = []
    _dependency_calls(getattr(route, "dependant", None), calls)
    for c in calls:
        name = getattr(c, "__name__", None)
        if name:
            acc.add(name)
        _names_in(c, FOLLOW_DEPTH - 1, seen, acc)
    endpoint = getattr(route, "endpoint", None)
    if endpoint is not None:
        _names_in(endpoint, FOLLOW_DEPTH, seen, acc)
    return acc


def check(routes: dict, inventory: dict) -> list:
    """Problems, one line each; empty when app and inventory agree."""
    problems = []
    for key in sorted(set(routes) - set(inventory)):
        problems.append(f"{key}: write route without classification in config/write_routes.json")
    for key in sorted(set(inventory) - set(routes)):
        if not inventory[key].get("optional"):
            problems.append(f"{key}: stale entry, the app has no such route")
    for key in sorted(set(inventory) & set(routes)):
        entry = inventory[key]
        cls = entry.get("class")
        if cls not in CLASSES:
            problems.append(f"{key}: class {cls!r} is not one of {', '.join(CLASSES)}")
            continue
        if cls in ("C-public", "R") and not (entry.get("reason") or "").strip():
            problems.append(f"{key}: class {cls} needs a reason")
        wanted = list(entry.get("auth") or ())
        registry = AUTH_HELPERS if cls == "A" else ADMIN_HELPERS
        if cls in ("A", "D"):
            if not wanted:
                problems.append(f"{key}: class {cls} names no auth helper")
                continue
        elif wanted:
            problems.append(f"{key}: class {cls} names auth helpers; it is A or D then")
            continue
        evidence = list(entry.get("evidence") or ())
        if evidence and cls != "C-public":
            problems.append(f"{key}: evidence is for C-public entries")
        for name in wanted:
            if name not in registry:
                problems.append(f"{key}: {name} is not a recognised class {cls} helper")
        for name in evidence:
            if name not in EVIDENCE_HELPERS:
                problems.append(f"{key}: {name} is not a recognised evidence check")
        if "verify_api_key_or_did" in wanted and key not in SELF_ID_ROUTES:
            problems.append(f"{key}: verify_api_key_or_did authenticates only on SELF_ID_ROUTES")
        needed = [n for n in wanted if n in registry] + \
                 [n for n in evidence if n in EVIDENCE_HELPERS]
        if needed:
            found = reachable(routes[key])
            for name in needed:
                if name not in found:
                    problems.append(f"{key}: {name} is not reached from the handler")
    return problems


def main() -> int:
    try:
        sys.path.insert(0, _ROOT)
        from app.main import app
        problems = check(write_routes(app), load_inventory())
    except (OSError, ValueError, KeyError, ImportError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    for p in problems:
        print(f"  {p}")
    if problems:
        odd = [r for r in app.routes if not getattr(r, "methods", None)]
        kinds = sorted({type(r).__name__ for r in odd})
        print(f"  (route table entries without methods: {', '.join(kinds) or 'none'})")
        if odd:
            names = [n for n in dir(odd[0]) if not n.startswith("__")]
            print(f"  (attributes of the first one: {', '.join(names)})")
    print(len(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
