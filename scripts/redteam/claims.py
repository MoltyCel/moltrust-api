#!/usr/bin/env python3
"""Claims register for the standing red-team path (ops REDTEAM-1, criterion 2).

A claim is a written security promise about a route in docs/claims/routes.json:
"requires a valid interaction proof", "admin endpoint", "chain validation",
"never anchors from the productive wallet". Every external finding so far was
one of these, sitting in this repository, that the code did not enforce.

This script finds the candidates. It does not decide which of them is a
promise; docs/claims/register.json does, one entry per candidate, and every
entry is either

  claim        with the attack test that tries to break it, or
  not_a_claim  with a one-line reason.

A candidate without an entry turns CI red (``--check``). That is the point:
a new sentence that promises something about an inventoried route cannot land
without someone deciding what it promises and how it is attacked.

Sources, per inventoried route:
  docstring   the handler's docstring
  comment     comments inside the handler body
  helper      docstrings and comments of the functions in app/ the handler
              calls, up to HELPER_DEPTH hops; the comment above each module
              constant those functions read; the module docstring and head
              comment of the files they live in. The ANCHOR_DAILY_BUDGET
              comment (finding of 01.12.2026) and the head of
              app/swarm/anti_collusion.py (07.12.2026) sit there, not in a
              handler. A helper sentence is one candidate however many routes
              reach it; ``routes`` lists them.
  openapi     summary and description in the generated OpenAPI document
  agent-card  skills in .well-known/agent-card.json that name the route
  llms        lines of api-llms.txt / llms.txt that name the route    (moltrust-web)
  developers  text of developers.html near the route                 (moltrust-web)

The two moltrust-web sources live in another repository. They are read when
``--web PATH`` points at a checkout, and their candidates are stored in the
register like any other; ``--check`` without ``--web`` compares only the
in-repo sources, so CI on this repository does not depend on a second
checkout. The weekly red-team run passes ``--web``.

Usage:
  python scripts/redteam/claims.py [--web ~/moltrust-web]          # write candidates.json
  python scripts/redteam/claims.py --check [--web ...]             # exit 1 on drift
  python scripts/redteam/claims.py --unregistered                  # list candidates without entry
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import html
import inspect
import io
import json
import re
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CLAIMS_DIR = ROOT / "docs" / "claims"
ROUTES = CLAIMS_DIR / "routes.json"
CANDIDATES = CLAIMS_DIR / "candidates.json"
REGISTER = CLAIMS_DIR / "register.json"
AGENT_CARD = ROOT / ".well-known" / "agent-card.json"
HELPER_DEPTH = 2
# Plumbing every handler reaches. Their docstrings describe the plumbing, not a
# promise about the route that calls them, and they would attach to all of them.
HELPER_SKIP = {"get", "set", "execute", "fetch", "fetchrow", "fetchval", "acquire", "json",
               "dumps", "loads", "info", "warning", "error", "debug", "exception", "append",
               "items", "keys", "values", "format", "join", "split", "strip", "lower", "upper",
               "replace", "startswith", "endswith", "isoformat", "now", "utcnow", "with_hint",
               "JSONResponse", "HTTPException", "Response", "len", "str", "int", "float",
               "dict", "list", "isinstance", "getattr", "hasattr", "min", "max", "sorted"}
WEB_SOURCES = {"llms": ("api-llms.txt", "llms.txt"), "developers": ("developers.html",)}

# A sentence is a candidate when it says what is checked, required, refused,
# signed or guaranteed. Wide on purpose: a sentence that is not a promise costs
# one not_a_claim line, a promise that is not a candidate is the defect class.
PROMISE = re.compile(
    r"\b(verif\w*|validat\w*|valid|requires?|required|only|must|never|cannot|can't|"
    r"signed|signs?|signature|authenticat\w*|authori[sz]\w*|admin\w*|owner\w*|"
    r"revok\w*|proof|checks?|checked|reject\w*|refus\w*|den(y|ies|ied)|guarantee\w*|"
    r"tamper\w*|chain|budget|cap|limit\w*|rate.limit\w*|sybil|collusion|replay|"
    r"nonce|expir\w*|fail.closed|fail.open|withheld|anchored|on-chain|onchain|"
    r"independent\w*|trustless|immutable|binding|bound)\b",
    re.IGNORECASE,
)
SENTENCE_SPLIT = re.compile(r"(?<=[.!?;:])\s+(?=[A-Z`\"'(])|\n\s*\n|\n\s*[-*•]\s+")


def _norm(text: str) -> str:
    return " ".join(text.split())


def _sentences(text: str) -> list[str]:
    out = []
    for part in SENTENCE_SPLIT.split(text or ""):
        s = _norm(part).strip("-*• ")
        if len(s) >= 12 and PROMISE.search(s):
            out.append(s)
    return out


def _key(route_key: str, source: str, wording: str) -> str:
    h = hashlib.sha256(f"{route_key}\x00{source}\x00{_norm(wording).lower()}".encode()).hexdigest()
    return h[:16]


def _route_key(r: dict) -> str:
    return ",".join(r["methods"]) + " " + r["path"]


# --- in-repo sources -------------------------------------------------------------
def _handler(location: str):
    rel, line = location.rsplit(":", 1)
    path = ROOT / rel
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            first = min([d.lineno for d in node.decorator_list] + [node.lineno])
            if first <= int(line) <= node.lineno:
                return path, node
    return path, None


def _comments(path: Path, node) -> list[tuple[int, str]]:
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    seg = "".join(lines[node.lineno - 1:node.end_lineno])
    out, block, start = [], [], None
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(seg).readline))
    except (tokenize.TokenError, IndentationError):
        return out
    last = None
    for t in toks:
        if t.type == tokenize.COMMENT:
            ln = node.lineno + t.start[0] - 1
            text = t.string.lstrip("#").strip()
            if block and last is not None and ln == last + 1:
                block.append(text)
            else:
                if block:
                    out.append((start, " ".join(block)))
                block, start = [text], ln
            last = ln
    if block:
        out.append((start, " ".join(block)))
    return out


def in_repo_candidates(routes: list[dict], openapi: dict | None) -> list[dict]:
    card = json.loads(AGENT_CARD.read_text(encoding="utf-8")) if AGENT_CARD.exists() else {}
    out = []
    for r in routes:
        rk = _route_key(r)
        path, node = _handler(r["location"])
        rel = str(path.relative_to(ROOT))
        if node is not None:
            doc = ast.get_docstring(node) or ""
            if doc:
                dl = node.body[0].lineno
                for s in _sentences(doc):
                    out.append(dict(route=rk, source="docstring", location=f"{rel}:{dl}", wording=s))
            for ln, text in _comments(path, node):
                for s in _sentences(text):
                    out.append(dict(route=rk, source="comment", location=f"{rel}:{ln}", wording=s))
        if openapi:
            item = openapi.get("paths", {}).get(r["path"], {})
            for m in r["methods"]:
                op = item.get(m.lower()) or {}
                for field in ("summary", "description"):
                    for s in _sentences(op.get(field) or ""):
                        if field == "description" and node is not None and s in _sentences(ast.get_docstring(node) or ""):
                            continue  # FastAPI copies the docstring; counted once, as docstring
                        out.append(dict(route=rk, source="openapi", location=f"openapi:{m} {r['path']}:{field}", wording=s))
        for i, skill in enumerate(card.get("skills", [])):
            blob = json.dumps(skill, ensure_ascii=False)
            if r["path"].split("{")[0].rstrip("/") and r["path"].split("{")[0].rstrip("/") in blob:
                for field in ("name", "description"):
                    for s in _sentences(skill.get(field) or ""):
                        out.append(dict(route=rk, source="agent-card",
                                        location=f".well-known/agent-card.json:skills[{i}].{field}", wording=s))
    return out


# --- helpers reached by the handler -----------------------------------------------------
class _Index:
    """name -> [(path, FunctionDef)] over app/, plus per-file constants and heads."""

    def __init__(self) -> None:
        self.defs: dict[str, list] = {}
        self.consts: dict[Path, dict[str, int]] = {}
        self.trees: dict[Path, ast.Module] = {}
        self.lines: dict[Path, list[str]] = {}
        for p in sorted((ROOT / "app").rglob("*.py")):
            if "test_harness" in p.parts:
                continue
            text = p.read_text(encoding="utf-8")
            try:
                tree = ast.parse(text)
            except SyntaxError:
                continue
            self.trees[p], self.lines[p] = tree, text.splitlines()
            self.consts[p] = {}
            for node in tree.body:
                if isinstance(node, ast.Assign):
                    for t in node.targets:
                        if isinstance(t, ast.Name) and t.id.isupper():
                            self.consts[p][t.id] = node.lineno
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.defs.setdefault(node.name, []).append((p, node))

    def calls(self, node) -> set[str]:
        out = set()
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call):
                f = sub.func
                n = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
                if n and n not in HELPER_SKIP:
                    out.add(n)
        return out

    def comment_above(self, path: Path, line: int) -> tuple[int, str] | None:
        lines, i, block = self.lines[path], line - 2, []
        while i >= 0 and lines[i].lstrip().startswith("#"):
            block.insert(0, lines[i].lstrip().lstrip("#").strip())
            i -= 1
        return (i + 2, " ".join(block)) if block else None

    def head(self, path: Path) -> list[tuple[int, str]]:
        out = []
        doc = ast.get_docstring(self.trees[path])
        if doc:
            out.append((1, doc))
        lines, block, start = self.lines[path], [], None
        for i, l in enumerate(lines[:80]):
            if l.startswith("#") and not l.startswith("#!"):
                block.append(l.lstrip("#").strip())
                start = start or i + 1
            elif block and not l.strip():
                continue
            elif block:
                break
        if block:
            out.append((start, " ".join(block)))
        return out


def helper_candidates(routes: list[dict]) -> list[dict]:
    idx = _Index()
    found: dict[tuple, dict] = {}

    def add(path, line, wording, rk):
        rel = str(path.relative_to(ROOT))
        k = (rel, line, wording)
        if k not in found:
            found[k] = dict(source="helper", location=f"{rel}:{line}", wording=wording, routes=set())
        found[k]["routes"].add(rk)

    for r in routes:
        rk = _route_key(r)
        hpath, hnode = _handler(r["location"])
        if hnode is None:
            continue
        frontier, seen = idx.calls(hnode), {hnode.name}
        for _ in range(HELPER_DEPTH):
            nxt = set()
            for name in sorted(frontier - seen):
                seen.add(name)
                for path, node in idx.defs.get(name, []):
                    doc = ast.get_docstring(node) or ""
                    if doc:
                        for s_ in _sentences(doc):
                            add(path, node.body[0].lineno, s_, rk)
                    for ln, text in _comments(path, node):
                        for s_ in _sentences(text):
                            add(path, ln, s_, rk)
                    used = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
                    for cname in sorted(used & set(idx.consts[path])):
                        c = idx.comment_above(path, idx.consts[path][cname])
                        if c:
                            for s_ in _sentences(c[1]):
                                add(path, c[0], s_, rk)
                    if path.name != "main.py":
                        for ln, text in idx.head(path):
                            for s_ in _sentences(text):
                                add(path, ln, s_, rk)
                    nxt |= idx.calls(node)
            frontier = nxt
    out = []
    for c in found.values():
        rs = sorted(c.pop("routes"))
        c["route"] = rs[0] if len(rs) == 1 else f"{len(rs)} routes"
        c["routes"] = rs
        out.append(c)
    return out


# --- moltrust-web sources ---------------------------------------------------------
_TAG = re.compile(r"<[^>]+>")


def web_candidates(routes: list[dict], web: Path) -> list[dict]:
    out = []
    for source, files in WEB_SOURCES.items():
        for fname in files:
            f = web / fname
            if not f.exists():
                continue
            raw = f.read_text(encoding="utf-8")
            lines = raw.splitlines()
            for r in routes:
                stem = r["path"].split("{")[0].rstrip("/")
                if len(stem) < 4:
                    continue
                pat = re.compile(re.escape(stem) + r"(?![\w-])")
                for i, line in enumerate(lines):
                    if not pat.search(line):
                        continue
                    # The line naming the route and the two after it carry what is said about it.
                    window = " ".join(lines[i:i + 3])
                    text = html.unescape(_TAG.sub(" ", window)) if fname.endswith(".html") else window
                    for s in _sentences(text):
                        out.append(dict(route=_route_key(r), source=source,
                                        location=f"moltrust-web:{fname}:{i + 1}", wording=s))
    return out


# --- assembly ------------------------------------------------------------------------
def build(web: Path | None) -> list[dict]:
    routes = json.loads(ROUTES.read_text(encoding="utf-8"))["routes"]
    openapi = None
    try:
        sys.path.insert(0, str(ROOT))
        from scripts.redteam.inventory import _placeholder_env
        _placeholder_env()
        from app.main import app
        openapi = app.openapi()
    except Exception as e:  # noqa: BLE001 — reported, and the check then fails on the missing source
        sys.stderr.write(f"openapi not available: {type(e).__name__}: {e}\n")
        raise
    cands = in_repo_candidates(routes, openapi) + helper_candidates(routes)
    if web is not None:
        cands += web_candidates(routes, web)
    seen, uniq = set(), []
    for c in cands:
        # A helper sentence is keyed by where it stands, not by which routes reach it:
        # a new caller must not turn an already decided sentence into a new candidate.
        anchor = c["location"].rsplit(":", 1)[0] if c["source"] == "helper" else c["route"]
        c["key"] = _key(anchor, c["source"], c["wording"])
        if c["key"] in seen:
            continue
        seen.add(c["key"])
        uniq.append(c)
    uniq.sort(key=lambda c: (c["route"], c["source"], c["location"], c["key"]))
    return uniq


def render(cands: list[dict], web: bool) -> str:
    return json.dumps({
        "generated_by": "scripts/redteam/claims.py",
        "web_sources_included": web,
        "count": len(cands),
        "candidates": cands,
    }, indent=2, ensure_ascii=False) + "\n"


def load_register() -> dict[str, dict]:
    if not REGISTER.exists():
        return {}
    return {e["key"]: e for e in json.loads(REGISTER.read_text(encoding="utf-8"))["entries"]}


def unregistered(cands: list[dict]) -> list[dict]:
    reg = load_register()
    return [c for c in cands if c["key"] not in reg]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--web", type=Path)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--unregistered", action="store_true")
    args = ap.parse_args()
    cands = build(args.web.expanduser() if args.web else None)
    if args.unregistered:
        for c in unregistered(cands):
            print(json.dumps(c, ensure_ascii=False))
        return 0
    if args.check:
        rc = 0
        missing = [c for c in unregistered(cands)
                   if args.web or c["source"] not in WEB_SOURCES]
        if missing:
            sys.stderr.write(f"{len(missing)} claim candidate(s) without an entry in "
                             f"docs/claims/register.json:\n")
            for c in missing[:40]:
                sys.stderr.write(f"  {c['key']} {c['route']} [{c['source']}] {c['location']}: "
                                 f"{c['wording'][:120]}\n")
            rc = 1
        return rc
    CANDIDATES.write_text(render(cands, args.web is not None), encoding="utf-8")
    print(f"{len(cands)} candidates written to {CANDIDATES.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
