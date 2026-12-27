#!/usr/bin/env python3
"""The admin key is never compared with == or != (ops FIX-ADMINKEY-VERGLEICH-1225).

== stops at the first difference, so the time it takes depends on how much of a guess
was right. Until 25.12.2026 POST /delegation/create compared the key that way. The test
that should have found it looked for two spellings, and the route used a third.

Read from the source with the AST: a value is the admin key if it is read under the
name ADMIN_KEY or x-admin-key (any call or subscript with that name), if it is called
admin_key or ends in _admin_key, or if it was assigned from one of those. A comparison
with an empty constant or None is no guess and stays silent.

Out of sight: a key kept in a container or an attribute, one handed to a function that
names it differently, membership with `in`, and a comparison of two hashes of the key.

Last line is ADMIN KEY COMPARED IN CONSTANT TIME, or the number of problems. Exit 0, 1,
and 2 when the source cannot be read or no comparison with compare_digest is found.

    python -m scripts.check_admin_key_compare
"""
from __future__ import annotations

import ast
import re
import sys

from scripts.check_mac_length import ROOT, read_tree

KEY_NAME = re.compile(r"(x[-_])?admin[-_]key(_(read|write|destroy))?", re.IGNORECASE)
VARIABLE = re.compile(r"(\w*_)?admin_key", re.IGNORECASE)
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _names_key(node) -> bool:
    return (isinstance(node, ast.Constant) and isinstance(node.value, str)
            and KEY_NAME.fullmatch(node.value) is not None)


def _is_key(node, names: set[str]) -> bool:
    """Whether the value of this expression is the admin key."""
    if isinstance(node, ast.Name):
        return node.id in names or VARIABLE.fullmatch(node.id) is not None
    if isinstance(node, ast.Call):
        if any(_names_key(a) for a in [*node.args, *(k.value for k in node.keywords)]):
            return True
        if isinstance(node.func, ast.Attribute):  # key.strip(), key.encode()
            return _is_key(node.func.value, names)
        if isinstance(node.func, ast.Name) and node.func.id in ("str", "bytes"):
            return any(_is_key(a, names) for a in node.args)
        return _is_key(node.func, names)
    if isinstance(node, ast.Subscript):
        return _names_key(node.slice) or _is_key(node.value, names)
    if isinstance(node, ast.BoolOp):  # `a and b` is b, or something falsy
        values = node.values if isinstance(node.op, ast.Or) else node.values[-1:]
        return any(_is_key(v, names) for v in values)
    if isinstance(node, ast.IfExp):
        return _is_key(node.body, names) or _is_key(node.orelse, names)
    if isinstance(node, (ast.NamedExpr, ast.Await, ast.FormattedValue)):
        return _is_key(node.value, names)
    if isinstance(node, ast.JoinedStr):
        return any(_is_key(v, names) for v in node.values)
    if isinstance(node, ast.BinOp):
        return _is_key(node.left, names) or _is_key(node.right, names)
    return False


def _assigned(scope: ast.AST, names: set[str]) -> set[str]:
    """names, and every name in the scope that is given the admin key."""
    names = set(names)
    while True:
        before = len(names)
        for n in ast.walk(scope):
            pairs = []
            if isinstance(n, ast.Assign):
                for t in n.targets:
                    if (isinstance(t, ast.Tuple) and isinstance(n.value, ast.Tuple)
                            and len(t.elts) == len(n.value.elts)):
                        pairs += zip(t.elts, n.value.elts)
                    else:
                        pairs.append((t, n.value))
            elif isinstance(n, (ast.AnnAssign, ast.NamedExpr)) and n.value is not None:
                pairs = [(n.target, n.value)]
            elif isinstance(n, ast.arguments):  # x: str = Header(alias="x-admin-key")
                plain = [*n.posonlyargs, *n.args]
                pairs = [*zip(plain[len(plain) - len(n.defaults):], n.defaults),
                         *((a, d) for a, d in zip(n.kwonlyargs, n.kw_defaults) if d is not None)]
            for target, value in pairs:
                name = getattr(target, "id", None) or getattr(target, "arg", None)
                if name and _is_key(value, names):
                    names.add(name)
        if len(names) == before:
            return names


def _scopes(tree: ast.Module):
    """(name, node) of the module without its functions, then of every function."""
    top = [s for s in tree.body if not isinstance(s, (*FUNCTIONS, ast.ClassDef))]
    yield "<module>", ast.Module(body=top, type_ignores=[])
    for n in ast.walk(tree):
        if isinstance(n, FUNCTIONS):
            yield getattr(n, "name", "<lambda>"), n
        elif isinstance(n, ast.ClassDef):
            body = [s for s in n.body if not isinstance(s, FUNCTIONS)]
            yield n.name, ast.Module(body=body, type_ignores=[])


def find(sources: dict[str, str]) -> tuple[int, list[str]]:
    """(comparisons of the admin key with compare_digest, the ones with == or !=)."""
    good, bad = set(), {}
    for rel, text in sources.items():
        if not re.search(r"admin[-_]key", text, re.IGNORECASE):
            continue
        scopes = list(_scopes(ast.parse(text)))
        shared = _assigned(scopes[0][1], set())
        for place, scope in scopes:
            names = _assigned(scope, shared)
            for n in ast.walk(scope):
                if isinstance(n, ast.Call):
                    called = getattr(n.func, "attr", None) or getattr(n.func, "id", None)
                    if called == "compare_digest" and any(_is_key(a, names) for a in n.args):
                        good.add((rel, n.lineno, n.col_offset))
                elif isinstance(n, ast.Compare):
                    sides = [n.left, *n.comparators]
                    for op, left, right in zip(n.ops, sides, sides[1:]):
                        if not isinstance(op, (ast.Eq, ast.NotEq)):
                            continue
                        if any(isinstance(s, ast.Constant) and not s.value for s in (left, right)):
                            continue
                        if _is_key(left, names) or _is_key(right, names):
                            # The innermost function is walked last and names the place.
                            bad[(rel, n.lineno, n.col_offset)] = (
                                f"{rel}::{place} (line {n.lineno}): "
                                "the admin key is compared with == or !=")
    return len(good), [bad[k] for k in sorted(bad)]


def main() -> int:
    try:
        good, problems = find(read_tree(ROOT))
        if not good:
            raise ValueError("no comparison of the admin key found, so nothing was checked")
    except (OSError, SyntaxError, ValueError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    print(f"{good} comparisons of the admin key with compare_digest")
    for p in problems:
        print(f"  {p}")
    print(len(problems) if problems else "ADMIN KEY COMPARED IN CONSTANT TIME")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
