#!/usr/bin/env python3
"""CI gate of the standing red-team path (ops REDTEAM-1, criterion 5).

A pull request that changes a route of docs/claims/routes.json or the text of
a claim in docs/claims/register.json brings an attack test with it. Otherwise
this check is red.

"Changes a route" means a changed line inside the handler's span (decorators
to last line) at the base or the head of the PR. "Changes a claim" means a
claim candidate whose key is in the register at base and gone at head, or new
at head: the wording moved, so the promise did.

"Brings an attack test" means one of:
  * the PR changes a file under tests/redteam/ that names the route's path
    or the claim's id, or
  * a commit in the PR carries the trailer
        Redteam-Test: tests/redteam/test_x.py::test_name
    naming an existing test that names the route or the claim. That is for a
    change that is covered by a test already in place; the trailer says which,
    and the gate checks that the test exists and is about this route.

Bootstrap: when the base has no docs/claims/register.json, this PR
introduces the register, and every claim in it is "new at head". The claim
check then starts with the next PR. A claim whose attack fails against the
code at bootstrap is a finding; its test is held back until the fix (see
docs/claims/README.md), so demanding it here would either keep the gate red
for good or publish the finding. Routes are checked as usual.

The two generated files are checked as well, because the gate is only as good
as its lists: docs/claims/routes.json must match the code
(scripts/redteam/inventory.py --check) and every claim candidate must have a
register entry (scripts/redteam/claims.py --check).

Usage (CI):  python scripts/redteam/gate.py --base origin/main
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ROUTES = "docs/claims/routes.json"
REGISTER = "docs/claims/register.json"
TRAILER = re.compile(r"^Redteam-Test:\s*(\S+?)::(\w+)\s*$", re.MULTILINE)


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True,
                          text=True).stdout


def show(ref: str, path: str) -> str | None:
    try:
        return git("show", f"{ref}:{path}")
    except subprocess.CalledProcessError:
        return None


def changed_lines(base: str) -> dict[str, tuple[set[int], set[int]]]:
    """file -> (lines changed at base, lines changed at head), from a zero-context diff."""
    out: dict[str, tuple[set[int], set[int]]] = {}
    cur = None
    for line in git("diff", "-U0", f"{base}...HEAD").splitlines():
        if line.startswith("+++ "):
            cur = line[6:] if line.startswith("+++ b/") else None
            if cur:
                out.setdefault(cur, (set(), set()))
        elif line.startswith("--- a/"):
            prev = line[6:]
            out.setdefault(prev, (set(), set()))
            cur = prev
        elif line.startswith("@@") and cur:
            m = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
            a, an, b, bn = int(m[1]), int(m[2] or 1), int(m[3]), int(m[4] or 1)
            out[cur][0].update(range(a, a + max(an, 1)))
            out[cur][1].update(range(b, b + max(bn, 1)))
    return out


def handler_span(source: str, location_line: int, handler: str) -> tuple[int, int] | None:
    tree = ast.parse(source)
    best = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == handler:
            first = min([d.lineno for d in node.decorator_list] + [node.lineno])
            span = (first, node.end_lineno)
            if first <= location_line <= node.end_lineno:
                return span
            best = best or span
    return best


def touched_routes(base: str, diff) -> list[dict]:
    hits = []
    for ref, idx in ((base, 0), ("HEAD", 1)):
        text = show(ref, ROUTES)
        if not text:
            continue
        for r in json.loads(text)["routes"]:
            rel, line = r["location"].rsplit(":", 1)
            if rel not in diff or not diff[rel][idx]:
                continue
            src = show(ref, rel)
            if src is None:
                continue
            span = handler_span(src, int(line), r["handler"])
            if span and any(span[0] <= n <= span[1] for n in diff[rel][idx]):
                hits.append(r)
    uniq = {}
    for r in hits:
        uniq[(r["path"], tuple(r["methods"]))] = r
    return list(uniq.values())


def touched_claims(base: str) -> list[dict] | None:
    """Claims added or reworded by the PR; None when the base has no register (bootstrap)."""
    def keyed(text):
        return {e["key"]: e for e in json.loads(text)["entries"]} if text else {}
    base_text = show(base, REGISTER)
    if base_text is None:
        return None
    old, new = keyed(base_text), keyed(show("HEAD", REGISTER))
    out = []
    for k in set(old) ^ set(new):
        e = old.get(k) or new.get(k)
        if e.get("kind") == "claim":
            out.append(e)
    return out


def redteam_texts_changed(diff) -> str:
    texts = []
    for f in diff:
        if f.startswith("tests/redteam/") and f.endswith(".py") and (ROOT / f).exists():
            texts.append((ROOT / f).read_text(encoding="utf-8"))
    return "\n".join(texts)


def trailer_tests(base: str) -> list[tuple[str, str]]:
    return TRAILER.findall(git("log", "--format=%B", f"{base}..HEAD"))


def test_text(path: str, name: str) -> str | None:
    f = ROOT / path
    if not f.exists() or not path.startswith("tests/redteam/"):
        return None
    tree = ast.parse(f.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            seg = ast.get_source_segment(f.read_text(encoding="utf-8"), node) or ""
            doc_mod = ast.get_docstring(tree) or ""
            return seg + "\n" + doc_mod
    return None


def _path_literal(path: str) -> re.Pattern:
    # /trust/gate/{did:path} is named in a test as /trust/gate/<something>.
    parts = [re.escape(p) if not p.startswith("{") else r"[^\s\"'/]+" for p in path.strip("/").split("/")]
    return re.compile(r"/" + "/".join(parts) + r"(?![\w-])")


def covered(subject: str, pattern: re.Pattern | None, changed_text: str,
            trailers: list[tuple[str, str]]) -> str | None:
    def names(text):
        return (pattern is not None and pattern.search(text)) or subject in text
    if changed_text and names(changed_text):
        return "changed test under tests/redteam"
    for path, name in trailers:
        t = test_text(path, name)
        if t and names(t):
            return f"trailer {path}::{name}"
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="origin/main")
    ap.add_argument("--skip-generated", action="store_true",
                    help="skip the inventory/claims freshness checks (unit tests only)")
    args = ap.parse_args()

    rc = 0
    if not args.skip_generated:
        for cmd in (["scripts/redteam/inventory.py", "--check"],
                    ["scripts/redteam/claims.py", "--check"]):
            p = subprocess.run([sys.executable, *cmd], cwd=ROOT)
            if p.returncode != 0:
                print(f"gate: {' '.join(cmd)} failed")
                rc = 1

    diff = changed_lines(args.base)
    changed_text = redteam_texts_changed(diff)
    trailers = trailer_tests(args.base)
    missing = []
    for r in touched_routes(args.base, diff):
        label = f"{','.join(r['methods'])} {r['path']} ({r['handler']})"
        how = covered(r["path"], _path_literal(r["path"]), changed_text, trailers)
        print(f"gate: route changed: {label} -> {how or 'NO ATTACK TEST'}")
        if not how:
            missing.append(label)
    claims = touched_claims(args.base)
    if claims is None:
        print(f"gate: {REGISTER} is introduced by this PR (bootstrap); the claim check starts with the next PR")
        claims = []
    for e in claims:
        label = f"claim {e['claim']} ({e['route']}, {e['source']})"
        how = covered(e["claim"], None, changed_text, trailers)
        print(f"gate: claim changed: {label} -> {how or 'NO ATTACK TEST'}")
        if not how:
            missing.append(label)
    if missing:
        print("\ngate: these changes need an attack test under tests/redteam/ that names the "
              "route path or claim id, or a commit trailer\n"
              "  Redteam-Test: tests/redteam/test_x.py::test_name\n"
              "naming an existing one:")
        for m in missing:
            print(f"  - {m}")
        rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
