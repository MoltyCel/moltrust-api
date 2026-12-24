#!/usr/bin/env python3
"""No MAC is cut below 128 bits (ops FIX-NONCE-MAC-1223, ASVS 5.0 V11.2.3).

Until 24.12.2026 the nonce of GET /identity/nonce carried an HMAC cut to 16 hex
characters, 64 bits, while the one in app/spiffe_proof.py had 128. Nothing
compared the two.

Read from the source with the AST: every HMAC, followed through local names, through
.hexdigest(), .digest(), .hex() and base64, and through functions that return one. A
slice of it has to have constant borders and leave 128 bits. A slice whose width cannot
be read counts as a problem. EXEMPT holds the places where a standard asks for less.

Out of sight: a MAC kept in an attribute or a container, one shortened by a format
specifier, and one built from a bare hash instead of hmac.

With --live BASE, a nonce is fetched from GET /identity/nonce and measured. That route
stores nothing.

Last line is MACS HAVE 128 BITS, or the number of problems. Exit 0, 1, and 2 when a
source or the API cannot be read.

    python -m scripts.check_mac_length --live https://api.moltrust.ch
"""
from __future__ import annotations

import argparse
import ast
import pathlib
import re
import sys

from scripts.check_base64_outputs import _functions, _imports, _target

ROOT = pathlib.Path(__file__).resolve().parents[1]
FOLDERS = ("agent", "agents", "app", "lib", "moltbook", "monitor", "operator", "ops",
           "packages", "scripts", "sdk", "services", "workers")
SKIP = {"tests", "node_modules", "venv", ".venv"}
MIN_BITS = 128
EXEMPT = {
    "app/reseller_admin.py::totp_at":
        "RFC 6238: a six-digit code is made from 31 bits of the HMAC",
}
PROBE_DID = "did:moltrust:0000000000000000"

# What makes a MAC, and the bits one element of the value stands for. 0: not sliceable
# as it is, or the unit is not known.
MAKERS = {("hmac", "new"): 0, ("hmac", "digest"): 8,
          ("cryptography.hazmat.primitives.hmac", "HMAC"): 0}
METHODS = {"hexdigest": 4, "hex": 4, "digest": 8, "finalize": 8}
SAME = {"decode", "encode", "lower", "upper", "strip", "rstrip", "copy"}
ENCODERS = {"hexlify": 4, "b64encode": 6, "standard_b64encode": 6, "urlsafe_b64encode": 6,
            "str": None, "bytes": None}  # None: the unit of the argument


