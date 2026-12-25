#!/usr/bin/env python3
"""An identifier that is a key has one spelling.

A key in the database compares strings. A transaction hash, a wallet address
or a DID often has several spellings for one value (hex case, an 0x prefix,
EIP-55 checksum case, a trailing newline), and a UNIQUE constraint holds once
per spelling, not once per value. On 19.12.2026 one USDC transfer could be
claimed once per spelling of its hash (ops DEFEKT-DEPOSIT-1219); the sweep of
the same day (ops KLASSEN-SWEEP-1219, class K5) found the same shape on the
wallet bound to a DID and on the DID validators.

Two rules.

1. Schema (migrations/*.sql and init_db.sql). Every UNIQUE constraint,
   PRIMARY KEY or unique index that contains a column whose name carries one of
   TOKENS (tx_hash, hash, address, wallet, did, nonce, signature) is compliant
   when one of these holds:
     - the column type is not text (bytea, uuid, integers, ...);
     - a CHECK constraint on the table matches the column with `~` against a
       pattern that admits no upper-case letters;
     - a unique index is on lower(column);
     - config/identifier_columns.yaml registers the column.
   A registry entry carries a reason and one of three forms:
     canonical:   canonicalisers (file + function, which must exist in that
                  file) and writers (files, which must exist and name one of the
                  entry's tables);
     outside:     the writer lives in another repository; no file in this
                  repository may then insert into the table;
     pending:     a known open item (ops KLASSEN-SWEEP-1219), listed in the
                  report and in the test.
2. Python (app/**/*.py). re.match / re.search / re.compile with a pattern for
   an identifier (did:, spiffe:, 0x, eip155:) that ends in `$` is a finding:
   `$` also matches in front of a final "\\n", so "<id>\\n" passes as a second
   spelling. re.fullmatch, or `\\Z` at the end, is compliant. EXCEPTIONS lists
   the uses that make no decision on an identifier.

Last line is the number of findings. Exit 0 with none, 1 with some, 2 when a
file cannot be read.
"""
from __future__ import annotations

import ast
import os
import re
import sys

import yaml

TOKENS = {"hash", "address", "wallet", "did", "nonce", "signature"}
REGISTRY = "config/identifier_columns.yaml"
SQL_DIRS = ("migrations",)
SQL_FILES = ("init_db.sql",)
PY_DIRS = ("app",)
WRITER_DIRS = ("app", "monitor", "agents", "scripts", "services")
PENDING_REASON = "pending decision (ops KLASSEN-SWEEP-1219)"

# Column types whose values have one spelling by construction.
NON_TEXT = {
    "bytea", "uuid", "int", "int2", "int4", "int8", "integer", "bigint",
    "smallint", "serial", "bigserial", "smallserial", "boolean", "bool",
    "date", "timestamp", "timestamptz", "numeric", "real", "double",
}

IDENT_PREFIXES = ("did:", "spiffe:", "0x", "eip155:")

# (path, pattern) -> reason.
EXCEPTIONS = {
    ("app/usage.py", r"^did:[a-z0-9]+:.+$"):
        "templates a path segment into a metering key, no identity decision",
    ("app/usage.py", r"^0x[0-9a-f]{40}$"):
        "templates a path segment into a metering key, no identity decision",
    ("app/usage.py", r"^0x[0-9a-f]{64}$"):
        "templates a path segment into a metering key, no identity decision",
}

_KEYWORDS_AFTER_TYPE = {
    "not", "null", "default", "primary", "unique", "references", "check",
    "constraint", "generated", "collate",
}


# --------------------------------------------------------------------------- SQL

def _strip_comments(sql: str) -> str:
    """Drop `-- ...` to the end of the line, keeping line numbers."""
    return re.sub(r"--[^\n]*", "", sql)


def _balanced(text: str, open_at: int) -> tuple[str, int]:
    """Content between text[open_at] == '(' and its partner, and the end index."""
    depth = 0
    for i in range(open_at, len(text)):
        c = text[i]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return text[open_at + 1:i], i
    return text[open_at + 1:], len(text)


def _split_top(text: str) -> list[str]:
    out, depth, cur = [], 0, []
    for c in text:
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        if c == "," and depth == 0:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(c)
    if "".join(cur).strip():
        out.append("".join(cur))
    return out


