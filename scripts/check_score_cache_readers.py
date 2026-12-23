#!/usr/bin/env python3
"""No route hands out the raw value of trust_score_cache, and none turns a
withheld score into a number (ops DEFEKT-SPIFFE-SCORE-1223, DEFEKT-SCORE-NULL-1223).

The score column holds -1.0 for a withheld score, and a row stays after its
validity period. app/swarm/trust_score.py translates the first and recomputes
the second; whoever reads the column directly gets neither. Until 23.12.2026
GET /identity/spiffe/{uri} and GET /attestations/{id} did, and showed an agent
with too few endorsers as -1.0, grade F.

Read from the source with the AST: every string under app/ and services/ that
selects the score from trust_score_cache has to carry both `score >= 0` and
`cache_valid_until > now` in the statement. Anything else goes through
compute_phase2_score. EXCEPTIONS names the readers that may differ, with a
reason; an entry nothing needs any more is a problem too.

compute_phase2_score answers None for a withheld score. `result["score"] or 0`
and `result.get("score", 0.0)` make a number of it: until 23.12.2026
GET /x402/verify and GET /a2a/agent-card/{did} answered 0.0, the worst score
there is, for every agent with too few endorsers. The same files are read for
that; FALLBACKS names the places that may, with a reason.

Not seen: a statement put together at run time from parts that do not name the
table, a database view over the table, SQL in .sql files, a fallback on a score
held under a name other than those in SCORE_NAMES.

With --live, asked of the running API: for the DIDs in PROBES, /attestations,
/x402/verify and /a2a/agent-card have to state the value and the withheld flag
that /skill/trust-score states, /attestations its expiry too. At least one of
them has to be withheld, or the run proved nothing and ends UNREADABLE.
/identity/spiffe is not asked, no SPIFFE ID is bound for this check;
tests/test_score_cache_raw_value.py covers it.

Last line is NO RAW SCORE, or the number of problems. Exit 0, 1, and 2 when a
source or the API cannot be read.
"""
from __future__ import annotations

import argparse
import ast
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
SOURCES = ("app", "services")
OWNER = "app/swarm/trust_score.py"
EXCEPTIONS = {
    ("app/anomaly.py", "_check_score_drop"):
        "Compares an older score with the current one and returns a flag, no score. "
        "It selects score >= 0; the row is older than its validity on purpose.",
    ("app/explorer/routes.py", "get_agent"):
        "Shows a negative value as withheld. The router is mounted by app/main_dev.py "
        "only, not by the deployed app/main.py (tests/test_check_score_cache_readers.py).",
}
FALLBACKS = {
    ("app/main.py", "get_trust_score"):
        "The argument of compute_flags, called only when the score is not withheld.",
    ("app/erc8004.py", "build_registration_file"):
        "The average of the ratings (1 to 5), printed only when there is a rating.",
}
SCORE_NAMES = ("score", "trust_score")
# Our own agents: TrustScout (a score) and moltrust-vet (withheld, no endorsers).
PROBES = ("did:moltrust:d34ed796a4dc4698", "did:moltrust:157224190be24072")

FUNC = (ast.FunctionDef, ast.AsyncFunctionDef)
READS = re.compile(r"\bselect\b(?P<columns>(?:(?!\bfrom\b).)*?)\bfrom\b[^;]*?\btrust_score_cache\b", re.I | re.S)
COLUMN = re.compile(r"\bscore\b|(?<!\()\*", re.I)
NOT_WITHHELD = re.compile(r"\bscore\s*>=\s*0(?:\.0+)?(?![\d.])", re.I)
STILL_VALID = re.compile(r"\bcache_valid_until\s*>=?\s*(?:now\(\)|current_timestamp|\$\d+)", re.I)


