#!/usr/bin/env python3
"""CAEP events are written in one place, app/caep.py.

caep_events.expires_at is NOT NULL without a default. emit_caep_event sets it;
a direct INSERT elsewhere leaves it out and fails. Routes go through
emit_caep_event_logged, which logs a failed write instead of dropping it
(ops CAEP-EXPIRES, 13.12.2026).

This check reads every .py file under app/, scripts/ and agents/ (AST, nothing
is imported or executed) and counts string constants that insert into
caep_events outside app/caep.py. Prints one line per finding and the count
last, which is what scripts/selftest.py reads. Exit 0 when the count is 0,
1 otherwise.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIRS = ("app", "scripts", "agents")
WRITER = Path("app") / "caep.py"
SELF = Path("scripts") / "check_caep_single_writer.py"  # names the pattern it looks for
INSERT = re.compile(r"\binsert\s+into\s+caep_events\b", re.IGNORECASE)


def findings_in(source: str, rel: str) -> list[str]:
    out = []
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        return [f"{rel}: not parseable ({e.msg}, line {e.lineno})"]
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and INSERT.search(node.value):
            out.append(f"{rel}:{node.lineno}: INSERT INTO caep_events outside {WRITER}")
    return out


def findings(root: Path = ROOT) -> list[str]:
    out = []
    for d in DIRS:
        if not (root / d).is_dir():
            continue
        for path in sorted((root / d).rglob("*.py")):
            rel = path.relative_to(root)
            if rel in (WRITER, SELF):
                continue
            out.extend(findings_in(path.read_text(encoding="utf-8"), str(rel)))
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
        print(f"  caep_events written only by {WRITER}")
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
