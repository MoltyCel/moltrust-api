#!/usr/bin/env python3
"""Every column the code writes exists in the database it is run against.

The code names its columns in SQL strings, and nothing compared those names with
a schema. In CI three tables lacked columns that production has
(agents.last_active_at, ten columns of music_credentials,
fantasy_lineups.credential), so no test could exercise those writes, and
touch_last_seen failed there on every call with a warning nobody read
(ops FIX-CI-SCHEMA-1223, 24.12.2026).

Reads every .py file in DIRS with the AST; nothing is imported or executed.
Collected are the column list of each INSERT and the SET list of each UPDATE
(ON CONFLICT ... DO UPDATE included), and each name is looked up in
information_schema.columns. Findings:
  - a table the database does not have;
  - a column its table does not have.
A missing table that every writing file also creates (CREATE TABLE IF NOT
EXISTS, as app/totp.py does at the first login) is named and not counted.

Not seen: a table or column name put together at run time, an INSERT without a
column list, SQL in .sql, .sh and .js files, and the files in SQLITE. The statements with a name put
together at run time are counted in the output.

tests/test_written_columns.py runs this against the CI database, the invariant
c-written-columns-exist against production.

Usage: check_written_columns.py [--db NAME]     default: moltstack

Prints one line per finding and the count last, which is what
scripts/selftest.py reads. Exit 0 when the count is 0, 1 otherwise, 2 when the
schema or the sources cannot be read.
"""
from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterator, NamedTuple

ROOT = Path(__file__).resolve().parent.parent
DIRS = ("agent", "agents", "app", "lib", "moltbook", "monitor", "operator", "ops",
        "scripts", "services", "workers")

# Files whose SQL goes to a SQLite store of their own, never to this database.
# Their tables are not looked up here; the tests named run those statements.
# data/listen_inhalt.sqlite: tests/test_listen_leser.py, tests/test_faden_radar.py
SQLITE = {"agents/listen_leser.py", "agents/faden_radar.py"}

# Stands for a value an f-string fills in at run time.
HOLE = "\x00"
NAME = r'"?([a-z_][a-z0-9_]*)"?'
INSERT = re.compile(r"\binsert\s+into\s+(?:public\.)?" + NAME
                    + r"(?:\s+as\s+\w+)?\s*\(([^()]*)\)", re.IGNORECASE)
UPDATE = re.compile(r"\bupdate\s+(?:only\s+)?(?:public\.)?" + NAME
                    + r"(?:\s+(?:as\s+)?(?!set\b)\w+)?\s+set\s+(?=[(" + HOLE + r"]|\"?\w+\"?\s*=)",
                    re.IGNORECASE)
UPSERT = re.compile(r"\bdo\s+update\s+set\s", re.IGNORECASE)
OPEN_NAME = re.compile(r"\b(?:insert\s+into|update)\s+(?:\w+\.)?" + HOLE, re.IGNORECASE)
SET_END = re.compile(r"\b(?:where|from|returning)\b|;", re.IGNORECASE)
COLUMN = re.compile(r"^" + NAME + r"$", re.IGNORECASE)
CREATE = re.compile(r"\bcreate\s+table\s+if\s+not\s+exists\s+(?:public\.)?" + NAME, re.IGNORECASE)
SQL_COMMENT = re.compile(r"--[^\n]*")


class Write(NamedTuple):
    table: str
    column: str
    where: str


def sql_strings(tree: ast.AST) -> list[tuple[int, str]]:
    """(line, text) of every string in the tree, docstrings left out."""
    skip: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            skip.add(id(node.value))
        elif isinstance(node, ast.JoinedStr):
            skip.update(id(part) for part in node.values)
    out = []
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            out.append((node.lineno, node.value))
        elif isinstance(node, ast.JoinedStr):
            out.append((node.lineno, "".join(
                part.value if isinstance(part, ast.Constant) else HOLE
                for part in node.values)))
    return out


def set_columns(text: str) -> list[str]:
    """Column names on the left of a SET list that starts at the head of `text`."""
    depth, quoted, item, items = 0, False, "", []
    for i, ch in enumerate(text):
        if ch == "'":
            quoted = not quoted
        elif not quoted:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth < 0:
                    break
            elif depth == 0:
                if ch == ",":
                    items.append(item)
                    item = ""
                    continue
                if SET_END.match(text, i) and not (i and (text[i - 1].isalnum() or text[i - 1] == "_")):
                    break
        item += ch
    items.append(item)
    names = []
    for entry in items:
        left, eq, _ = entry.partition("=")
        if eq:
            names += [n.strip() for n in left.strip().strip("()").split(",")]
        elif HOLE in left:
            names.append(HOLE)
    return names


