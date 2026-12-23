#!/usr/bin/env python3
"""The public OpenAPI schema names public routes only (ops FIX-ASVS-7, ASVS V13.4.5).

Until 23.12.2026 /openapi.json, and with it /docs, listed 38 paths under /admin
with their parameters, plus the admin-key routes that live under a public
prefix (/swarm/seed, /violation/record, /vc/ipr/admin/*).

A schema path is public when its first segment stands in PUBLIC_PREFIXES and no
segment is in INTERNAL_SEGMENTS. PUBLIC_PREFIXES is a positive list: a route
under a new prefix turns this red until somebody decides whether it is public.

Read from app/ with the AST, for every route registration:

  prefix    a route that is not public by the rule above carries
            include_in_schema=False, on the route or on its APIRouter
  gate      so does a route that refuses every caller without the admin key or
            an admin session, whatever its path. A route that also serves the
            owner of a DID (POST /identity/revoke) stays in the schema.

With --live BASE, /openapi.json of the running API is read too: every path has
to be public, and no operation may be one the AST found to be admin-only.

Last line is OPENAPI PUBLIC ONLY, or the number of problems. Exit 0, 1, and 2
when a source or the API cannot be read, or when no route was found.
"""
from __future__ import annotations

import argparse
import ast
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]

PUBLIC_PREFIXES = frozenset("""
    .well-known a2a aae ads agent agents anchors api attestations auth aws badge
    billing board caep canary compliance contact credentials credits delegation
    enforce evidence extendedAgentCard guard health identity interaction join
    jsonrpc molcheck music operators payment prediction proof reputation
    reseller resolve sitemap.xml skill skills sports stats status-lists swarm
    trust v1 vc
    violation wallet webhooks x402
""".split())
INTERNAL_SEGMENTS = frozenset({"admin", "internal"})

# Files whose routes are not part of the app behind api.moltrust.ch.
OTHER_APP = {
    "app/main_dev.py": "the local development app",
    "app/explorer/routes.py": "mounted by app/main_dev.py only",
}

LISTS_METHODS = {"api_route", "add_api_route"}
METHODS = {"get", "post", "put", "patch", "delete"} | LISTS_METHODS
ADMIN_HEADER = "x-admin-key"
# Calls that raise for everybody without an admin session or key.
ADMIN_GUARDS = {"_get_admin_session", "verify_admin", "require_listed_admin",
                "require_reseller_admin"}


def is_public(path: str) -> bool:
    segments = [s for s in path.split("/") if s]
    return (bool(segments) and segments[0] in PUBLIC_PREFIXES
            and not INTERNAL_SEGMENTS.intersection(segments))


def _name(node: ast.AST) -> str:
    return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")


def _hidden(call: ast.Call) -> bool:
    return any(k.arg == "include_in_schema" and isinstance(k.value, ast.Constant)
               and k.value.value is False for k in call.keywords)


def _routers(tree: ast.AST) -> dict[str, tuple[str, bool]]:
    """name -> (prefix, hidden) of every APIRouter assigned in the file."""
    out = {}
    for n in ast.walk(tree):
        if (isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                and _name(n.value.func) == "APIRouter"):
            prefix = next((k.value.value for k in n.value.keywords
                           if k.arg == "prefix" and isinstance(k.value, ast.Constant)), "")
            for t in n.targets:
                out[_name(t)] = (prefix, _hidden(n.value))
    return out


def _unconditional(body: list) -> list:
    """Statements every request passes: the body, `with` and `try`, no branches."""
    out = []
    for s in body:
        out.append(s)
        if isinstance(s, (ast.With, ast.AsyncWith, ast.Try)):
            out += _unconditional(s.body)
    return out


def admin_only(fn) -> bool:
    """True when the handler refuses every caller without admin credentials."""
    args = fn.args
    for default in [*args.defaults, *(d for d in args.kw_defaults if d)]:
        if (isinstance(default, ast.Call) and _name(default.func) == "Depends"
                and any(_name(a) in ADMIN_GUARDS for a in default.args)):
            return True
    keys = set()
    for s in _unconditional(fn.body):
        if isinstance(s, (ast.Expr, ast.Assign, ast.AnnAssign)) and s.value is not None:
            if any(isinstance(c, ast.Call) and _name(c.func) in ADMIN_GUARDS
                   for c in ast.walk(s.value)):
                return True
        if isinstance(s, ast.Assign) and any(
                isinstance(c, ast.Constant) and isinstance(c.value, str)
                and c.value.lower() == ADMIN_HEADER for c in ast.walk(s.value)):
            keys |= {_name(t) for t in s.targets}
        if (isinstance(s, ast.If) and s.body and isinstance(s.body[-1], ast.Raise)
                and any(isinstance(n, ast.Name) and n.id in keys for n in ast.walk(s.test))):
            return True
    return False


