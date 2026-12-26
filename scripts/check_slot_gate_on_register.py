#!/usr/bin/env python3
"""Every function that inserts an agent takes a slot of the paying account first.

A paying account has a number of agent slots. POST /identity/register checked
it, POST /identity/erc8004/register did not, and the agents it created were not
recorded for the account, so the other route could not count them (ops
FIX-SLOT-DUAL-1219). Since then both call app/slot_gate.py `claim`, which checks
and records in one step.

This check reads app/ with the AST and lists every `INSERT INTO agents`. The
function that holds it must either

- call `claim` of app.slot_gate above the INSERT, inside the same
  `async with <conn>.transaction()` block (outside of it the lock is gone before
  the agent exists, and a failed INSERT keeps the slot), or
- stand in EXEMPT with its reason.

EXEMPT is a positive list: a new register route turns this red until somebody
decides. An entry that matches no INSERT any more is a finding too, and so is an
INSERT outside a function.

Last line is the number of findings. Exit 0 with none, 1 with some, 2 when a
file cannot be read or when no INSERT was found at all (a check that sees
nothing proves nothing).
"""
from __future__ import annotations

import ast
import os
import re
import sys

MODULE = "<module>"
INSERT = re.compile(r"\bINSERT\s+INTO\s+(?:public\.)?agents\b", re.IGNORECASE)

# (path, function) -> why no slot of an account is taken there.
EXEMPT = {
    ("app/main.py", "register_agent_pop"):
        "keyless: the request carries no API key, so there is no account",
    ("app/main.py", "register_on_use"):
        "keyless: the route issues the first key itself, there is no account yet",
    ("app/main.py", "register_batch"):
        "admin-only (ADMIN_KEY), each agent gets its own new key without an account",
    ("app/main.py", "github_auth_callback"):
        "GitHub login: the request carries no API key, so there is no account",
    ("app/reviewer_access.py", "claim_reviewer_access"):
        "test account for a catalog reviewer: no API key in the request, the route issues it",
    ("app/test_harness/routes.py", "invoke"):
        "shadow agent for a bridged foreign DID, no API key",
}


def _text(node: ast.AST) -> str | None:
    """The text of a string constant, or the constant parts of an f-string."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return " ".join(v.value for v in node.values
                        if isinstance(v, ast.Constant) and isinstance(v.value, str))
    return None


def _is_claim(node: ast.AST) -> bool:
    """slot_gate.claim(...) or _slot_gate.claim(...)."""
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "claim" and isinstance(node.func.value, ast.Name)
            and node.func.value.id.lstrip("_") == "slot_gate")


def _is_transaction(node: ast.AST) -> bool:
    return isinstance(node, ast.AsyncWith) and any(
        isinstance(i.context_expr, ast.Call) and isinstance(i.context_expr.func, ast.Attribute)
        and i.context_expr.func.attr == "transaction" for i in node.items)


def _inserts(tree: ast.AST):
    """(line, enclosing function or None, enclosing transaction blocks) per INSERT.

    The function is the innermost one; transaction blocks are those inside it.
    """
    found = []

    def walk(node, fn, blocks):
        text = _text(node)
        if text is not None:
            if INSERT.search(text):
                found.append((node.lineno, fn, tuple(blocks)))
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fn, blocks = node, []
        elif _is_transaction(node):
            blocks = blocks + [node]
        body = getattr(node, "body", None)
        doc = None
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) \
                and body and isinstance(body[0], ast.Expr) and _text(body[0].value) is not None:
            doc = body[0]
        for child in ast.iter_child_nodes(node):
            if child is not doc:
                walk(child, fn, blocks)

    walk(tree, None, [])
    return found


def check_source(rel: str, src: str) -> tuple[list[str], set[tuple[str, str]], int]:
    """Findings for one file, the EXEMPT keys that matched, and the INSERTs seen."""
    findings: list[str] = []
    used: set[tuple[str, str]] = set()
    inserts = _inserts(ast.parse(src, filename=rel))
    for line, fn, blocks in inserts:
        name = fn.name if fn else MODULE
        if (rel, name) in EXEMPT:
            used.add((rel, name))
            continue
        where = f"{rel}:{line} {name}"
        if fn is None:
            findings.append(f"{where}: INSERT INTO agents outside a function")
            continue
        claims = [n.lineno for n in ast.walk(fn) if _is_claim(n)]
        if not claims:
            findings.append(f"{where}: INSERT INTO agents without slot_gate.claim")
        elif not any(_is_claim(n) and n.lineno < line for b in blocks for n in ast.walk(b)):
            findings.append(f"{where}: slot_gate.claim is not above the INSERT in the same transaction")
    return findings, used, len(inserts)


def main(root: str = ".") -> int:
    findings: list[str] = []
    used: set[tuple[str, str]] = set()
    seen = 0
    for base, _dirs, files in os.walk(os.path.join(root, "app")):
        for f in sorted(files):
            if not f.endswith(".py"):
                continue
            path = os.path.join(base, f)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            try:
                with open(path, encoding="utf-8") as fh:
                    got, u, n = check_source(rel, fh.read())
            except (OSError, SyntaxError, UnicodeDecodeError) as e:
                print(f"{rel}: cannot read: {type(e).__name__}: {e}")
                print("unreadable")
                return 2
            findings += got
            used |= u
            seen += n
    if not seen:
        print("no INSERT INTO agents found under app/")
        print("unreadable")
        return 2
    for key in sorted(set(EXEMPT) - used):
        findings.append(f"{key[0]} {key[1]}: EXEMPT entry matches no INSERT ({EXEMPT[key]})")
    for line in findings:
        print(line)
    print(len(findings))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "."))
