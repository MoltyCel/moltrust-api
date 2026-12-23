#!/usr/bin/env python3
"""Who writes an agent_delegations row, and on what evidence.

POST /credentials/verify-chain reads an active row parent -> child as "the
parent delegated to the child". So a row may only come from the parent. Until
ops DEFEKT-API-1223 POST /credentials/issue wrote one from the
`delegation_chain` of the child's own request.

Read with the AST from every .py file under app/:

1. INSERT INTO agent_delegations stands only in the functions of WRITERS.
2. The insert in issue_and_store_vc takes the parent from the proven
   delegation (`delegation.parent_did`), not from the request.
3. The handler of POST /credentials/issue calls prove_parent before
   issue_and_store_vc.
4. A ProvenDelegation is built only in app/delegation.py prove_parent, and
   prove_parent verifies the token (verify_ucan).
5. persist_with_delegation (envelope store) has no caller in app/. It takes
   the parent as an argument and asks for no proof; whoever wires it to a
   route has to add one first.

Last line is the number of problems. Exit 0 with none, 1 with some, 2 when the
sources cannot be read.
"""
from __future__ import annotations

import ast
import os
import re
import sys

ROOT = os.environ.get("MOLTRUST_ROOT",
                      os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MAIN, DELEGATION, STORE = "app/main.py", "app/delegation.py", "app/enforcement/envelope_store.py"
WRITERS = {(MAIN, "issue_and_store_vc"), (STORE, "persist_with_delegation")}
INSERT = re.compile(r"\binsert\s+into\s+(?:public\.)?agent_delegations\b", re.I)


def read_sources(root: str) -> dict[str, str]:
    """{path relative to root: source} for every .py file under app/."""
    out = {}
    for folder, _dirs, files in os.walk(os.path.join(root, "app")):
        for name in files:
            if name.endswith(".py"):
                path = os.path.join(folder, name)
                with open(path, encoding="utf-8") as fh:
                    out[os.path.relpath(path, root).replace(os.sep, "/")] = fh.read()
    for needed in (MAIN, DELEGATION, STORE):
        if needed not in out:
            raise OSError(f"{needed} not found under {root}")
    return out


def _name(call: ast.Call) -> str | None:
    f = call.func
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None)


def _walk(tree: ast.AST):
    """(node, name of the outermost function it stands in or None)."""
    stack = [(tree, None)]
    while stack:
        node, inside = stack.pop()
        yield node, inside
        if inside is None and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            inside = node.name
        stack.extend((child, inside) for child in ast.iter_child_nodes(node))


def _calls(fn: ast.AST, name: str) -> list[ast.Call]:
    return [c for c in ast.walk(fn) if isinstance(c, ast.Call) and _name(c) == name]


def _function(tree: ast.Module, name: str):
    return next((n for n in tree.body
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name), None)


def _is_insert(node: ast.AST) -> bool:
    return (isinstance(node, ast.Constant) and isinstance(node.value, str)
            and bool(INSERT.search(node.value)))


def _takes_proven_parent(call: ast.Call) -> bool:
    return any(isinstance(a, ast.Attribute) and a.attr == "parent_did"
               and isinstance(a.value, ast.Name) and a.value.id == "delegation"
               for a in call.args)


def check(sources: dict[str, str]) -> list[str]:
    """Problems in ``sources`` ({path: source}), one line each; empty when all hold."""
    problems = []
    trees = {path: ast.parse(source) for path, source in sources.items()}
    for path, tree in sorted(trees.items()):
        for node, fn in _walk(tree):
            if _is_insert(node) and (path, fn) not in WRITERS:
                problems.append(f"{path}:{node.lineno} ({fn}): writes agent_delegations")
            if isinstance(node, ast.Call):
                called = _name(node)
                if called == "ProvenDelegation" and (path, fn) != (DELEGATION, "prove_parent"):
                    problems.append(f"{path}:{node.lineno} ({fn}): builds a ProvenDelegation")
                if called == "persist_with_delegation":
                    problems.append(f"{path}:{node.lineno} ({fn}): calls persist_with_delegation, "
                                    "which asks for no proof of the parent")

    store = _function(trees[MAIN], "issue_and_store_vc")
    inserts = [c for c in _calls(store, "execute") if c.args and _is_insert(c.args[0])] if store else []
    if not inserts:
        problems.append(f"{MAIN}: no insert found in issue_and_store_vc; this check no longer "
                        "reads the writer")
    for call in inserts:
        if not _takes_proven_parent(call):
            problems.append(f"{MAIN}:{call.lineno}: the parent of the row does not come from the "
                            "proven delegation")

    handler = _function(trees[MAIN], "issue_vc")
    proofs = _calls(handler, "prove_parent") if handler else []
    issues = _calls(handler, "issue_and_store_vc") if handler else []
    if not proofs:
        problems.append(f"{MAIN} (issue_vc): no call to prove_parent")
    elif not issues or min(c.lineno for c in issues) < min(c.lineno for c in proofs):
        problems.append(f"{MAIN} (issue_vc): issue_and_store_vc does not follow prove_parent")

    prove = _function(trees[DELEGATION], "prove_parent")
    if prove is None or not _calls(prove, "verify_ucan"):
        problems.append(f"{DELEGATION}: prove_parent does not verify the token")
    return problems


def main() -> int:
    try:
        problems = check(read_sources(ROOT))
    except (OSError, SyntaxError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    for p in problems:
        print(f"  UNPROVEN {p}")
    print(len(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