class _File:
    def __init__(self, rel: str, text: str):
        self.rel = rel
        self.module = rel[:-3].replace("/", ".").removesuffix(".__init__")
        self.tree = ast.parse(text)
        self.imports = _imports(self.tree, self.module)
        top = [s for s in self.tree.body
               if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
        # Outer before inner: an inner function sees its own names, and what it takes
        # from the outer one is found while the outer one is read.
        self.scopes = [("<module>", ast.Module(body=top, type_ignores=[])),
                       *_functions(self.tree)]


def _unit(node, names: dict, f: _File, wrappers: dict):
    """Bits per element if the expression is a MAC, otherwise None."""
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
        return _unit(node.value, names, f, wrappers)
    if not isinstance(node, ast.Call):
        return None
    target = _target(node, f.module, f.imports)
    if target in MAKERS:
        return MAKERS[target]
    if target in wrappers:
        return wrappers[target]
    name = node.func.attr if isinstance(node.func, ast.Attribute) else (target or ("", ""))[1]
    if isinstance(node.func, ast.Attribute):
        inner = _unit(node.func.value, names, f, wrappers)
        if inner is not None:
            return METHODS.get(name, inner if name in SAME else 0)
    if name in ENCODERS and node.args:
        inner = _unit(node.args[0], names, f, wrappers)
        if inner is not None:
            return inner if ENCODERS[name] is None else ENCODERS[name]
    return None


def _names(scope: ast.AST, f: _File, wrappers: dict) -> dict:
    """Local names that hold a MAC."""
    names: dict = {}
    while True:
        before = dict(names)
        for n in ast.walk(scope):
            if isinstance(n, ast.Assign):
                targets = n.targets
            elif isinstance(n, (ast.AnnAssign, ast.NamedExpr)) and n.value is not None:
                targets = [n.target]
            else:
                continue
            unit = _unit(n.value, names, f, wrappers)
            if unit is not None:
                for t in targets:
                    if isinstance(t, ast.Name):
                        names.setdefault(t.id, unit)
        if names == before:
            return names


def _width(cut: ast.Slice) -> int | None:
    """Elements a slice leaves, None when the source does not say."""
    def number(node, default):
        if node is None:
            return default
        ok = isinstance(node, ast.Constant) and type(node.value) is int
        return node.value if ok else None

    low, high = number(cut.lower, 0), number(cut.upper, None)
    if cut.step is not None or low is None or high is None:
        return None
    return max(high - low, 0)


def find(sources: dict[str, str]) -> tuple[int, list[tuple[str, int, int | None]]]:
    """(number of HMACs made, [(place, line, bits left or None)])."""
    files: dict[str, _File] = {}
    wrappers: dict = {}
    while True:
        words = {"hmac"} | {name for _module, name in wrappers}
        for rel, text in sources.items():
            if rel not in files and any(w in text for w in words):
                files[rel] = _File(rel, text)
        found = {}
        for f in files.values():
            for name, fn in f.scopes[1:]:
                names = _names(fn, f, wrappers)
                for n in ast.walk(fn):
                    if isinstance(n, ast.Return) and n.value is not None:
                        unit = _unit(n.value, names, f, wrappers)
                        if unit is not None:
                            found.setdefault((f.module, name), unit)
        if found == wrappers:
            break
        wrappers = found
    made, cuts = 0, {}
    for f in files.values():
        made += sum(isinstance(n, ast.Call) and _target(n, f.module, f.imports) in MAKERS
                    for n in ast.walk(f.tree))
        for name, scope in f.scopes:
            names = _names(scope, f, wrappers)
            for n in ast.walk(scope):
                if not (isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Slice)):
                    continue
                unit = _unit(n.value, names, f, wrappers)
                if unit is None or (n.slice.lower is n.slice.upper is n.slice.step is None):
                    continue
                width = _width(n.slice)
                cuts[(f.rel, n.lineno, n.col_offset)] = (
                    f"{f.rel}::{name}", n.lineno, width * unit if width is not None and unit else None)
    return made, [cuts[k] for k in sorted(cuts)]


def judge(cuts, exempt: dict = EXEMPT) -> list[str]:
    problems = []
    for place, line, bits in cuts:
        if place in exempt or (bits is not None and bits >= MIN_BITS):
            continue
        left = "to a width that cannot be read here" if bits is None else f"to {bits} bits"
        problems.append(f"{place} (line {line}): a MAC is cut {left}, {MIN_BITS} are the minimum")
    for place in sorted(exempt.keys() - {c[0] for c in cuts}):
        problems.append(f"{place}: exempt here, and no MAC is cut there any more")
    return problems


def read_tree(root: pathlib.Path) -> dict[str, str]:
    paths = [*root.glob("*.py"), *(p for d in FOLDERS for p in (root / d).rglob("*.py"))]
    return {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
            for p in sorted(paths) if not SKIP & set(p.relative_to(root).parts)}


def check_live(base: str, get) -> list[str]:
    r = get(f"{base}/identity/nonce?did={PROBE_DID}")
    if r.status_code != 200:
        raise OSError(f"/identity/nonce answers {r.status_code}")
    match = re.fullmatch(r"\d+:([0-9a-f]*)", str(r.json().get("nonce")))
    if not match:
        return ["live: the nonce of GET /identity/nonce is not <time>:<hex>"]
    bits = 4 * len(match[1])
    return [] if bits >= MIN_BITS else [f"live: GET /identity/nonce hands out a MAC of {bits} bits"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--live", metavar="BASE", help="also measure a nonce from here")
    a = ap.parse_args(argv)
    try:
        made, cuts = find(read_tree(ROOT))
        if not made:
            raise OSError("no HMAC found, so nothing was checked")
        problems = judge(cuts)
        if a.live:
            import httpx
            problems += check_live(a.live.rstrip("/"), lambda url: httpx.get(url, timeout=20))
    except (OSError, SyntaxError, ValueError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    except Exception as exc:
        if type(exc).__module__.split(".")[0] != "httpx":
            raise
        print(f"UNREADABLE: {type(exc).__name__}")
        return 2
    print(f"{made} HMACs, {len(cuts)} shortened")
    for p in problems:
        print(f"  {p}")
    print(len(problems) if problems else "MACS HAVE 128 BITS")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
