#!/usr/bin/env python3
"""Which routes check their caller, read from the handler code.

Two questions, both answered with the AST of each handler and of the helpers
it calls (followed into ``app.*`` up to a fixed depth):

- ``has_check``: does the handler, or a dependency it declares, check the
  caller at all? Counted as a check: an admin dependency, the owner dependency
  from ``app/authz.py``, an admin-key comparison (``compare_digest`` on an
  admin key, or an ``if`` on an admin key that raises 401/403), an admin
  session lookup, or the owner pattern below.
- ``owner_checks``: the owner pattern. A DID resolved from the API key
  (``resolve_did_from_api_key`` or a helper that wraps it) is compared in an
  ``if`` whose branch raises 401 or 403.

``claims_guard`` reads the route's description (docstring, summary,
description) for a statement that the route is for admins, for the owner, or
internal.

Used by tests/test_route_guard_claims.py and tests/test_owner_guard_routes.py.
Run directly, it prints every route whose description claims a guard the code
does not have; the last line is their number.
"""
from __future__ import annotations

import ast
import inspect
import re
import textwrap
from dataclasses import dataclass, field

WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# Dependencies that are a check by themselves.
GUARD_DEPENDENCIES = frozenset({"require_listed_admin", "require_reseller_admin"})

# Calls that resolve the caller's DID from an API key.
RESOLVERS = frozenset({"resolve_did_from_api_key", "caller_did", "require_bound_key"})

# Calls that are an admin check by themselves (session or tiered admin key).
ADMIN_PRIMITIVES = frozenset({"verify_session", "verify_admin"})

FOLLOW_DEPTH = 3

# A description claims a guard when it says who the route is for: "Admin:",
# "Admin only", "admin auth", "Requires X-Admin-Key", "Requires ADMIN_KEY",
# "owner only", "Only the agent's own owner", "Internal:", "internal use". A
# word that merely appears ("the admin dashboard", "internal state",
# "Internal, partner and test registrations") is not a claim, and a negated
# statement ("no admin key required", "not owner-only") is removed before the
# search (CLAUDE.md: a negation is not an affirmation).
_CLAIM_PATTERNS = (
    r"^\s*admin\b",                                   # "Admin: ...", "Admin endpoint"
    r"\badmin[- ]only\b",
    r"\badmin\s+(?:auth|access|key|session|required|or\b)",
    r"\b(?:requires?|needs?)\s+(?:an?\s+|the\s+)?(?:x-admin-key|admin_key|admin)\b",
    r"\bowner[- ]only\b",
    r"\bonly\s+(?:the\s+)?(?:\w+'s\s+)?(?:own\s+)?owner\b",
    r"\b(?:admin|agent)\s+owner\b",
    r"\bor\s+(?:the\s+)?(?:agent\s+)?owner\b",
    r"^\s*internal\s*(?::|-|\u2014|\bonly\b|\buse\b|\bendpoint\b|\broute\b)",
    r"\binternal[- ]only\b",
    r"\bfor\s+internal\s+use\b",
)
_CLAIM = re.compile("|".join(_CLAIM_PATTERNS), re.I | re.M)
_NEGATED = re.compile(
    r"\b(?:no|not|without|never|neither|nor)\s+(?:\w+[\s-]+){0,3}?"
    r"(?:x-admin-key|admin_key|admin|owner|internal)(?:[- ]only)?\b",
    re.I)


def claim_text(route) -> str:
    fn = inspect.unwrap(route.endpoint)
    parts = [inspect.getdoc(fn) or "", route.summary or "", route.description or ""]
    return "\n".join(p for p in parts if p)


def claims_guard(text: str) -> bool:
    return bool(_CLAIM.search(_NEGATED.sub(" ", text or "")))


# --------------------------------------------------------------------------
# AST helpers
# --------------------------------------------------------------------------

def _call_name(call: ast.Call) -> str | None:
    f = call.func
    if isinstance(f, ast.Attribute):
        return f.attr
    if isinstance(f, ast.Name):
        return f.id
    return None


def _parse(fn) -> ast.AST | None:
    try:
        src = textwrap.dedent(inspect.getsource(fn))
    except (OSError, TypeError):
        return None
    try:
        return ast.parse(src)
    except SyntaxError:
        return None


def _resolve(expr: ast.AST, globs: dict):
    if isinstance(expr, ast.Name):
        return globs.get(expr.id)
    if isinstance(expr, ast.Attribute):
        base = _resolve(expr.value, globs)
        return getattr(base, expr.attr, None) if base is not None else None
    return None


def _is_app_function(obj) -> bool:
    obj = inspect.unwrap(obj) if callable(obj) else obj
    return (inspect.isfunction(obj)
            and (getattr(obj, "__module__", "") or "").startswith("app"))