def _name(raw: str) -> str:
    raw = raw.strip().strip('"').lower()
    if "." in raw:
        raw = raw.split(".")[-1].strip('"')
    return raw


def is_identifier_column(col: str) -> bool:
    return any(part in TOKENS for part in col.lower().split("_"))


def _canonical_regex(rx: str) -> bool:
    """A CHECK pattern is a canonical form when it admits no upper case."""
    return not re.search(r"A-[A-Z]", rx)


def _checks_in(expr: str) -> set[str]:
    """Columns that a CHECK expression matches with `~` against a canonical pattern."""
    out = set()
    for m in re.finditer(r"(?<![!\w])\(?\s*\"?(\w+)\"?\s*~(?!\*)\s*'([^']*)'", expr):
        if _canonical_regex(m.group(2)):
            out.add(m.group(1).lower())
    return out


class Schema:
    def __init__(self):
        self.keys: list[tuple[str, str, str, str]] = []   # (table, col, where, kind)
        self.types: dict[tuple[str, str], set[str]] = {}
        self.checks: set[tuple[str, str]] = set()
        self.lower_unique: set[tuple[str, str]] = set()
        self.tables: set[str] = set()

    def _coldef(self, table, text, where):
        parts = text.strip().split()
        if not parts:
            return
        col = _name(parts[0])
        words = []
        for w in parts[1:]:
            if w.lower().strip(",") in _KEYWORDS_AFTER_TYPE:
                break
            words.append(w)
        typ = (words[0].lower().split("(")[0] if words else "")
        self.types.setdefault((table, col), set()).add(typ)
        rest = " ".join(parts[1:])
        if re.search(r"\b(UNIQUE|PRIMARY\s+KEY)\b", rest, re.I):
            kind = "primary key" if re.search(r"PRIMARY\s+KEY", rest, re.I) else "unique"
            self.keys.append((table, col, where, kind))
        for m in re.finditer(r"\bCHECK\s*\(", rest, re.I):
            expr, _ = _balanced(rest, m.end() - 1)
            self.checks.update((table, c) for c in _checks_in(expr))

    def _key_cols(self, table, cols_text, where, kind):
        for c in _split_top(cols_text):
            c = c.strip()
            lower = re.fullmatch(r"lower\s*\(\s*\"?(\w+)\"?\s*\)", c, re.I)
            if lower:
                self.lower_unique.add((table, lower.group(1).lower()))
            elif re.fullmatch(r"\"?\w+\"?(\s+(ASC|DESC))?", c, re.I):
                self.keys.append((table, _name(c.split()[0]), where, kind))

    def add_file(self, path: str, sql: str):
        text = _strip_comments(sql)

        def where(pos):
            return f"{path}:{text.count(chr(10), 0, pos) + 1}"

        for m in re.finditer(r"CREATE\s+(?:UNLOGGED\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"
                             r"([\w.\"]+)\s*\(", text, re.I):
            table = _name(m.group(1))
            self.tables.add(table)
            body, _ = _balanced(text, m.end() - 1)
            offset = m.end()
            for item in _split_top(body):
                item_pos = offset + body.find(item)
                s = re.sub(r"^\s*CONSTRAINT\s+\"?\w+\"?\s+", "", item, flags=re.I).strip()
                head = " ".join(s.split("(")[0].split()).upper()
                if head in ("UNIQUE", "PRIMARY KEY"):
                    cols, _ = _balanced(s, s.index("("))
                    self._key_cols(table, cols, where(item_pos),
                                   "primary key" if head == "PRIMARY KEY" else "unique")
                elif head == "CHECK":
                    expr, _ = _balanced(s, s.index("("))
                    self.checks.update((table, c) for c in _checks_in(expr))
                elif head.startswith(("FOREIGN KEY", "EXCLUDE", "LIKE")):
                    continue
                else:
                    self._coldef(table, s, where(item_pos))

        for m in re.finditer(r"ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?([\w.\"]+)\s+([^;]*)",
                             text, re.I):
            table = _name(m.group(1))
            seg = m.group(2)
            base = m.start(2)
            for k in re.finditer(r"ADD\s+(?:CONSTRAINT\s+\"?\w+\"?\s+)?(UNIQUE|PRIMARY\s+KEY)\s*\(",
                                 seg, re.I):
                cols, _ = _balanced(seg, k.end() - 1)
                kind = "unique" if k.group(1).upper() == "UNIQUE" else "primary key"
                self._key_cols(table, cols, where(base + k.start()), kind)
            for k in re.finditer(r"ADD\s+(?:CONSTRAINT\s+\"?\w+\"?\s+)?CHECK\s*\(", seg, re.I):
                expr, _ = _balanced(seg, k.end() - 1)
                self.checks.update((table, c) for c in _checks_in(expr))
            for k in re.finditer(r"ADD\s+COLUMN\s+(?:IF\s+NOT\s+EXISTS\s+)?", seg, re.I):
                coldef = _split_top(seg[k.end():])
                if coldef:
                    self._coldef(table, coldef[0], where(base + k.start()))

        for m in re.finditer(r"CREATE\s+UNIQUE\s+INDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+NOT\s+EXISTS\s+)?"
                             r"(?:[\w.\"]+\s+)?ON\s+(?:ONLY\s+)?([\w.\"]+)\s*(?:USING\s+\w+\s*)?\(",
                             text, re.I):
            table = _name(m.group(1))
            cols, _ = _balanced(text, m.end() - 1)
            self._key_cols(table, cols, where(m.start()), "unique index")

    def text_typed(self, table, col) -> bool:
        types = self.types.get((table, col))
        if not types:
            return True                       # unknown type counts as text
        return any(t not in NON_TEXT for t in types)