def _operations(call: ast.AST, routers: dict):
    """(METHOD, path, hidden) of one route registration with a literal path."""
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
            and call.func.attr in METHODS and call.args
            and isinstance(call.args[0], ast.Constant)
            and isinstance(call.args[0].value, str)):
        return
    prefix, router_hidden = routers.get(_name(call.func.value), ("", False))
    # The schema writes {uri:path} as {uri}.
    path = re.sub(r"\{(\w+):\w+\}", r"{\1}", prefix + call.args[0].value)
    methods = [call.func.attr.upper()]
    if call.func.attr in LISTS_METHODS:
        methods = [e.value for k in call.keywords if k.arg == "methods"
                   for e in getattr(k.value, "elts", [])
                   if isinstance(e, ast.Constant)] or ["GET"]
    for m in methods:
        yield m, path, router_hidden or _hidden(call)


def routes(source: str):
    """(METHOD, path, line, hidden, admin_only) for every route registration.

    A computed path (app/molcheck.py mounts a table) is not visible here; the
    generated schema is checked by tests/test_check_openapi_public.py and --live.
    """
    tree = ast.parse(source)
    routers = _routers(tree)
    functions = {n.name: n for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in n.decorator_list:
                for m, path, hidden in _operations(d, routers):
                    yield m, path, d.lineno, hidden, admin_only(n)
        elif (isinstance(n, ast.Call) and _name(n.func) == "add_api_route"
                and len(n.args) > 1):
            handler = functions.get(_name(n.args[1]))
            for m, path, hidden in _operations(n, routers):
                yield (m, path, n.lineno, hidden,
                       handler is not None and admin_only(handler))


def check_source(rel: str, source: str) -> tuple[list[str], set, int]:
    """Problems of one file, its admin-only operations, and the routes seen."""
    problems, admin, seen = [], set(), 0
    for method, path, line, hidden, gated in routes(source):
        seen += 1
        if gated:
            admin.add((method, path))
        if hidden:
            continue
        if not is_public(path):
            problems.append(f"{rel}:{line} {method} {path}: not under a public prefix, "
                            "needs include_in_schema=False")
        elif gated:
            problems.append(f"{rel}:{line} {method} {path}: admin-only, "
                            "needs include_in_schema=False")
    return problems, admin, seen


def check_tree(root: pathlib.Path) -> tuple[list[str], set, int]:
    problems, admin, seen = [], set(), 0
    for p in sorted((root / "app").rglob("*.py")):
        rel = p.relative_to(root).as_posix()
        if rel in OTHER_APP:
            continue
        found, gated, n = check_source(rel, p.read_text(encoding="utf-8"))
        problems += found
        admin |= gated
        seen += n
    return problems, admin, seen


def check_schema(schema: dict, admin: set) -> list[str]:
    """Problems of a generated schema: paths not public, admin-only operations."""
    problems = []
    for path, ops in sorted(schema["paths"].items()):
        if not is_public(path):
            problems.append(f"schema: {path} is not a public path")
            continue
        problems += [f"schema: {m.upper()} {path} is admin-only"
                     for m in ops if (m.upper(), path) in admin]
    return problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--live", metavar="BASE", help="also read /openapi.json at this address")
    a = ap.parse_args(argv)
    try:
        problems, admin, seen = check_tree(ROOT)
        if not seen or not admin:
            print("UNREADABLE: no routes, or no admin-only route, found under app/")
            return 2
        if a.live:
            import httpx
            r = httpx.get(a.live.rstrip("/") + "/openapi.json", timeout=20)
            r.raise_for_status()
            schema = r.json()
            if not schema["paths"]:
                print("UNREADABLE: the live schema names no path")
                return 2
            problems += check_schema(schema, admin)
    except (OSError, SyntaxError, KeyError, ValueError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    except Exception as exc:
        if type(exc).__module__.split(".")[0] != "httpx":
            raise
        print(f"UNREADABLE: {type(exc).__name__}")
        return 2
    for p in problems:
        print(f"  {p}")
    print(len(problems) if problems else "OPENAPI PUBLIC ONLY")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
