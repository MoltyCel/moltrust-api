#!/usr/bin/env python3
"""agents.public_key_hex has three writers: register-pop, first-key and rotate-key.

The column holds the key in force of a DID. register_agent_pop sets it once,
with the new row. first_key sets it once for a DID that was registered without
one (ops ERSTSCHLUESSEL-1224). rotate_key replaces it and, in the same
transaction, stores the retired key in agent_key_history and raises
key_rotated. A further writer would replace a key without either, and the
retired key would be missing from the DID document. That was the case for
/vc/register-key in moltguard until 2026-12-24 (ops FIX-REGISTERKEY-1223);
moltguard checks its own side in CI.

This check executes nothing. It reads the .py files (AST), .sql and .sh files
of the checkout and reports

  - a statement that writes agents.public_key_hex outside WRITERS,
  - a write to agents, or to a table named at run time together with
    public_key_hex, whose target cannot be read from the source,
  - an entry in WRITERS that matches nothing any more,
  - a rotate_key without the history row or without the event,
  - a rotate_key that leaves the anchor of the retired key on the row,
  - a first_key that could replace a key, keeps no record, or no longer asks
    for the API key of the DID or for the signature by the new key,
  - a GET /identity/key that no longer asks whether the key was entered after
    the registration; it would name the anchor of the registration for a key
    that did not exist yet (ops FIX-ANKER-ROTATION-1225).

It does not see a statement assembled from variables that name neither the
table nor the column, nor a write by hand on the server.

Prints one line per finding and the count last, which is what
scripts/selftest.py reads. Exit 0 when the count is 0, 1 otherwise, 2 when
this is not the right checkout.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SELF = "scripts/check_agent_key_writers.py"  # names the patterns it looks for
SKIP = {"tests", "venv", ".venv", "node_modules", "site-packages", ".git"}

MAIN = "app/main.py"
ROTATE = "rotate_key"
FIRST = "first_key"
READ = "get_agent_public_key"
# (file, function) for Python, (file, "") for SQL. A new writer needs a line
# here, and with it the answer to where the retired key goes.
WRITERS = {
    (MAIN, "register_agent_pop"): "first key, inserted with the agent row",
    (MAIN, ROTATE): "keeps the retired key and raises key_rotated",
    (MAIN, FIRST): "first key of a DID registered without one, only while it has none",
    ("app/migrations/2026-07-02_agents_public_key_hex_unique.sql", ""):
        "one-off, cleared a duplicate test key",
    ("migrations/2026-10-18_v6_testdid_key.sql", ""):
        "one-off, first key of our own test DID, only while it had none",
}

HOLE = "{}"  # stands for a part of a string that is not a literal
_AGENTS = r'(?:public\.)?"?agents"?(?![\w.])'
_COLUMN = re.compile(r"\bpublic_key_hex\b", re.I)
_WRITES_AGENTS = re.compile(rf"\b(?:UPDATE(?:\s+ONLY)?|INSERT\s+INTO|MERGE\s+INTO|COPY)\s+{_AGENTS}", re.I)
_WRITES_HOLE = re.compile(r"\b(?:UPDATE|INSERT\s+INTO|MERGE\s+INTO|COPY)\s+\{\}", re.I)
_INSERT_COLUMNS = re.compile(rf"\b(?:INSERT\s+INTO|COPY)\s+{_AGENTS}(?:\s+AS\s+\w+)?\s*\(([^)]*)\)", re.I)
_ASSIGNS = re.compile(r'"?\bpublic_key_hex\b"?\s*=|\bSET\s*\([^)]*\bpublic_key_hex\b', re.I)
_SET_HOLE = re.compile(r"\bSET\s+\{\}|\bSET\b[^;]*?,\s*\{\}\s*=", re.I)
_SET_CLAUSE = re.compile(r"\bSET\b(.*?)(?=\bWHERE\b|\bFROM\b|\bRETURNING\b|\Z)", re.I | re.S)


def writes_key(statement: str) -> bool:
    """Does this SQL write agents.public_key_hex, or could it, unreadably?"""
    if _WRITES_HOLE.search(statement) and _COLUMN.search(statement):
        return True
    if not _WRITES_AGENTS.search(statement):
        return False
    for m in _INSERT_COLUMNS.finditer(statement):
        if _COLUMN.search(m.group(1)) or HOLE in m.group(1):
            return True
    if _SET_HOLE.search(statement):
        return True
    return any(_ASSIGNS.search(m.group(0)) for m in _SET_CLAUSE.finditer(statement))


def _text(node: ast.AST) -> str | None:
    """The text of a string expression, HOLE for each part that is no literal."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else HOLE for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _text(node.left), _text(node.right)
        if left is None and right is None:
            return None
        return (HOLE if left is None else left) + (HOLE if right is None else right)
    return None