def read_schema(root: str) -> Schema:
    schema = Schema()
    files = [os.path.join(root, f) for f in SQL_FILES]
    for d in SQL_DIRS:
        base = os.path.join(root, d)
        if os.path.isdir(base):
            files += [os.path.join(base, f) for f in sorted(os.listdir(base)) if f.endswith(".sql")]
    for full in files:
        if not os.path.exists(full):
            continue
        rel = os.path.relpath(full, root).replace(os.sep, "/")
        with open(full, encoding="utf-8") as fh:
            schema.add_file(rel, fh.read())
    return schema


def _defines(path: str, name: str) -> bool:
    """`name` is a module-level def, async def or assignment in `path`."""
    with open(path, encoding="utf-8") as fh:
        tree = ast.parse(fh.read(), filename=path)
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name:
            return True
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in n.targets):
            return True
        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.target.id == name:
            return True
    return False


def _writers_in_repo(root: str, table: str) -> list[str]:
    rx = re.compile(rf"INSERT\s+INTO\s+(?:public\.)?{re.escape(table)}\b", re.I)
    found = []
    for d in WRITER_DIRS:
        for dirpath, _, files in os.walk(os.path.join(root, d)):
            for f in files:
                if f.endswith(".py"):
                    full = os.path.join(dirpath, f)
                    with open(full, encoding="utf-8") as fh:
                        if rx.search(fh.read()):
                            found.append(os.path.relpath(full, root).replace(os.sep, "/"))
    return sorted(found)


