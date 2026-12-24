#!/usr/bin/env python3
"""Every register route names the body fields it ignored.

Pydantic drops an unknown body field in silence. A caller that sent
`chain_mode` to a register route got 200, no word about the field, and an
anchored agent (ops FIX-FELDER-STILL-1223). Since then the request models
inherit from NamesIgnoredFields and the answers carry app/ignored_fields.py
`answer(body)`.

This check reads app/ with the AST. A function that holds an `INSERT INTO
agents` must

- take a parameter whose request model, defined in the same file, inherits from
  NamesIgnoredFields, and
- call `ignored_fields.answer(<that parameter>)` in every `return`,

or stand in EXEMPT with its reason. EXEMPT is a positive list: a new register
route turns this red until somebody decides, and so does an entry that matches
no INSERT any more.

It reads that the call is there, not what it answers; that is
tests/test_register_ignored_fields.py.

Last line is the number of findings. Exit 0 with none, 1 with some, 2 when a
file cannot be read or when no INSERT was found at all (a check that sees
nothing proves nothing).
"""
from __future__ import annotations

import ast
import os
import re
import sys

BASE = "NamesIgnoredFields"
INSERT = re.compile(r"\bINSERT\s+INTO\s+(?:public\.)?agents\b", re.IGNORECASE)
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)

# (path, function) -> why no ignored field is named there.
EXEMPT = {
    ("app/main.py", "register_batch"):
        "admin-only (ADMIN_KEY), no public caller",
    ("app/main.py", "github_auth_callback"):
        "GitHub login redirect, there is no request body",
    ("app/main.py", "erc8004_dual_register"):
        "still silent: outside ops FIX-FELDER-STILL-1223, proposed as its own job",
    ("app/test_harness/routes.py", "invoke"):
        "harness call, the shadow agent is a side effect and no registration",
}


def _own_nodes(fn: ast.AST):
    """The nodes of a function without those of functions nested in it."""
    todo = list(ast.iter_child_nodes(fn))
    while todo:
        node = todo.pop()
        yield node
        if not isinstance(node, FUNCTIONS + (ast.Lambda,)):
            todo.extend(ast.iter_child_nodes(node))


def _inserts(fn: ast.AST) -> bool:
    doc = fn.body[0].value if isinstance(fn.body[0], ast.Expr) else None
    return any(isinstance(n, ast.Constant) and isinstance(n.value, str)
               and n is not doc and INSERT.search(n.value) for n in _own_nodes(fn))


def _models(tree: ast.AST) -> set[str]:
    """Classes of this file that inherit from NamesIgnoredFields directly."""
    return {c.name for c in ast.walk(tree) if isinstance(c, ast.ClassDef)
            and any((b.attr if isinstance(b, ast.Attribute) else getattr(b, "id", None)) == BASE
                    for b in c.bases)}


def _answers(node: ast.AST, params: set[str]) -> bool:
    """ignored_fields.answer(body) or _ignored_fields.answer(body) inside `node`."""
    return any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "answer"
        and isinstance(n.func.value, ast.Name) and n.func.value.id.lstrip("_") == "ignored_fields"
        and len(n.args) == 1 and isinstance(n.args[0], ast.Name) and n.args[0].id in params
        for n in ast.walk(node))


def check_source(rel: str, src: str) -> tuple[list[str], set[tuple[str, str]], int]:
    """Findings for one file, the EXEMPT keys that matched, and the functions seen."""
    findings: list[str] = []
    used: set[tuple[str, str]] = set()
    seen = 0
    tree = ast.parse(src, filename=rel)
    models = _models(tree)
    for fn in ast.walk(tree):
        if not isinstance(fn, FUNCTIONS) or not _inserts(fn):
            continue
        seen += 1
        if (rel, fn.name) in EXEMPT:
            used.add((rel, fn.name))
            continue
        where = f"{rel}:{fn.lineno} {fn.name}"
        params = {a.arg for a in fn.args.args + fn.args.kwonlyargs if a.annotation is not None
                  and any(isinstance(n, ast.Name) and n.id in models for n in ast.walk(a.annotation))}
        if not params:
            findings.append(f"{where}: inserts an agent and takes no model that inherits from {BASE}")
            continue
        returns = [n for n in _own_nodes(fn) if isinstance(n, ast.Return)]
        if not returns:
            findings.append(f"{where}: no return to name the ignored fields in")
        for r in sorted(returns, key=lambda n: n.lineno):
            if not _answers(r, params):
                findings.append(f"{rel}:{r.lineno} {fn.name}: return without ignored_fields.answer")
    return findings, used, seen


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
