#!/usr/bin/env python3
"""An AAE is refused before its validFrom, without both bounds of its validity window and
with a member of the wrong JSON type.

draft-kroehl-agentic-trust-aae-03 §2.4, §5 steps 2 and 9. Until ops
FIX-AAE-VALIDFROM-1225 POST /vc/aae/submit and POST /vc/aae/evaluate read only
validity.not_before, and submit did not look at the type of mandate, validity and
delegation. Until ops FIX-AAE-VALIDITY-END-1227 an AAE that is not delegated was stored
without validity.not_before or validity.not_after and allowed, without not_after for
ever. Two halves, neither needs a database or the network:

- Behaviour: a chain of two envelopes, signed with a key made here, goes through the
  acceptance gate and the comparison submit answers with; only the registry lookup and
  the holder's challenge are replaced. The functions evaluate runs get a stored envelope
  and the recorded ancestors. Each case has its expected answer, the last ones are silent.
- Wiring, read from the source (AST): POST /vc/aae/submit acts on the denial before
  persist_envelope; evaluate_envelope reads the window and the validFrom of the stored
  envelope and the validFrom of its ancestors.

Prints one line per finding and the count last, which is what scripts/selftest.py
reads. Exit 0 with none, 1 with some, 2 when a source cannot be read.
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

A, B = "did:moltrust:0000000000000001", "did:moltrust:0000000000000002"
PARENT = "urn:uuid:00000000-0000-4000-8000-000000000001"
CHILD = "urn:uuid:00000000-0000-4000-8000-000000000002"
PAST, FUTURE = "2026-01-01T00:00:00Z", "2998-01-01T00:00:00Z"
REJECTED = "rejected"


def _aae(vc: dict) -> dict:
    return vc["credentialSubject"]["aae"]


def _set(member: str, value):
    return lambda vc: _aae(vc).__setitem__(member, value)


def _delegation(value):
    return lambda vc: _aae(vc)["mandate"].__setitem__("delegation", value)


def _valid_from(value):
    return lambda vc: vc.__setitem__("validFrom", value)


def _root(**validity):
    """Not delegated, with this window: in a chain the walk asks for the bounds as well."""
    def change(vc):
        del _aae(vc)["mandate"]["delegation"]
        _aae(vc)["validity"] = validity
    return change


# (case, change to the parent, change to the presented AAE, expected code or REJECTED)
SUBMIT = (
    ("presented AAE before its validFrom", None, _valid_from(FUTURE), "valid_from_in_future"),
    ("parent before its validFrom", _valid_from(FUTURE), None, "ancestor_valid_from_in_future"),
    ("validFrom is no timestamp", None, _valid_from("soon"), REJECTED),
    ("validFrom of the parent is no timestamp", _valid_from(5), None, REJECTED),
    ("mandate is a string", None, _set("mandate", "read"), REJECTED),
    ("validity is a string", None, _set("validity", "always"), REJECTED),
    ("delegation is a string", None, _delegation(A), REJECTED),
    ("mandate of the parent is a string", _set("mandate", "read"), None, REJECTED),
    ("delegation of the parent has no depth", _delegation({"delegator_did": A}), None, REJECTED),
    ("no not_after", None, _root(not_before=PAST), REJECTED),
    ("no not_before", None, _root(not_after=FUTURE), REJECTED),
    ("not_after is null", None, _root(not_before=PAST, not_after=None), REJECTED),
    ("not_after is no timestamp", None, _root(not_before=PAST, not_after="never"), REJECTED),
    ("both bounds", None, _root(not_before=PAST, not_after=FUTURE), None),
    ("validFrom has passed", _valid_from(PAST), _valid_from(PAST), None),
    ("no validFrom", None, None, None),
)

RECORD = {"aae_id": PARENT, "issuer_did": A, "subject_did": A, "revocation_check": None}
# (case, signed bytes, recorded ancestors, expected codes)
EVALUATE = (
    ("stored AAE before its validFrom", json.dumps({"validFrom": FUTURE}).encode(), [],
     ["valid_from_in_future"]),
    ("stored AAE that cannot be read", b"not json", [], ["valid_from_unreadable"]),
    ("recorded parent before its validFrom", b"{}", [{**RECORD, "valid_from": FUTURE}],
     ["ancestor_valid_from_in_future"]),
    ("parent recorded without validFrom", b"{}", [RECORD],
     ["ancestor_valid_from_not_recorded"]),
    ("stored chain whose validFrom has passed", json.dumps({"validFrom": PAST}).encode(),
     [{**RECORD, "valid_from": PAST}], []),
    ("stored chain without validFrom", b"{}", [{**RECORD, "valid_from": None}], []),
)

# (case, stored validity, expected code of the denial, None for an allowed one)
WINDOWS = (
    ("stored AAE without not_after", {"not_before": PAST}, "validity_bound_missing"),
    ("stored AAE without not_before", {"not_after": FUTURE}, "validity_bound_missing"),
    ("stored AAE without a window", {}, "validity_bound_missing"),
    ("stored AAE with both bounds", {"not_before": PAST, "not_after": FUTURE}, None),
)


def _envelope(aae_id: str, subject: str, mandate: dict) -> dict:
    return {"id": aae_id, "issuer": A, "credentialSubject": {"id": subject, "aae": {
        "mandate": {"actions": ["read"], **mandate}, "constraints": [],
        "validity": {"not_before": PAST, "not_after": FUTURE}}}}


async def _submit(change_parent, change_child, sign) -> str | None:
    """The code submit answers with, REJECTED for a form error, None for an accepted AAE."""
    from app.enforcement.acceptance_gate import AcceptanceError, verify_aae_jws
    from app.enforcement.evaluator import valid_from_denial

    parent = _envelope(PARENT, A, {"delegation_policy": {"max_depth": 1}})
    child = _envelope(CHILD, B, {"delegation": {
        "delegator_did": A, "delegator_aae_id": PARENT, "depth": 1, "max_depth": 1}})
    for change, vc in ((change_parent, parent), (change_child, child)):
        if change:
            change(vc)
    try:
        v = await verify_aae_jws(sign(child), None, subject_challenge_jws="replaced",
                                 ancestor_jws=[sign(parent)])
    except AcceptanceError:
        return REJECTED
    denial = valid_from_denial(v["valid_from"], v["ancestors"])
    return denial["code"] if denial else None


def behaviour() -> list[str]:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from jwt.api_jws import PyJWS

    from app.enforcement import acceptance_gate, evaluator

    key = Ed25519PrivateKey.generate()

    def sign(vc):
        return PyJWS().encode(json.dumps(vc).encode(), key=key, algorithm="EdDSA",
                              headers={"cty": "aae+json", "kid": f"{A}#key-1"})

    async def registry(_conn, _did, _kid):
        return key.public_key().public_bytes_raw()

    async def holder(*_args, **_kw):
        return {}

    out = []
    real = acceptance_gate.require_current_key, acceptance_gate.verify_subject_binding
    acceptance_gate.require_current_key, acceptance_gate.verify_subject_binding = registry, holder
    try:
        for name, parent, child, expected in SUBMIT:
            try:
                got = asyncio.run(_submit(parent, child, sign))
            except Exception as exc:  # noqa: BLE001 - what submit would answer with a 500
                got = f"unhandled {type(exc).__name__}"
            if got != expected:
                out.append(f"submit, {name}: {got}, expected {expected}")
    finally:
        acceptance_gate.require_current_key, acceptance_gate.verify_subject_binding = real

    now = datetime.now(timezone.utc)
    for name, raw, ancestors, expected in EVALUATE:
        verdicts = [evaluator._eval_stored_valid_from(raw, now),
                    *evaluator._eval_ancestor_valid_from(ancestors, now)]
        got = [v["code"] for v in verdicts if v and v["verdict"] == "DENY"]
        if got != expected:
            out.append(f"evaluate, {name}: {got}, expected {expected}")
    for name, validity, expected in WINDOWS:
        v = evaluator._eval_validity_window(validity, now)
        got = (v["code"] or v["reason"]) if v and v["verdict"] == "DENY" else None
        if got != expected:
            out.append(f"evaluate, {name}: {got}, expected {expected}")
    return out


def wiring(main_source: str, evaluator_source: str) -> list[str]:
    from scripts.check_ancestor_revocation import _calls, _function, _refuses_before

    out = []
    submit = _function(main_source, "aae_submit")
    stores = _calls(submit, "persist_envelope") if submit else []
    if not stores:
        out.append("aae_submit: handler or its persist_envelope not found")
    elif not _refuses_before(submit, stores[0].lineno, ("valid_from_denial",)):
        out.append("aae_submit: no refusal over validFrom before persist_envelope")
    for caller, callee in (("evaluate_envelope", "_eval_validity_window"),
                           ("evaluate_envelope", "_eval_stored_valid_from"),
                           ("evaluate_envelope", "_eval_stored_ancestors"),
                           ("_eval_stored_ancestors", "_eval_ancestor_valid_from")):
        fn = _function(evaluator_source, caller)
        if fn is None or not _calls(fn, callee):
            out.append(f"{caller}: {callee} is not called")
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
