#!/usr/bin/env python3
"""The limits of a registration are counted under a lock that lasts until the
agent is written (ops FIX-REGISTER-RENNEN-1225).

The register routes refuse a name used in the last 24 hours, a third agent per
network and a third agent per confirmed mail domain. Until 25.12.2026 they
counted first and wrote later, so calls in flight together all read the count
from before any of them and all passed.

Read from app/ with the AST:

  count   a statement that counts agents or email_path_registrations by name,
          network or mail domain stands below a call of _registration_lock in
          the same function (such a function is called a gate here)
  held    a gate is called inside a `.transaction()` block, and that block
          inserts the agent below it; outside of one the lock is gone at once
  record  the row the domain limit counts is written in that block too
  routes  every route in ROUTES calls the gates listed for it

Not seen: a count put together from pieces at run time.

Last line is REGISTRATION LIMITS LOCKED, or the number of problems. Exit 0, 1,
and 2 when a source cannot be read or no gate was found.
"""
from __future__ import annotations

import ast
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
FUNC = (ast.FunctionDef, ast.AsyncFunctionDef)
LOCK = "_registration_lock"
NAME, CREDITED, RECORD = "_name_gate", "_credited_registration_gate", "_record_credited_registration"

ROUTES = {
    ("app/main.py", "register_agent"): {NAME, CREDITED},
    ("app/main.py", "erc8004_dual_register"): {NAME, CREDITED},
    # Grants no credits, so it has the check of the name only.
    ("app/main.py", "register_agent_pop"): {NAME},
}

_COUNT = re.compile(
    r"\bCOUNT\s*\(.*\bFROM\s+(?:public\.)?(?:agents|email_path_registrations)\b.*\bWHERE\b"
    r".*\b(?:display_name|registration_ip|email_domain)\s*=\s*\$\d", re.I | re.S)
_INSERT = re.compile(r"\bINSERT\s+INTO\s+(?:public\.)?agents\b", re.I)


def _called(node: ast.AST) -> str:
    if not isinstance(node, ast.Call):
        return ""
    return node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")


def _calls(node: ast.AST, name: str) -> list:
    return [n.lineno for n in ast.walk(node) if _called(n) == name]


def _strings(node: ast.AST, pattern: re.Pattern) -> list:
    return [n.lineno for n in ast.walk(node)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and pattern.search(n.value)]


def _transactions(fn: ast.AST) -> list:
    return [n for n in ast.walk(fn) if isinstance(n, ast.AsyncWith)
            and any(_called(i.context_expr) == "transaction" for i in n.items)]


def check_sources(sources: dict, routes=None) -> tuple:
    """(problems, names of the gates) for {path: source}."""
    routes = ROUTES if routes is None else routes
    problems, gates = [], set()
    functions = [(rel, f) for rel, src in sorted(sources.items())
                 for f in ast.walk(ast.parse(src, filename=rel)) if isinstance(f, FUNC)]
    for rel, f in functions:
        locks = _calls(f, LOCK)
        if locks:
            gates.add(f.name)
        for line in _strings(f, _COUNT):
            if not any(at < line for at in locks):
                problems.append(f"{rel}:{line}: {f.name} counts a registration limit without {LOCK} above it")
    for rel, f in functions:
        blocks = _transactions(f)
        for gate in sorted(gates):
            for line in _calls(f, gate):
                if not any(line in _calls(b, gate) and any(at > line for at in _strings(b, _INSERT))
                           for b in blocks):
                    problems.append(f"{rel}:{line}: {f.name} calls {gate} outside the transaction "
                                    "that inserts the agent")
        for line in _calls(f, RECORD):
            if not any(line in _calls(b, RECORD) and _calls(b, CREDITED) for b in blocks):
                problems.append(f"{rel}:{line}: {f.name} calls {RECORD} outside the transaction of {CREDITED}")
    by_name = {(rel, f.name): f for rel, f in functions}
    for (rel, name), needed in sorted(routes.items()):
        if (rel, name) not in by_name:
            problems.append(f"{rel}: route {name} not found, correct ROUTES")
            continue
        for gate in sorted(needed):
            if not _calls(by_name[rel, name], gate):
                problems.append(f"{rel}: {name} does not call {gate}")
    return problems, gates


def read_tree(root: pathlib.Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
            for p in sorted((root / "app").rglob("*.py"))}


def main() -> int:
    try:
        problems, gates = check_sources(read_tree(ROOT))
    except (OSError, SyntaxError, UnicodeDecodeError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    for p in problems:
        print(f"  {p}")
    if not gates:
        print(f"UNREADABLE: no function in app/ calls {LOCK}")
        return 2
    print(f"gates: {', '.join(sorted(gates))}")
    print(len(problems) if problems else "REGISTRATION LIMITS LOCKED")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