def _text(node: ast.AST) -> str | None:
    """The text of a string literal; {} stands for a value put in at run time."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _text(node.left), _text(node.right)
        if left is not None or right is not None:
            return (left if left is not None else "{}") + (right if right is not None else "{}")
    return None


def reads_raw(sql: str) -> bool:
    """Whether a statement selects the score without both conditions."""
    if not any(COLUMN.search(m["columns"]) for m in READS.finditer(sql)):
        return False
    return not (NOT_WITHHELD.search(sql) and STILL_VALID.search(sql))


def raw_reads(source: str) -> list[tuple[str, int]]:
    """(function, line) of every raw read; <module> outside a function."""
    out: list[tuple[str, int]] = []

    def visit(node, where):
        text = _text(node)
        if text is not None:
            if reads_raw(text):
                out.append((where, node.lineno))
            return
        if isinstance(node, FUNC):
            where = node.name
        body = list(ast.iter_child_nodes(node))
        if isinstance(node, (*FUNC, ast.ClassDef, ast.Module)) and ast.get_docstring(node, clean=False) is not None:
            body.remove(node.body[0])
        for child in body:
            visit(child, where)

    visit(ast.parse(source), "<module>")
    return out


def _is_number(node: ast.AST) -> bool:
    return (isinstance(node, ast.Constant) and isinstance(node.value, (int, float))
            and not isinstance(node.value, bool))


def _gets_score(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
            and bool(node.args) and isinstance(node.args[0], ast.Constant) and node.args[0].value in SCORE_NAMES)


def _names_score(node: ast.AST) -> bool:
    return any(
        _gets_score(n)
        or (isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Constant) and n.slice.value in SCORE_NAMES)
        or (isinstance(n, ast.Name) and n.id in SCORE_NAMES)
        for n in ast.walk(node))


def number_fallbacks(source: str) -> list[tuple[str, int]]:
    """(function, line) of every place that puts a number where a score is missing."""
    out: set[tuple[str, int]] = set()

    def visit(node, where):
        if isinstance(node, FUNC):
            where = node.name
        if (
            (isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or)
             and _is_number(node.values[-1]) and any(map(_names_score, node.values[:-1])))
            or (isinstance(node, ast.IfExp) and _names_score(node.test)
                and (_is_number(node.orelse) or _is_number(node.body)))
            or (_gets_score(node) and len(node.args) > 1 and _is_number(node.args[1]))
        ):
            out.add((where, node.lineno))
        for child in ast.iter_child_nodes(node):
            visit(child, where)

    visit(ast.parse(source), "<module>")
    return sorted(out, key=lambda hit: hit[1])


def check_fallbacks(sources: dict[str, str], allowed=FALLBACKS) -> list[str]:
    problems, used = [], set()
    for path, source in sources.items():
        if path == OWNER:
            continue
        for where, line in number_fallbacks(source):
            if (path, where) in allowed:
                used.add((path, where))
            else:
                problems.append(f"{path}:{line} {where}: puts a number where the score is missing; "
                                "a withheld score is null")
    for path, where in sorted(set(allowed) - used):
        problems.append(f"FALLBACKS: {path} {where} puts no number for a score any more, remove the entry")
    return problems


def check_sources(sources: dict[str, str], exceptions=EXCEPTIONS) -> list[str]:
    problems, used = [], set()
    for path, source in sources.items():
        if path == OWNER:
            continue
        for where, line in raw_reads(source):
            if (path, where) in exceptions:
                used.add((path, where))
            else:
                problems.append(f"{path}:{line} {where}: selects the score from trust_score_cache "
                                "without score >= 0 and cache_valid_until > now; use compute_phase2_score")
    for path, where in sorted(set(exceptions) - used):
        problems.append(f"EXCEPTIONS: {path} {where} reads no raw score any more, remove the entry")
    return problems


def load(root: pathlib.Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
            for top in SOURCES for p in sorted((root / top).rglob("*.py"))}


class Unreadable(Exception):
    pass


def check_live(get) -> list[str]:
    """get(path) -> (status, body). Compares three routes with the score route."""
    problems, withheld = [], 0
    for did in PROBES:
        answers = {}
        for name, path in (("score", f"/skill/trust-score/{did}"),
                           ("attestation", f"/attestations/{did.rsplit(':', 1)[-1]}"),
                           ("payment", f"/x402/verify?did={did}"),
                           ("card", f"/a2a/agent-card/{did}")):
            status, body = get(path)
            if status != 200:
                raise Unreadable(f"{path} answers {status}")
            answers[name] = body
        want, got = answers["score"], answers["attestation"]
        withheld += want["withheld"] is True
        for field, a, b in (("value", want["trust_score"], got["value"]),
                            ("withheld", want["withheld"], got.get("withheld")),
                            ("expires_at", want["cache_valid_until"], got["expires_at"])):
            if a != b:
                problems.append(f"live: /attestations of {did} states {field} {b!r}, the score route {a!r}")
        if want["withheld"] and got["grade"] != "N/A":
            problems.append(f"live: /attestations of {did} prints grade {got['grade']!r} for a withheld score")
        # The card rounds to two places.
        value = want["trust_score"]
        rounded = None if value is None else round(value, 2)
        payment, trust = answers["payment"], answers["card"]["trust"]
        for route, field, a, b in (
                ("/x402/verify", "trust_score", value, payment["trust_score"]),
                ("/x402/verify", "withheld", want["withheld"], payment.get("withheld")),
                ("/a2a/agent-card", "trust.score", rounded, trust["score"]),
                ("/a2a/agent-card", "trust.withheld", want["withheld"], trust.get("withheld"))):
            if a != b:
                problems.append(f"live: {route} of {did} states {field} {b!r}, the score route {a!r}")
    if not withheld:
        raise Unreadable("no DID in PROBES has a withheld score, name one that has")
    return problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--live", metavar="BASE", help="also ask the API at this address")
    a = ap.parse_args(argv)
    try:
        sources = load(ROOT)
        if OWNER not in sources:
            raise Unreadable(f"{OWNER} not found")
        problems = check_sources(sources) + check_fallbacks(sources)
        if a.live:
            import httpx

            def get(path):
                r = httpx.get(a.live.rstrip("/") + path, timeout=20)
                return r.status_code, r.json() if r.status_code == 200 else None
            problems += check_live(get)
    except (Unreadable, OSError, SyntaxError, ValueError, KeyError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    except Exception as exc:
        if type(exc).__module__.split(".")[0] != "httpx":
            raise
        print(f"UNREADABLE: {type(exc).__name__}")
        return 2
    for p in problems:
        print(f"  {p}")
    print(f"{len(sources)} files read")
    print(len(problems) if problems else "NO RAW SCORE")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
