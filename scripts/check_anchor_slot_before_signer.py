#!/usr/bin/env python3
"""Every function that signs with the IPR anchor key takes a budget slot first.

`ipr_anchor_signer()` returns BASE_WRITE_KEY (0xD63f, also the x402 payTo).
ANCHOR_DAILY_BUDGET caps how many transactions it sends a day, and the cap is
`_claim_anchor_slot` in app/main.py. It only works where it is called. Until
12.12.2026 it was called in anchor_to_base and nowhere else, and POST
/anchors/batch with submit_onchain signed through anchor_single_calldata
without it, as often as the rate limit allowed (reported by kta1kri,
01.12.2026).

This check reads app/ and scripts/ with the AST. A function that refers to
`ipr_anchor_signer` or `anchor_signer` (call, or the bare name handed on)
must call `_claim_anchor_slot` on a line above the first such reference. A
reference outside any function is a finding too. The exceptions are listed in
EXCEPTIONS, each with its reason; a new signing path without the slot turns
this red.

Last line is the number of findings. Exit 0 with none, 1 with some, 2 when a
file cannot be read.
"""
from __future__ import annotations

import ast
import os
import sys

SIGNERS = {"ipr_anchor_signer", "anchor_signer"}
SLOT = "_claim_anchor_slot"
DIRS = ("app", "scripts")

# (path, function) -> reason. Kept short on purpose.
EXCEPTIONS = {
    # One-off operator script, run by hand outside the API process, not
    # reachable by any caller; it has no db_pool to count against.
    ("scripts/anchor_existing_keys.py", "anchor_did_public_key"):
        "manual operator one-off outside the API",
}


def _refs(node: ast.AST):
    """(lineno, name) for each load of a signer name under `node`."""
    for n in ast.walk(node):
        if isinstance(n, ast.Name) and n.id in SIGNERS:
            yield n.lineno, n.id
        elif isinstance(n, ast.Attribute) and n.attr in SIGNERS:
            yield n.lineno, n.attr


def _slot_lines(fn: ast.AST) -> list[int]:
    out = []
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None)
            if name == SLOT:
                out.append(n.lineno)
    return out


def _innermost_functions(tree: ast.AST):
    """Functions with the nodes that belong to them and not to a nested def."""
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield fn


def check_source(path: str, source: str) -> list[str]:
    tree = ast.parse(source, filename=path)
    findings = []
    covered: set[int] = set()
    funcs = sorted(_innermost_functions(tree),
                   key=lambda f: (f.end_lineno or f.lineno) - f.lineno)  # innermost first
    for fn in funcs:
        refs = sorted(r for r in _refs(fn) if r[0] not in covered)
        if not refs:
            continue
        for line, _ in refs:
            covered.add(line)
        if (path, fn.name) in EXCEPTIONS:
            continue
        first = refs[0][0]
        if not any(line < first for line in _slot_lines(fn)):
            findings.append(f"{path}:{first} {fn.name} signs with {refs[0][1]} "
                            f"without {SLOT} before it")
    for line, name in sorted(_refs(tree)):
        if line not in covered:
            findings.append(f"{path}:{line} {name} referenced outside a function")
    return findings


def check_tree(root: str) -> list[str]:
    findings = []
    for d in DIRS:
        base = os.path.join(root, d)
        for dirpath, _, files in os.walk(base):
            for f in sorted(files):
                if not f.endswith(".py"):
                    continue
                full = os.path.join(dirpath, f)
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                with open(full, encoding="utf-8") as fh:
                    findings.extend(check_source(rel, fh.read()))
    return findings


def main() -> int:
    root = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    try:
        findings = check_tree(root)
    except (OSError, SyntaxError, UnicodeDecodeError) as exc:
        print(f"cannot read: {type(exc).__name__}: {exc}")
        print(2)
        return 2
    for line in findings:
        print(line)
    print(len(findings))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