def writers_in_python(source: str, rel: str) -> list[tuple[str, int]]:
    """(enclosing function, line) of each string that writes the key."""
    out: list[tuple[str, int]] = []

    def visit(node: ast.AST, function: str) -> None:
        text = _text(node)
        if text is not None:
            if writes_key(text):
                out.append((function, node.lineno))
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(ast.parse(source, rel), "")
    return out


def writers_in_text(source: str, comment: str) -> list[tuple[str, int]]:
    """The same for SQL and shell files, statement by statement."""
    source = re.sub(rf"{comment}.*", "", source)
    out, line = [], 1
    for statement in source.split(";"):
        if writes_key(statement):
            lead = len(statement) - len(statement.lstrip())
            out.append(("", line + statement[:lead].count("\n")))
        line += statement.count("\n")
    return out


def _files(root: Path) -> list[Path]:
    return sorted(
        p for p in root.rglob("*")
        if p.suffix in (".py", ".sql", ".sh") and p.is_file()
        and not SKIP & set(p.relative_to(root).parts)
    )


# What a listed writer has to do beside the write, and what the route that shows
# the key has to ask: ("sql", pattern, gap) looks at the strings, ("text", value,
# gap) for one string, ("call", name, gap) for a call. That they also decide the
# answer is held by tests/test_first_key.py and
# tests/test_key_anchor_after_rotation.py.
DUTIES = {
    ROTATE: [
        ("sql", r"\bINSERT\s+INTO\s+agent_key_history\b", "stores no row in agent_key_history"),
        ("text", "key_rotated", "raises no key_rotated"),
        ("sql", r"\bUPDATE\s+agents\s+SET\b.*\bkey_anchor_tx\s*=\s*NULL\b",
         "leaves the anchor of the retired key"),
    ],
    FIRST: [
        ("sql", r"\bUPDATE\s+agents\s+SET\b.*\bWHERE\b.*\bpublic_key_hex\s+IS\s+NULL\b",
         "can replace a key that is there"),
        ("sql", r"\bINSERT\s+INTO\s+agent_first_key\b", "stores no row in agent_first_key"),
        ("call", "resolve_did_from_api_key", "does not ask which DID the API key belongs to"),
        ("call", "verify_challenge", "does not check the challenge"),
        ("call", "verify_first_key", "does not check the signature by the new key"),
    ],
    READ: [
        ("sql", r"\bFROM\s+agent_key_history\b", "does not ask whether the key was rotated"),
        ("sql", r"\bFROM\s+agent_first_key\b", "does not ask whether the key was entered later"),
    ],
}


def duty_gaps(source: str) -> list[str]:
    """What rotate_key, first_key and get_agent_public_key no longer do."""
    functions = {n.name: n for n in ast.walk(ast.parse(source))
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in DUTIES}
    out = []
    for name, duties in DUTIES.items():
        if name not in functions:
            out.append(f"{MAIN}: {name} not found")
            continue
        nodes = list(ast.walk(functions[name]))
        texts = [t for t in map(_text, nodes) if t is not None]
        calls = {getattr(n.func, "attr", getattr(n.func, "id", None)) for n in nodes if isinstance(n, ast.Call)}
        for kind, what, gap in duties:
            met = {"sql": lambda: any(re.search(what, t, re.I | re.S) for t in texts),
                   "text": lambda: what in texts,
                   "call": lambda: what in calls}[kind]()
            if not met:
                out.append(f"{MAIN}: {name} {gap}")
    return out


def findings(root: Path = ROOT) -> list[str]:
    out, used = [], set()
    for path in _files(root):
        rel = path.relative_to(root).as_posix()
        if rel == SELF:
            continue
        source = path.read_text(encoding="utf-8", errors="replace")
        if not re.search(r"\bagents\b|public_key_hex", source, re.I):
            continue
        if path.suffix == ".py":
            try:
                found = writers_in_python(source, rel)
            except SyntaxError as e:
                out.append(f"{rel}: not parseable ({e.msg}, line {e.lineno})")
                continue
        else:
            found = writers_in_text(source, "--" if path.suffix == ".sql" else r"(?m:^)\s*#")
        for function, line in found:
            if (rel, function) in WRITERS:
                used.add((rel, function))
            else:
                where = f" in {function}" if function else ""
                out.append(f"{rel}:{line}: writes agents.public_key_hex{where}")
    for rel, function in sorted(set(WRITERS) - used):
        out.append(f"{rel}: {function or 'the file'} is listed as a writer and writes nothing")
    out.extend(duty_gaps((root / MAIN).read_text(encoding="utf-8")))
    return out


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else ROOT
    if not (root / MAIN).is_file():
        # Nothing read is not nothing found.
        print(f"  {root / MAIN} missing, wrong checkout")
        return 2
    found = findings(root)
    for line in found:
        print(f"  {line}")
    if not found:
        print("  agents.public_key_hex written only by the listed writers")
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
