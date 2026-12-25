#!/usr/bin/env python3
"""request_log is written in one place, RequestLoggerMiddleware in app/main.py.

The middleware writes one row per request and cuts the address to its network.
A second INSERT counts a call twice (app/usage.py, app/public_usage.py) and has
to cut the address itself. The one in POST /test-harness/endorse did neither: it
named columns the table does not have, failed on every call, and an
`except Exception: pass` hid it (ops FIX-HARNESS-PROTOKOLL-1223, 23.12.2026).

Reads every .py file in DIRS with the AST; nothing is imported or executed.
Findings:
  - an INSERT INTO request_log outside the middleware class;
  - no INSERT, or more than one, inside it;
  - an except branch around that INSERT that neither logs nor raises.

An INSERT whose table name is put together at run time is not seen.

Prints one line per finding and the count last, which is what
scripts/selftest.py reads. Exit 0 when the count is 0, 1 otherwise, 2 when
there is nothing to read.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIRS = ("agent", "agents", "app", "lib", "moltbook", "monitor", "operator", "ops",
        "scripts", "services", "workers")
WRITER = Path("app") / "main.py"
CLASS = "RequestLoggerMiddleware"
SELF = Path("scripts") / "check_request_log_writer.py"  # names the pattern it looks for
INSERT = re.compile(r"\binsert\s+into\s+(?:public\.)?request_log\b", re.IGNORECASE)
LOUD = {"warning", "error", "exception", "critical"}


def inserts(tree: ast.AST) -> list[int]:
    return [n.lineno for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and INSERT.search(n.value)]


def is_loud(handler: ast.ExceptHandler) -> bool:
    """True when the branch raises, or logs at warning or above."""
    for n in ast.walk(handler):
        if isinstance(n, ast.Raise):
            return True
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and n.func.attr in LOUD and isinstance(n.func.value, ast.Name)
                and "log" in n.func.value.id.lower()):
            return True
    return False


def findings_in(source: str, rel: str, *, writer: bool = False) -> list[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        return [f"{rel}: not parseable ({e.msg}, line {e.lineno})"]
    everywhere = inserts(tree)
    if not writer:
        return [f"{rel}:{line}: INSERT INTO request_log outside {CLASS}" for line in everywhere]
    classes = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == CLASS]
    if len(classes) != 1:
        return [f"{rel}: {len(classes)} classes named {CLASS}, expected 1"]
    inside = inserts(classes[0])
    out = [f"{rel}:{line}: INSERT INTO request_log outside {CLASS}"
           for line in everywhere if line not in inside]
    if len(inside) != 1:
        out.append(f"{rel}: {len(inside)} INSERTs into request_log in {CLASS}, expected 1")
    for node in ast.walk(classes[0]):
        if isinstance(node, ast.Try) and any(inserts(s) for s in node.body):
            out += [f"{rel}:{h.lineno}: a failed request_log entry is swallowed"
                    for h in node.handlers if not is_loud(h)]
    return out


def findings(root: Path = ROOT) -> list[str]:
    out = []
    for d in DIRS:
        for path in sorted((root / d).rglob("*.py")):
            rel = path.relative_to(root)
            if rel == SELF or "node_modules" in rel.parts or "site-packages" in rel.parts:
                continue
            out += findings_in(path.read_text(encoding="utf-8"), str(rel), writer=rel == WRITER)
    return out


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else ROOT
    if not (root / WRITER).is_file():
        # Nothing read is not nothing found.
        print(f"  {root / WRITER} missing, wrong checkout")
        return 2
    found = findings(root)
    for line in found:
        print(f"  {line}")
    if not found:
        print(f"  request_log written only by {CLASS} in {WRITER}")
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
