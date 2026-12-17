#!/usr/bin/env python3
"""Every route that issues, signs or records for a DID asks whether it is revoked.

An API key stays valid when the DID behind it is revoked. Until 17.12.2026
POST /credentials/issue, /credentials/renew, /compliance/declaration,
/skill/interaction-proof and /skill/endorse answered 200 for a revoked DID's
own key, and /credentials/verify answered `valid: true` for a credential whose
subject was revoked. Each handler below now calls a guard from
app/revocation_guard.py before it signs, writes, charges or anchors anything.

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
)

# Calls that sign, write, archive, anchor or send.
SIDE_EFFECTS = {
    "issue_and_store_vc", "issue_credential", "sign_credential", "archive",
    "execute", "executemany", "anchor_calldata_for_agents", "anchor_to_base",
    "anchor_for_agents", "schedule_music_anchor", "reputation_feedback_for_agents",
    "create_interaction_proof", "issue_endorsement", "mint_ucan", "insert_prediction",
    "add_task",
}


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


def _post_paths(fn: ast.AST) -> list[str]:
    out = []
    for d in getattr(fn, "decorator_list", []):
        if (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                and d.func.attr == "post" and d.args
                and isinstance(d.args[0], ast.Constant)):
            out.append(d.args[0].value)
    return out


def check(source: str, guarded=GUARDED) -> list[str]:
    """Problems found in ``source``, one line each; empty when all routes hold."""
    tree = ast.parse(source)
    handlers = {}
    for node in tree.body:
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
            for path in _post_paths(node):
                handlers[path] = node
    problems = []
    for path in guarded:
        fn = handlers.get(path)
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
        first = next(((ln, _name(c)) for ln, _, c in calls if _name(c) in SIDE_EFFECTS), None)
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
        print(f"  all {len(GUARDED)} routes ask the revocation guard")
    print(len(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
