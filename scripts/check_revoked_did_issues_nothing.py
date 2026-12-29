#!/usr/bin/env python3
"""Every route that issues, signs or records for a DID asks whether it is revoked.

An API key stays valid when the DID behind it is revoked. Until 17.12.2026
POST /credentials/issue, /credentials/renew, /compliance/declaration,
/skill/interaction-proof and /skill/endorse answered 200 for a revoked DID's
own key, and /credentials/verify answered `valid: true` for a credential whose
subject was revoked. Each handler below now calls a guard from
app/revocation_guard.py before it signs, writes, charges or anchors anything.

Since 23.12.2026 (ops FIX-WIDERRUF-REST-1217) the list also holds the routes the
first fix left open: /vc/aae/submit on the API-key path, /compliance/assess,
/compliance/incident, /vc/aae/evaluate for an envelope whose issuer is revoked,
and GET /music/verify. An INSERT, UPDATE or DELETE counts as a write whatever
method runs it; /compliance/incident inserts through fetchval.

Since 29.12.2026 (ops FIX-WIDERRUF-ANZEIGE-1223) it also holds the routes that tie
a new identifier to a DID (/identity/bind, /identity/bridge, /identity/bridge-simple,
/identity/spiffe/bind) and /enforce/check-with-evidence, which signs a receipt.

This check reads app/main.py with the AST (nothing is imported or executed),
finds each handler by its route and confirms that a guard call is there and
comes before the first call with a side effect. A refactor that drops the
guard, moves a write above it, or renames the route turns this red.

Prints one line per finding and the count last, which is what
scripts/selftest.py reads. Exit 0 with none, 1 with some, 2 when app/main.py
cannot be read.
"""
from __future__ import annotations

import ast
import os
import re
import sys

# Calls that count as the revocation guard: the functions of
# app/revocation_guard.py (called as `_revocation_guard.<name>`) and
# did_revoked_refusal in app/main.py, which delegates there.
GUARD_ATTRS = {"refusal", "refuse_revoked", "refuse_revoked_key", "subject_revocation"}
GUARD_NAMES = {"did_revoked_refusal"}

# POST routes that issue, sign or record something for a DID, or write a row a
# score counts.
GUARDED = (
    "/credentials/issue",
    "/credentials/renew",
    "/credentials/track-record",
    "/credentials/verify",
    "/compliance/declaration",
    "/skill/interaction-proof",
    "/skill/endorse",
    "/reputation/rate",
    "/identity/import-score",
    "/delegation/create",
    "/delegation/configure",
    "/music/credential/issue",
    "/sports/predictions/commit",
    "/sports/signals/register",
    "/sports/fantasy/lineups/commit",
    "/identity/erc8004/validate",
    "/anchors/batch",
    "/vc/aae/submit",
    "/vc/aae/evaluate",
    "/compliance/assess",
    "/compliance/incident",
    "/identity/bind",
    "/identity/bridge",
    "/identity/bridge-simple",
    "/identity/spiffe/bind",
    "/enforce/check-with-evidence",
)

# GET routes that answer whether a credential is valid.
GUARDED_GET = (
    "/music/verify/{credential_id}",
)

# Routes that must also ask about another party: {path: role}. The role is the
# key in the `parties` mapping the guard is called with.
REQUIRED_ROLES = {
    "/vc/aae/evaluate": "issuer",
    # The admin key binds for a DID that is not the caller's.
    "/identity/spiffe/bind": "subject",
}

# Calls that sign, write, archive, anchor or send.
SIDE_EFFECTS = {
    "issue_and_store_vc", "issue_credential", "sign_credential", "archive",
    "execute", "executemany", "anchor_calldata_for_agents", "anchor_to_base",
    "anchor_for_agents", "schedule_music_anchor", "reputation_feedback_for_agents",
    "create_interaction_proof", "issue_endorsement", "mint_ucan", "insert_prediction",
    "add_task", "verify_aae_jws", "persist_envelope", "evaluate_envelope",
    "issue",  # app/enforcement/receipt.py: signs the receipt
}

