#!/usr/bin/env python3
"""Every function that grants credits to a fresh registration pays the Sybil cost.

FREE_REGISTRATION_CREDITS is spendable. POST /identity/register says why it
therefore carries three gates: the per-key backoff `check_registration_rate`,
a DID cap per anonymized network and a DID cap per non-public email domain.
The two caps count rows that the route itself writes, `registration_ip` on
`agents` and a row in `email_path_registrations`. POST
/identity/erc8004/register granted the same 100 credits with none of the
three and stored no `registration_ip`, so the caps of the other route could
not see its rows either (reported by kta1kri, 19.12.2026, ops
DEFEKT-API-1219-2).

This check reads app/ with the AST and lists every call to `grant_credits`.
The function around each call must either

- call `check_registration_rate`, `_credited_registration_gate` and
  `_record_credited_registration`, the gate on a line above the grant, and
  write `registration_ip` in every `INSERT INTO agents` it holds, or
- stand in EXEMPT with its reason.

A grant at module level is a finding. A new grant site outside EXEMPT that
does not pay the cost turns this red, whatever amount it grants: the list is
a positive list on purpose, so a new faucet cannot slip in under another
constant. An EXEMPT entry that matches no grant any more is a finding too.

Last line is the number of findings. Exit 0 with none, 1 with some, 2 when a
file cannot be read.
"""
from __future__ import annotations

import ast
import os
import sys

GRANT = "grant_credits"
RATE = "check_registration_rate"
GATE = "_credited_registration_gate"
RECORD = "_record_credited_registration"
DIRS = ("app",)
MODULE = "<module>"

# (path, function) -> reason. Each is a grant that is not a free credit for a
# self-service registration.
EXEMPT = {
    ("app/credits.py", "grant_credits"):
        "the primitive itself; its callers are checked",
    ("app/billing.py", "_grant_monthly_credits"):
        "credits of a paid subscription, granted per paid invoice",
    ("app/main.py", "credits_deposit"):
        "credits bought with a verified USDC deposit",
    ("app/main.py", "register_batch"):
        "admin-only (ADMIN_KEY), not reachable with a self-service key",
    ("app/reviewer_access.py", "claim_reviewer_access"):
        "needs a one-time code mailed to a listed catalog domain, has its own cap "
        "per domain, and its credits cannot be transferred",
}


def _name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _calls(fn: ast.AST) -> dict[str, list[int]]:
    """Name of every called function in fn -> the lines it is called on."""
    out: dict[str, list[int]] = {}
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            n = _name(node.func)
            if n:
                out.setdefault(n, []).append(node.lineno)
    return out


def _agent_inserts(fn: ast.AST) -> list[tuple[int, str]]:
    """Every string constant in fn that inserts into agents."""
    out = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            s = " ".join(node.value.split()).upper()
            if s.startswith("INSERT INTO AGENTS "):
                out.append((node.lineno, node.value))
    return out


def _functions(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node


def check_source(rel: str, src: str) -> tuple[list[str], set[tuple[str, str]]]:
    """Findings for one file, and the EXEMPT keys that matched a grant."""
    tree = ast.parse(src, filename=rel)
    findings: list[str] = []
    used: set[tuple[str, str]] = set()
    inside: set[int] = set()
    for fn in _functions(tree):
        calls = _calls(fn)
        own = fn.name == GRANT and rel == "app/credits.py"
        if GRANT not in calls and not own:
            continue
        # Nested functions are walked on their own too; lines seen here are
        # not reported again as module level.
        inside.update(calls.get(GRANT, []))
        key = (rel, fn.name)
        if key in EXEMPT:
            used.add(key)
            continue
        if GRANT not in calls:
            continue
        first_grant = min(calls[GRANT])
        where = f"{rel}:{first_grant} {fn.name}"
        for need in (RATE, GATE, RECORD):
            if need not in calls:
                findings.append(f"{where}: grants credits without {need}")
        if GATE in calls and min(calls[GATE]) > first_grant:
            findings.append(f"{where}: {GATE} only below the grant")
        for line, sql in _agent_inserts(fn):
            if "registration_ip" not in sql:
                findings.append(f"{rel}:{line} {fn.name}: INSERT INTO agents without registration_ip")
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _name(node.func) == GRANT and node.lineno not in inside:
            findings.append(f"{rel}:{node.lineno} {MODULE}: grants credits outside a function")
    return findings, used


def main(root: str = ".") -> int:
    findings: list[str] = []
    used: set[tuple[str, str]] = set()
    for d in DIRS:
        for base, _dirs, files in os.walk(os.path.join(root, d)):
            for f in sorted(files):
                if not f.endswith(".py"):
                    continue
                path = os.path.join(base, f)
                rel = os.path.relpath(path, root).replace(os.sep, "/")
                try:
                    with open(path, encoding="utf-8") as fh:
                        src = fh.read()
                    got, u = check_source(rel, src)
                except (OSError, SyntaxError, UnicodeDecodeError) as e:
                    print(f"{rel}: cannot read: {type(e).__name__}: {e}")
                    print("unreadable")
                    return 2
                findings += got
                used |= u
    for key in sorted(set(EXEMPT) - used):
        findings.append(f"{key[0]} {key[1]}: EXEMPT entry matches no grant ({EXEMPT[key]})")
    for line in findings:
        print(line)
    print(len(findings))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "."))
