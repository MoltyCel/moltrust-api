#!/usr/bin/env python3
"""POST /vc/aae/evaluate signs an ALLOW only for what the mandate allows its subject.

draft-kroehl-agentic-trust-aae-03 §2.2.1 and §5 steps 4 and 6. Until ops
FIX-EVALUATE-MANDAT-1230 the evaluation read only the delegation part of the mandate.
Two halves, neither needs a database or the network, and nothing is written:

- Behaviour: evaluate_envelope, the function behind the endpoint, over a stored row that
  this script makes up, with the connection and the signing key replaced. Another action,
  a mandate with grants, one with neither actions nor grants, another agent than the
  subject and a request without an action must DENY, each with its code; the subject
  asking for a listed action must get ALLOW.
- Wiring, read from the source (AST): aae_evaluate refuses a request without an action
  before it asks the database, and evaluate_envelope is what it answers with.

Prints one line per finding and the count last, which is what scripts/selftest.py
reads. Exit 0 with none, 1 with some, 2 when a source cannot be read.
"""
from __future__ import annotations

import ast
import asyncio
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

AGENT, OTHER = "did:moltrust:0000000000000001", "did:moltrust:0000000000000002"
REF = "sha256:" + "0" * 64
GRANTS = [{"type": "tool", "server": "https://mcp.example", "tools": ["read"]}]
READ = {"actions": ["read"]}

# (case, mandate, credentialSubject.id, requested action, expected (verdict, [codes of the denials]))
CASES = (
    ("action outside the mandate", READ, AGENT, "book", ("DENY", ["action_not_in_mandate"])),
    ("no action in the request", READ, AGENT, None, ("DENY", ["action_missing"])),
    ("grants only", {"grants": GRANTS}, AGENT, "read", ("DENY", ["mandate_grants_not_evaluated"])),
    ("actions and grants", {**READ, "grants": GRANTS}, AGENT, "read",
     ("DENY", ["mandate_grants_not_evaluated"])),
    ("neither actions nor grants", {}, AGENT, "read", ("DENY", ["mandate_without_actions"])),
    ("actions is a string", {"actions": "read"}, AGENT, "read",
     ("DENY", ["mandate_actions_malformed"])),
    ("another agent than the subject", READ, OTHER, "read", ("DENY", ["agent_not_subject"])),
    ("envelope without a subject", READ, None, "read", ("DENY", ["subject_unreadable"])),
    ("listed action of the subject", READ, AGENT, "read", ("ALLOW", [])),
)


class _Conn:
    """Stands in for the connection: one row of aae_envelopes, and writes that go nowhere."""

    def __init__(self, mandate, subject):
        self.row = {
            "aae_ref": REF, "aae_id": "urn:uuid:00000000-0000-4000-8000-000000000001",
            "mandate_scope": json.dumps(mandate), "constraints": "[]",
            "validity": json.dumps({"not_before": "2026-01-01T00:00:00Z",
                                    "not_after": "9999-12-31T23:59:59Z"}),
            "raw_canonical": json.dumps({"credentialSubject": {"id": subject}}).encode()}

    @asynccontextmanager
    async def transaction(self):
        yield

    async def execute(self, *_args):
        return None

    async def fetchrow(self, *_args):
        return self.row


def behaviour() -> list[str]:
    from app.enforcement import evaluator

    out, real = [], evaluator.sign_verdict
    evaluator.sign_verdict = lambda _record: ("sig", "kid")
    try:
        for name, mandate, subject, action, expected in CASES:
            ctx = {"agent_did": AGENT, "nonce": "n"}
            if action is not None:
                ctx["action"] = action
            res = asyncio.run(evaluator.evaluate_envelope(REF, ctx, _Conn(mandate, subject)))
            got = (res["verdict"], [e["code"] for e in res["evaluations"] if e["verdict"] == "DENY"])
            if got != expected:
                out.append(f"{name}: {got}, expected {expected}")
    finally:
        evaluator.sign_verdict = real
    return out


def _function(source: str, name: str) -> ast.AST | None:
    return next((n for n in ast.parse(source).body
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name),
                None)


def _reads_action(node: ast.AST) -> bool:
    return any(isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr == "get"
               and isinstance(c.func.value, ast.Name) and c.func.value.id == "action_context"
               and c.args and isinstance(c.args[0], ast.Constant) and c.args[0].value == "action"
               for c in ast.walk(node))


def wiring(main_source: str) -> list[str]:
    handler = _function(main_source, "aae_evaluate")
    if handler is None:
        return ["aae_evaluate: handler not found"]
    out, refused = [], False
    for first, second in zip(handler.body, handler.body[1:]):
        if isinstance(first, ast.AsyncWith):
            break  # from here on the database is asked
        if (isinstance(first, ast.Assign) and _reads_action(first.value)
                and isinstance(second, ast.If)
                and any(isinstance(n, ast.Name) and n.id == getattr(first.targets[0], "id", None)
                        for n in ast.walk(second.test))
                and isinstance(second.body[-1], ast.Raise)):
            refused = True
    if not refused:
        out.append("aae_evaluate: a request without an action is not refused at the boundary")
    if not any(isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
               and c.func.id == "evaluate_envelope" for c in ast.walk(handler)):
        out.append("aae_evaluate: evaluate_envelope is not called")
    return out


def main() -> int:
    try:
        problems = wiring((ROOT / "app" / "main.py").read_text(encoding="utf-8"))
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
