#!/usr/bin/env python3
"""A delegated AAE with a revoked or unreadable ancestor is refused at submit and evaluate.

draft-kroehl-agentic-trust-aae-03 §2.4 and §5 step 9. Until ops
FIX-AAE-ELTERNWIDERRUF-1224 both endpoints passed over the revocation_check of an
ancestor. Two halves, neither needs a database or the network:

- Behaviour: the function POST /vc/aae/evaluate runs over a stored chain, with the
  status endpoint and the database row replaced. Revoked, HTTP 503, an answer about
  another AAE, a parent whose issuer is revoked in the registry (ops DEFEKT-API-1224)
  and a chain without recorded ancestors must DENY, each with its code; a live parent
  must ALLOW, and an envelope without delegation must get no verdict.
- Wiring, read from the source (AST): POST /vc/aae/submit asks for the ancestors and
  acts on the denial before persist_envelope, and hands the ancestors to it;
  evaluate_envelope runs the function above.

Prints one line per finding and the count last, which is what scripts/selftest.py
reads. Exit 0 with none, 1 with some, 2 when a source cannot be read.
"""
from __future__ import annotations

import ast
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PARENT = "urn:uuid:00000000-0000-4000-8000-000000000001"
RECORD = [{"aae_id": PARENT, "issuer_did": "did:moltrust:0000000000000001",
           "subject_did": "did:moltrust:0000000000000002",
           "revocation_check": "https://status.example/{id}", "valid_from": None}]
DELEGATED = {"actions": ["read"], "delegation": {"delegator_aae_id": PARENT}}


def _answer(aae_id: str, revoked: bool) -> bytes:
    return json.dumps({"id": aae_id, "revoked": revoked}).encode()


ISSUER_REVOKED = "issuer of the parent revoked"
# (case, mandate, recorded ancestors, HTTP answer, expected [(verdict, code)])
CASES = (
    (ISSUER_REVOKED, DELEGATED, RECORD, (200, _answer(PARENT, False)),
     [("DENY", "ancestor_issuer_revoked")]),
    ("parent revoked", DELEGATED, RECORD, (200, _answer(PARENT, True)),
     [("DENY", "ancestor_revoked")]),
    ("status endpoint answers 503", DELEGATED, RECORD, (503, b""),
     [("DENY", "ancestor_revocation_unknown")]),
    ("answer about another AAE", DELEGATED, RECORD, (200, _answer("urn:uuid:other", False)),
     [("DENY", "ancestor_revocation_unknown")]),
    ("no ancestors on record", DELEGATED, None, None, [("DENY", "ancestors_not_recorded")]),
    ("parent not revoked", DELEGATED, RECORD, (200, _answer(PARENT, False)),
     [("ALLOW", None)]),
    ("no delegation", {"actions": ["read"]}, None, None, []),
)


class _Row:
    """Stands in for the connection: one row of aae_envelope_ancestors, or none, and
    the agents rows of the DIDs in `revoked`."""

    def __init__(self, ancestors, revoked=()):
        self.ancestors, self.revoked = ancestors, revoked

    async def fetchval(self, _sql, _aae_ref):
        return None if self.ancestors is None else json.dumps(self.ancestors)

    async def fetch(self, _sql, dids):
        return [{"did": d, "revoked_at": "2026-12-24T00:00:00+00:00", "revocation_reason": None}
                for d in dids if d in self.revoked]


def behaviour() -> list[str]:
    from app import egress
    from app.enforcement import evaluator

    out, real = [], egress.afetch
    try:
        for name, mandate, ancestors, answer, expected in CASES:
            async def afetch(url, _answer=answer, **_kw):
                if _answer is None:
                    raise egress.EgressRefused("no lookup expected")
                return egress.Response(status=_answer[0], body=_answer[1], url=url)
            egress.afetch = afetch
            revoked = [a["issuer_did"] for a in RECORD] if name == ISSUER_REVOKED else []
            verdicts = asyncio.run(evaluator._eval_stored_ancestors(
                mandate, "sha256:" + "0" * 64, _Row(ancestors, revoked),
                datetime.now(timezone.utc)))
            got = [(v["verdict"], v["code"]) for v in verdicts]
            if got != expected:
                out.append(f"{name}: {got}, expected {expected}")
    finally:
        egress.afetch = real
    return out


def _function(source: str, name: str) -> ast.AST | None:
    return next((n for n in ast.parse(source).body
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name),
                None)


def _calls(node: ast.AST, name: str) -> list[ast.Call]:
    return sorted((c for c in ast.walk(node) if isinstance(c, ast.Call)
                   and isinstance(c.func, ast.Name) and c.func.id == name),
                  key=lambda c: c.lineno)


def _refuses_before(fn: ast.AST, line: int, names: tuple[str, ...] = (
        "ancestor_denial", "eval_ancestor_revocation")) -> bool:
    """`x = <a call to each of names>`, `if x: return ...`, both above `line`."""
    for block in ast.walk(fn):
        body = getattr(block, "body", None)
        if not isinstance(body, list):
            continue
        for first, second in zip(body, body[1:]):
            if (isinstance(first, ast.Assign) and all(_calls(first, n) for n in names)
                    and isinstance(second, ast.If) and isinstance(second.test, ast.Name)
                    and second.test.id == getattr(first.targets[0], "id", None)
                    and isinstance(second.body[-1], (ast.Return, ast.Raise))
                    and second.lineno < line):
                return True
    return False


def wiring(main_source: str, evaluator_source: str) -> list[str]:
    out = []
    submit = _function(main_source, "aae_submit")
    if submit is None:
        out.append("aae_submit: handler not found")
    else:
        stores = _calls(submit, "persist_envelope")
        if not stores:
            out.append("aae_submit: persist_envelope is not called")
        else:
            if not _refuses_before(submit, stores[0].lineno):
                out.append("aae_submit: no refusal over the ancestors before persist_envelope")
            if not all(any(k.arg == "ancestors" for k in c.keywords) for c in stores):
                out.append("aae_submit: persist_envelope is not given the ancestors")
    evaluate = _function(evaluator_source, "evaluate_envelope")
    if evaluate is None or not _calls(evaluate, "_eval_stored_ancestors"):
        out.append("evaluate_envelope: the stored ancestors are not evaluated")
    return out


def main() -> int:
    try:
        problems = wiring(
            (ROOT / "app" / "main.py").read_text(encoding="utf-8"),
            (ROOT / "app" / "enforcement" / "evaluator.py").read_text(encoding="utf-8"))
    except (OSError, SyntaxError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    problems += behaviour()
    for p in problems:
        print(f"  {p}")
    print(len(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