def check_registry(root: str, registry: dict, schema: Schema) -> tuple[set, list[str]]:
    """The registered (table, col) pairs, and the findings about the registry itself."""
    registered: set[tuple[str, str]] = set()
    findings = []
    for i, entry in enumerate(registry.get("columns") or []):
        label = f"{REGISTRY} entry {i + 1}"
        cols = entry.get("columns") or []
        reason = (entry.get("reason") or "").strip()
        if not cols or not reason:
            findings.append(f"{label}: needs columns and a reason")
            continue
        pairs = []
        for c in cols:
            if "." not in c:
                findings.append(f"{label}: {c} is not table.column")
                continue
            t, col = c.lower().split(".", 1)
            if t not in schema.tables:
                findings.append(f"{label}: table {t} is in no migration")
            pairs.append((t, col))
        tables = {t for t, _ in pairs}
        kinds = [k for k in ("canonical", "outside", "pending") if k in entry]
        if len(kinds) != 1:
            findings.append(f"{label}: exactly one of canonical / outside / pending")
            continue
        kind = kinds[0]
        if kind == "canonical":
            spec = entry["canonical"] or {}
            canons = spec.get("canonicalisers") or []
            writers = spec.get("writers") or []
            if not canons or not writers:
                findings.append(f"{label}: canonical needs canonicalisers and writers")
            for c in canons:
                path = os.path.join(root, c.get("file", ""))
                if not os.path.isfile(path):
                    findings.append(f"{label}: canonicaliser file {c.get('file')} not found")
                elif not _defines(path, c.get("function", "")):
                    findings.append(f"{label}: {c.get('function')} is not defined in {c.get('file')}")
            for w in writers:
                path = os.path.join(root, w)
                if not os.path.isfile(path):
                    findings.append(f"{label}: writer {w} not found")
                    continue
                with open(path, encoding="utf-8") as fh:
                    src = fh.read()
                if not any(t in src for t in tables):
                    findings.append(f"{label}: writer {w} names none of {sorted(tables)}")
        elif kind == "outside":
            spec = entry["outside"] or {}
            if not spec.get("repo") or not spec.get("file"):
                findings.append(f"{label}: outside needs repo and file")
            for t in sorted(tables):
                here = _writers_in_repo(root, t)
                if here:
                    findings.append(f"{label}: {t} is written in this repository too: {', '.join(here)}")
        else:
            if entry["pending"] != PENDING_REASON:
                findings.append(f"{label}: pending must read {PENDING_REASON!r}")
        registered.update(pairs)
    return registered, findings


def check_schema(root: str) -> list[str]:
    schema = read_schema(root)
    reg_path = os.path.join(root, REGISTRY)
    registry = {}
    if os.path.exists(reg_path):
        with open(reg_path, encoding="utf-8") as fh:
            registry = yaml.safe_load(fh) or {}
    registered, findings = check_registry(root, registry, schema)
    seen = set()
    for table, col, where, kind in schema.keys:
        if not is_identifier_column(col) or (table, col) in seen:
            continue
        seen.add((table, col))
        if not schema.text_typed(table, col):
            continue
        if (table, col) in schema.checks or (table, col) in schema.lower_unique:
            continue
        if (table, col) in registered:
            continue
        findings.append(f"{where} {table}.{col} is a key ({kind}) without a canonical CHECK, "
                        f"a lower() unique index or an entry in {REGISTRY}")
    return findings


# ------------------------------------------------------------------------ Python

def _pattern_text(node) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value for v in node.values
                       if isinstance(v, ast.Constant) and isinstance(v.value, str))
    return None


def _ends_with_dollar(p: str) -> bool:
    if not p.endswith("$"):
        return False
    backslashes = len(p[:-1]) - len(p[:-1].rstrip("\\"))
    return backslashes % 2 == 0


def check_python_source(path: str, source: str) -> list[str]:
    tree = ast.parse(source, filename=path)
    findings = []
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and n.func.attr in ("match", "search", "compile")
                and isinstance(n.func.value, ast.Name) and n.func.value.id in ("re", "_re")
                and n.args):
            continue
        p = _pattern_text(n.args[0])
        if p is None or not p.lstrip("^").startswith(IDENT_PREFIXES):
            continue
        if not _ends_with_dollar(p) or (path, p) in EXCEPTIONS:
            continue
        findings.append(f"{path}:{n.lineno} re.{n.func.attr} with identifier pattern ending in $ "
                        f"(use re.fullmatch or \\Z)")
    return findings


def check_python(root: str) -> list[str]:
    findings = []
    for d in PY_DIRS:
        for dirpath, _, files in os.walk(os.path.join(root, d)):
            for f in sorted(files):
                if f.endswith(".py"):
                    full = os.path.join(dirpath, f)
                    rel = os.path.relpath(full, root).replace(os.sep, "/")
                    with open(full, encoding="utf-8") as fh:
                        findings.extend(check_python_source(rel, fh.read()))
    return findings


def check_tree(root: str) -> list[str]:
    return check_schema(root) + check_python(root)


def main() -> int:
    root = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    try:
        findings = check_tree(root)
    except (OSError, SyntaxError, UnicodeDecodeError, yaml.YAMLError) as exc:
        print(f"cannot read: {type(exc).__name__}: {exc}")
        print(2)
        return 2
    for line in findings:
        print(line)
    print(len(findings))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