def writes_in(source: str, rel: str) -> tuple[list[Write], int]:
    """The columns a file writes, and the statements whose names are open."""
    writes: list[Write] = []
    open_names = 0
    for line, raw in sql_strings(ast.parse(source)):
        text = SQL_COMMENT.sub("", raw)
        open_names += len(OPEN_NAME.findall(text))
        found = [(m.start(), m.group(1), m.group(2).split(",")) for m in INSERT.finditer(text)]
        found += [(m.start(), m.group(1), set_columns(text[m.end():])) for m in UPDATE.finditer(text)]
        inserts = sorted((m.start(), m.group(1)) for m in INSERT.finditer(text))
        for m in UPSERT.finditer(text):
            before = [table for start, table in inserts if start < m.start()]
            if before:
                found.append((m.start(), before[-1], set_columns(text[m.end():])))
        for _, table, names in found:
            for name in names:
                hit = COLUMN.match(name.strip())
                if hit:
                    writes.append(Write(table.lower(), hit.group(1).lower(), f"{rel}:{line}"))
                elif HOLE in name:
                    open_names += 1
    return writes, open_names


def sources(root: Path = ROOT) -> Iterator[tuple[str, str]]:
    for d in DIRS:
        for path in sorted((root / d).rglob("*.py")):
            if "node_modules" not in path.parts:
                yield str(path.relative_to(root)), path.read_text(encoding="utf-8")


def writes(root: Path = ROOT) -> tuple[list[Write], int]:
    out: list[Write] = []
    open_names = 0
    for rel, source in sources(root):
        if rel in SQLITE:
            continue
        found, n = writes_in(source, rel)
        out += found
        open_names += n
    return out, open_names


def on_demand(found: list[Write], have: dict[str, set[str]],
              created: dict[str, set[str]]) -> set[str]:
    """Missing tables that every file writing them creates first."""
    return {t for t in {w.table for w in found} - set(have)
            if {w.where.rpartition(":")[0] for w in found if w.table == t} <= created.get(t, set())}


def creators(root: Path = ROOT) -> dict[str, set[str]]:
    """The files that create a table themselves, per table."""
    out: dict[str, set[str]] = {}
    for rel, source in sources(root):
        for _, text in sql_strings(ast.parse(source)):
            for m in CREATE.finditer(text):
                out.setdefault(m.group(1).lower(), set()).add(rel)
    return out


def schema(db: str) -> dict[str, set[str]]:
    """Columns per table in the public schema of `db`."""
    sys.path.insert(0, str(ROOT))
    from app.db_login import db_host

    run = subprocess.run(
        ["psql", "-h", db_host(), "-U", "moltstack", "-d", db,
         "-X", "-A", "-t", "-F", "|", "-v", "ON_ERROR_STOP=1"],
        input="SELECT table_name, column_name FROM information_schema.columns "
              "WHERE table_schema = 'public'",
        capture_output=True, text=True, timeout=60, check=False)
    if run.returncode != 0:
        raise RuntimeError(f"psql exit {run.returncode}")
    out: dict[str, set[str]] = {}
    for line in run.stdout.splitlines():
        table, _, column = line.partition("|")
        if column:
            out.setdefault(table, set()).add(column)
    if not out:
        raise RuntimeError("no column in schema public")
    return out


def findings(found: list[Write], have: dict[str, set[str]]) -> list[str]:
    missing: dict[str, list[str]] = {}
    for w in found:
        if w.table not in have:
            missing.setdefault(f"{w.table}: no such table", []).append(w.where)
        elif w.column not in have[w.table]:
            missing.setdefault(f"{w.table}.{w.column}: no such column", []).append(w.where)
    return [f"{what}, written at {', '.join(sorted(set(where)))}"
            for what, where in sorted(missing.items())]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare written columns with a schema.")
    parser.add_argument("--db", default="moltstack")
    args = parser.parse_args(argv)
    try:
        found, open_names = writes()
        if not found:
            raise RuntimeError("no INSERT or UPDATE found in the sources")
        have = schema(args.db)
        later = on_demand(found, have, creators())
    except (OSError, RuntimeError, SyntaxError, subprocess.SubprocessError) as e:
        print(f"UNREADABLE: {type(e).__name__}: {e}", file=sys.stderr)
        print(-1)
        return 2
    result = findings([w for w in found if w.table not in later], have)
    for table in sorted(later):
        print(f"{table}: not there yet, created by the file that writes it")
    for line in result:
        print(line)
    print(f"{len({(w.table, w.column) for w in found})} columns of "
          f"{len({w.table for w in found})} tables compared, "
          f"{open_names} names put together at run time not compared")
    print(len(result))
    return 1 if result else 0


if __name__ == "__main__":
    raise SystemExit(main())