_WRITE_SQL = re.compile(r"\s*(INSERT|UPDATE|DELETE)\b", re.IGNORECASE)


def _name(call: ast.Call) -> str | None:
    f = call.func
    if isinstance(f, ast.Attribute):
        return f.attr
    if isinstance(f, ast.Name):
        return f.id
    return None


def _is_guard(call: ast.Call) -> bool:
    f = call.func
    if isinstance(f, ast.Name):
        return f.id in GUARD_NAMES
    return (isinstance(f, ast.Attribute) and f.attr in GUARD_ATTRS
            and isinstance(f.value, ast.Name) and f.value.id == "_revocation_guard")


def _side_effect(call: ast.Call) -> str | None:
    """What makes this call a side effect: its name, or the SQL verb it runs."""
    name = _name(call)
    if name in SIDE_EFFECTS:
        return name
    for arg in call.args:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            verb = _WRITE_SQL.match(arg.value)
            if verb:
                return f"{name} {verb.group(1).upper()}"
    return None


def _asks_about(call: ast.Call, role: str) -> bool:
    values = [*call.args, *(k.value for k in call.keywords)]
    return any(isinstance(k, ast.Constant) and k.value == role
               for v in values if isinstance(v, ast.Dict) for k in v.keys)


def _paths(fn: ast.AST, method: str) -> list[str]:
    out = []
    for d in getattr(fn, "decorator_list", []):
        if (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                and d.func.attr == method and d.args
                and isinstance(d.args[0], ast.Constant)):
            out.append(d.args[0].value)
    return out


def check(source: str, guarded=None, guarded_get=None, roles=None) -> list[str]:
    """Problems found in ``source``, one line each; empty when all routes hold.

    Without arguments the lists of this module apply; a caller that names its own
    routes gets only those.
    """
    if guarded is None and guarded_get is None:
        guarded, guarded_get, roles = GUARDED, GUARDED_GET, REQUIRED_ROLES
    roles = roles or {}
    tree = ast.parse(source)
    handlers = {}
    for node in tree.body:
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
            for method in ("post", "get"):
                for path in _paths(node, method):
                    handlers[(method, path)] = node
    problems = []
    for method, path in ([("post", p) for p in guarded or ()]
                         + [("get", p) for p in guarded_get or ()]):
        fn = handlers.get((method, path))
        if fn is None:
            problems.append(f"{path}: handler not found")
            continue
        calls = sorted(
            ((c.lineno, c.col_offset, c) for c in ast.walk(fn) if isinstance(c, ast.Call)),
            key=lambda x: (x[0], x[1]))
        guard_at = next((ln for ln, _, c in calls if _is_guard(c)), None)
        if guard_at is None:
            problems.append(f"{path} ({fn.name}): no revocation guard")
            continue
        role = roles.get(path)
        if role:
            guard_at = next((ln for ln, _, c in calls if _is_guard(c) and _asks_about(c, role)),
                            None)
            if guard_at is None:
                problems.append(f"{path} ({fn.name}): the guard is not asked about the {role}")
                continue
        first = next(((ln, what) for ln, _, c in calls if (what := _side_effect(c))), None)
        if first and first[0] < guard_at:
            problems.append(f"{path} ({fn.name}): {first[1]} at line {first[0]} "
                            f"runs before the revocation guard at line {guard_at}")
    return problems


def main() -> int:
    root = os.environ.get("MOLTRUST_ROOT",
                          os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    try:
        with open(os.path.join(root, "app", "main.py"), encoding="utf-8") as fh:
            source = fh.read()
        problems = check(source)
    except (OSError, SyntaxError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    for p in problems:
        print(f"  UNGUARDED {p}")
    if not problems:
        print(f"  all {len(GUARDED) + len(GUARDED_GET)} routes ask the revocation guard")
    print(len(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