def _raises_denial(stmts: list[ast.stmt]) -> bool:
    """True when ``stmts`` contain ``raise HTTPException(401|403, ...)``."""
    for node in ast.walk(ast.Module(body=stmts, type_ignores=[])):
        if not isinstance(node, ast.Raise) or not isinstance(node.exc, ast.Call):
            continue
        call = node.exc
        if _call_name(call) != "HTTPException":
            continue
        codes = [a for a in call.args[:1]]
        codes += [k.value for k in call.keywords if k.arg == "status_code"]
        for c in codes:
            if isinstance(c, ast.Constant) and c.value in (401, 403):
                return True
    return False


def _resolver_names(tree: ast.AST) -> set[str]:
    """Local names assigned from a resolver call (``x = await resolve...(...)``)."""
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            calls = [c for c in ast.walk(node.value) if isinstance(c, ast.Call)]
            if any(_call_name(c) in RESOLVERS for c in calls):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for t in targets:
                    if isinstance(t, ast.Name):
                        out.add(t.id)
    return out


def _mentions(expr: ast.AST, names: set[str]) -> bool:
    for n in ast.walk(expr):
        if isinstance(n, ast.Name) and n.id in names:
            return True
        if isinstance(n, ast.Call) and _call_name(n) in RESOLVERS:
            return True
    return False


def _has_owner_pattern(tree: ast.AST) -> bool:
    resolved = _resolver_names(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        for cmp in (c for c in ast.walk(node.test) if isinstance(c, ast.Compare)):
            if not any(isinstance(op, (ast.Eq, ast.NotEq, ast.In, ast.NotIn))
                       for op in cmp.ops):
                continue
            if not _mentions(cmp, resolved):
                continue
            if _raises_denial(node.body) or _raises_denial(node.orelse):
                return True
    return False


def _mentions_admin(expr: ast.AST) -> bool:
    for n in ast.walk(expr):
        if isinstance(n, ast.Name) and "admin" in n.id.lower():
            return True
        if isinstance(n, ast.Attribute) and "admin" in n.attr.lower():
            return True
        if isinstance(n, ast.Constant) and isinstance(n.value, str) \
                and "admin" in n.value.lower():
            return True
    return False


def _has_admin_check(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _call_name(node)
            if name in ADMIN_PRIMITIVES:
                return True
            if name == "compare_digest" and any(_mentions_admin(a) for a in node.args):
                return True
        if isinstance(node, ast.If) and _mentions_admin(node.test) \
                and (_raises_denial(node.body) or _raises_denial(node.orelse)):
            return True
    return False


@dataclass
class Analysis:
    owner: bool = False
    admin: bool = False
    seen: set = field(default_factory=set)


def _analyse(fn, depth: int, acc: Analysis) -> None:
    fn = inspect.unwrap(fn)
    key = (getattr(fn, "__module__", ""), getattr(fn, "__qualname__", repr(fn)))
    if key in acc.seen:
        return
    acc.seen.add(key)
    tree = _parse(fn)
    if tree is None:
        return
    acc.owner = acc.owner or _has_owner_pattern(tree)
    acc.admin = acc.admin or _has_admin_check(tree)
    if depth <= 0 or (acc.owner and acc.admin):
        return
    globs = getattr(fn, "__globals__", {})
    for call in (c for c in ast.walk(tree) if isinstance(c, ast.Call)):
        target = _resolve(call.func, globs)
        if target is not None and _is_app_function(target):
            _analyse(target, depth - 1, acc)


def _dependency_calls(dependant) -> list:
    out = []
    for dep in dependant.dependencies:
        if dep.call is not None:
            out.append(dep.call)
        out.extend(_dependency_calls(dep))
    return out


def uses_owner_guard(route) -> bool:
    return any(getattr(c, "is_owner_guard", False)
               for c in _dependency_calls(route.dependant))


def analyse(route) -> Analysis:
    acc = Analysis()
    _analyse(route.endpoint, FOLLOW_DEPTH, acc)
    for call in _dependency_calls(route.dependant):
        if getattr(call, "is_owner_guard", False):
            acc.owner = True
        elif getattr(call, "__name__", "") in GUARD_DEPENDENCIES:
            acc.admin = True
        elif _is_app_function(call):
            _analyse(call, FOLLOW_DEPTH, acc)
    return acc


def has_check(route) -> bool:
    a = analyse(route)
    return a.owner or a.admin


def owner_checks(route) -> bool:
    return analyse(route).owner


def api_routes(app):
    """(method, path, route) for every APIRoute, one entry per method."""
    from fastapi.routing import APIRoute
    out = []
    for r in app.routes:
        if isinstance(r, APIRoute):
            for m in sorted(r.methods):
                out.append((m, r.path, r))
    return out


def unchecked_claims(app) -> list[str]:
    """``METHOD path`` for each route whose description claims a guard the code lacks."""
    return [f"{m} {p}" for m, p, r in api_routes(app)
            if claims_guard(claim_text(r)) and not has_check(r)]


if __name__ == "__main__":  # pragma: no cover - manual use
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from app.main import app as _app
    found = unchecked_claims(_app)
    for line in found:
        print(line)
    print(len(found))
