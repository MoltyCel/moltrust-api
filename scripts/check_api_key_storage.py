#!/usr/bin/env python3
"""No statement puts a key into api_keys, or looks one up, past app/api_key_store.py.

`api_keys.key` holds a digest (ops FIX-APIKEY-HASH). Five paths issue keys and
sixteen statements look one up; the next one written the old way would either
store a key again or find no row. This check reads the Python files of the repo
(AST, nothing is imported or executed) and counts

- an INSERT into api_keys whose `key` is not `stored_form(...)`,
- a comparison `key = ANY($n::text[])` whose parameter is not `lookup_forms(...)`,
- any other comparison of `key` with a parameter, and any `SET key =`,
- a statement that reads `key` back, apart from the one that fills the digests
  at startup,
- such a statement that is not passed as a literal to the call that runs it,
  because then its parameters cannot be read here.

Prints one line per finding and the count last, which is what
scripts/selftest.py reads. Exit 0 when the count is 0, 1 otherwise.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DIRS = ("app", "agent", "agents", "lib", "moltbook", "monitor", "operator", "scripts", "services", "workers")
# The conversion of the old rows writes `key` on purpose; this file names the patterns.
EXEMPT = {"scripts/hash_api_keys.py", "scripts/check_api_key_storage.py"}
# load_api_keys: every value goes through as_stored() into API_KEY_DIGESTS.
MAY_READ = {("app/main.py", "SELECT key FROM api_keys WHERE active = TRUE")}

COLUMN = r"(?<![\w.])(?:\w+\.)?key"
ANY_PARAM = re.compile(COLUMN + r"\s*=\s*ANY\s*\(\s*\$(\d+)(?:::text\[\])?\s*\)", re.I)
OTHER_COMPARISON = re.compile(COLUMN + r"\s*(?:=|<>|!=|\bIN\b|\bLIKE\b)\s*\(?\s*(?:\$\d|%s|%\(|\{|:\w)", re.I)
SET_KEY = re.compile(r"\bSET\s+(?:[^;]*?,\s*)?key\s*=", re.I)
INSERT = re.compile(r"INSERT\s+INTO\s+api_keys\s*\(([^)]*)\)\s*(?:VALUES\s*\(|SELECT\s+)(.*)", re.I | re.S)
READS_KEY = re.compile(r"SELECT\b(?:(?!\bFROM\b).)*?" + COLUMN + r"\b(?:(?!\bFROM\b).)*\bFROM\s+api_keys\b", re.I | re.S)


def _text(node: ast.AST) -> str | None:
    """A string literal; an f-string with `{` where a value goes in."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "{" for v in node.values)
    return None


def _is_call_to(node: ast.AST | None, name: str) -> bool:
    if not isinstance(node, ast.Call):
        return False
    f = node.func
    return (f.id if isinstance(f, ast.Name) else getattr(f, "attr", None)) == name


def _inserted_param(sql: str) -> int | None:
    """n of the `$n` that fills `key` in an INSERT, 0 when it is something else,
    None when the statement does not fill `key`."""
    m = INSERT.search(sql)
    if not m:
        return None
    columns = [c.strip().lower() for c in m.group(1).split(",")]
    if "key" not in columns:
        return None
    values = m.group(2).split(",")
    i = columns.index("key")
    p = re.match(r"\s*\$(\d+)", values[i]) if i < len(values) else None
    return int(p.group(1)) if p else 0


def _statement(sql: str, call: ast.Call | None, rel: str) -> list[str]:
    def param(n: int) -> ast.AST | None:
        # fetchval(sql, $1, $2, ...): the statement is args[0], so $n is args[n].
        return call.args[n] if call is not None and n < len(call.args) else None

    out = []
    inserted = _inserted_param(sql)
    if inserted is not None and not (inserted and _is_call_to(param(inserted), "stored_form")):
        out.append("INSERT fills key with something other than stored_form(...)")
    for m in ANY_PARAM.finditer(sql):
        if not _is_call_to(param(int(m.group(1))), "lookup_forms"):
            out.append(f"${m.group(1)} is compared with key and is not lookup_forms(...)")
    if OTHER_COMPARISON.search(ANY_PARAM.sub("", sql)):
        out.append("key is compared with a value directly")
    if SET_KEY.search(sql):
        out.append("SET key")
    if READS_KEY.search(sql) and (rel, " ".join(sql.split())) not in MAY_READ:
        out.append("reads key back")
    return out


def findings(source: str, rel: str) -> list[str]:
    tree = ast.parse(source)
    first_arg = {id(n.args[0]): n for n in ast.walk(tree) if isinstance(n, ast.Call) and n.args}
    inside = {id(v) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for v in n.values}
    out = []
    for node in ast.walk(tree):
        sql = _text(node) if id(node) not in inside else None
        if sql is None or not re.search(r"\b(?:FROM|JOIN|INTO|UPDATE)\s+api_keys\b", sql, re.I):
            continue
        out += [f"{rel}:{node.lineno}: {f}" for f in _statement(sql, first_arg.get(id(node)), rel)]
    return out


def scan(repo: Path) -> tuple[list[str], int]:
    out, statements = [], 0
    for d in DIRS:
        for path in sorted((repo / d).rglob("*.py")):
            rel = path.relative_to(repo).as_posix()
            if rel in EXEMPT:
                continue
            source = path.read_text(encoding="utf-8", errors="replace")
            if "api_keys" not in source:
                continue
            statements += source.count("api_keys")
            out += findings(source, rel)
    return out, statements


def main(argv: list[str]) -> int:
    found, seen = scan(Path(argv[1]) if len(argv) > 1 else REPO)
    if not seen:
        # A check that reads nothing must not answer 0.
        found = ["no mention of api_keys found: wrong directory?"]
    for line in found:
        print(f"  {line}")
    if not found:
        print("  every statement on api_keys.key goes through app/api_key_store.py")
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
