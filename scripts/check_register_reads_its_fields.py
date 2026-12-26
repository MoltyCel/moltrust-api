#!/usr/bin/env python3
"""Every register route reads every body field its model declares.

ignored_fields (scripts/check_register_names_ignored_fields.py) names the
fields a model does NOT know. A field the model declares and the route never
reads slips past it: POST /identity/erc8004/register took a `description` of up
to 1024 characters, stored it nowhere and answered 200 without a word (ops
FIX-ERC8004-BESCHREIBUNG-1224).

This check reads app/ with the AST. For every function that holds an `INSERT
INTO agents` and takes a model that inherits from NamesIgnoredFields, each field
of that model must be read as `<parameter>.<field>` in the function, or stand in
UNREAD with its reason. UNREAD is a positive list: an entry whose field is read
by now, or is gone, is a finding too.

It reads that the field is touched, not what becomes of it; for the
descriptions that is tests/test_erc8004_register_description.py.

Last line is the number of findings. Exit 0 with none, 1 with some, 2 when a
file cannot be read or when no register route was found at all (a check that
sees nothing proves nothing).
"""
from __future__ import annotations

import ast
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from check_register_names_ignored_fields import FUNCTIONS, _inserts, _models  # noqa: E402

# (path, model, field) -> why the route does not read it.
UNREAD = {
    ("app/main.py", "ERC8004RegisterRequest", "wallet_address"):
        "no proof of control on this route; only POST /identity/bind binds a wallet, "
        "and the answer says so in `wallet`",
}


def _fields(cls: ast.ClassDef) -> list[str]:
    return [n.target.id for n in cls.body if isinstance(n, ast.AnnAssign)
            and isinstance(n.target, ast.Name) and not n.target.id.startswith("_")]


def _reads(fn: ast.AST, param: str) -> set[str]:
    return {n.attr for n in ast.walk(fn) if isinstance(n, ast.Attribute)
            and isinstance(n.ctx, ast.Load)
            and isinstance(n.value, ast.Name) and n.value.id == param}


def _names(annotation: ast.AST | None) -> set[str]:
    if annotation is None:
        return set()
    return {n.id for n in ast.walk(annotation) if isinstance(n, ast.Name)}


def check_source(rel: str, src: str) -> tuple[list[str], set[tuple[str, str, str]], int]:
    """Findings for one file, the UNREAD keys that matched, and the routes seen."""
    findings: list[str] = []
    used: set[tuple[str, str, str]] = set()
    seen = 0
    tree = ast.parse(src, filename=rel)
    models = _models(tree)
    classes = {c.name: c for c in ast.walk(tree)
               if isinstance(c, ast.ClassDef) and c.name in models}
    for fn in ast.walk(tree):
        if not isinstance(fn, FUNCTIONS) or not _inserts(fn):
            continue
        for arg in fn.args.args + fn.args.kwonlyargs:
            for model in sorted(_names(arg.annotation) & set(classes)):
                seen += 1
                read = _reads(fn, arg.arg)
                for field in _fields(classes[model]):
                    if field in read:
                        continue
                    if (rel, model, field) in UNREAD:
                        used.add((rel, model, field))
                        continue
                    findings.append(f"{rel}:{fn.lineno} {fn.name}: never reads {model}.{field}")
    return findings, used, seen


def main(root: str = ".") -> int:
    findings: list[str] = []
    used: set[tuple[str, str, str]] = set()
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
        print("no register route with a request model found under app/")
        print("unreadable")
        return 2
    for key in sorted(set(UNREAD) - used):
        findings.append(f"{key[0]} {key[1]}.{key[2]}: UNREAD entry is stale, "
                        f"the field is read or gone ({UNREAD[key]})")
    for line in findings:
        print(line)
    print(len(findings))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "."))
