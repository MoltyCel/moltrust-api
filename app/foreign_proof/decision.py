"""From a checked foreign proof to allow, deny or step_up, with a MolCheck record.

The checks of a format (app/foreign_proof/<format>.py) are grouped into seven
findings. A finding is `pass` only when at least one check for it ran and all of
them held; a finding nothing reported on is `unverified`. The findings go into a
transaction, and the kernel of POST /enforce/check decides over it with the
fixed policy below. So the answer carries the record MolCheck answers with
(`core`, `core_digest`), and anyone recomputes it from `mandate` and
`transaction` with the same tools, without this server.

deny is the default: the policy has a grant per supported format and nothing
else. An unknown format binds no grant, a finding that is not `pass` meets no
constraint. step_up comes from one place, the `hold` grant for AP2: everything
about signature, issuer, validity and binding holds, and what is open is a limit
only the verifier can evaluate (budget, recurrence, the checkout reference).

Supported in this stage: AP2 payment mandates (`mandate_chain`) and ACK-ID
credentials. Both prove a key of the agent itself against the verifier's own
nonce. x401 proves a person, ERC-8004 needs chain state; neither binds the
requesting agent offline, so both are denied here and stay available as a check
without a decision on POST /molcheck/foreign/verify.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from app.enforcement.enforce_check import DENY, PENDING, PERMIT, action_digest, enforce_check
from app.foreign_proof import FORMATS, check
from app.foreign_proof.common import FAIL, PASS, SKIP, sha256_hex
from app.signature import canonicalize

POLICY = "moltrust-foreign-proof/v1"
OUTCOME = {PERMIT: "allow", DENY: "deny", PENDING: "step_up"}  # as in docs/x402-binding.md

FINDINGS = ("structure", "signature", "issuer", "validity", "revocation", "binding", "limits")
NEEDS_STATE = "needs_state"
NOT_DEFINED = "not_defined"

# What an allow says about the agent, per format.
SHOWS = {
    "ap2": "the agent holds a user's payment mandate, and this payment is inside its limits",
    "ack-id": "the named controller owns the agent; ACK-ID states no scope and no limit",
}
# A finding the format has no concept of. Stated in the transaction, not constrained.
_NOT_IN_FORMAT = {"ap2": ("revocation",), "ack-id": ("limits",)}

# check name -> finding. A name that is missing here counts as `structure`, which
# has to pass, so a check added to a format can only make the decision stricter.
_FINDING = {
    "ap2": {
        "issuer_signature": "signature", "agent_signature": "signature", "signature": "signature",
        "issuer_trust": "issuer", "open_mandate_issuer": "signature",
        "open_lifetime": "validity", "open_envelope_lifetime": "validity",
        "closed_lifetime": "validity", "closed_envelope_lifetime": "validity",
        "lifetime": "validity", "presentation_freshness": "validity",
        "agent_key": "binding", "agent": "binding", "mandate_hash": "binding",
        "presentation_audience": "binding", "presentation_nonce": "binding",
        "transaction": "binding", "constraints": "limits", "fixed_members": "limits",
        "disclosures": "limits",
    },
    "ack-id": {
        "issuer_signature": "signature", "issuer_trust": "issuer", "lifetime": "validity",
        "handshake_lifetime": "validity", "handshake_freshness": "validity",
        "vc_lifetime": "validity", "revocation": "revocation",
        "controller_binding": "binding", "presenter_binding": "binding", "agent": "binding",
        "handshake_audience": "binding", "handshake_nonce": "binding",
    },
}
# Without each of these checks having passed there is no binding to the agent
# that made the request, whatever else reported on `binding`.
_REQUIRED_CHECKS = {
    "ap2": ("agent", "issuer_signature", "agent_signature", "mandate_hash",
            "presentation_audience", "presentation_nonce", "presentation_freshness"),
    "ack-id": ("agent", "issuer_signature", "controller_binding", "presenter_binding",
               "handshake_audience", "handshake_nonce", "handshake_freshness"),
}
# Limits only the verifier can evaluate: unverified there is step_up, not deny.
_STATEFUL = frozenset({"constraint:payment.budget", "constraint:payment.agent_recurrence",
                       "constraint:payment.reference"})

CODE = {
    "structure": "proof_malformed", "signature": "signature_not_verified",
    "issuer": "issuer_not_trusted", "validity": "validity_not_shown",
    "revocation": "revocation_not_checked", "binding": "agent_binding_not_shown",
    "limits": "limits_not_met",
}
# Echoed into the record, so it must pass the response filter of app/main.py unchanged:
# short and lower case, which none of its patterns for secrets matches.
_FORMAT_LABEL = re.compile(r"[a-z0-9.-]{1,16}")
_DID = re.compile(r"did:[a-z0-9]{1,32}:[A-Za-z0-9._:%#-]{1,400}")
_KEY_HEX = re.compile(r"[0-9a-f]{64}")


class RequestError(ValueError):
    """The request itself cannot be read; no decision is made and none is counted."""


def digest(value: Any) -> str:
    """`sha256:<hex>` over the RFC 8785 (JCS) form. RequestError if there is none."""
    try:
        return "sha256:" + sha256_hex(canonicalize(value))
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise RequestError("the request contains a value RFC 8785 cannot canonicalize (NaN, an "
                           "infinity, an integer outside +-(2^53-1) or a lone surrogate)")


# ── policy ───────────────────────────────────────────────────────────────────

def _action(fmt: str) -> dict:
    return {"verb": "accept_foreign_proof", "format": fmt}


def _grant(fmt: str, disposition: str, limits: Optional[str]) -> dict:
    wanted = {f: PASS for f in FINDINGS if f not in _NOT_IN_FORMAT[fmt] and f != "limits"}
    if limits is not None:
        wanted["limits"] = limits
    return {"action_binding": action_digest(_action(fmt)), "disposition": disposition,
            "type_fields": ["verb", "format"],
            "constraints": [{"type": "exact", "field": f"findings.{f}", "value": v}
                            for f, v in wanted.items()]}


def policy(authority: Optional[dict] = None) -> dict:
    """The mandate every foreign proof is decided against. Constant, except that
    the verifier may name who can ratify a step_up at POST /enforce/ratify."""
    out = {"profile": POLICY, "grants": [
        _grant("ap2", "allow", PASS),
        _grant("ap2", "hold", NEEDS_STATE),
        _grant("ack-id", "allow", None),
    ]}
    if authority is not None:
        out["ratification_authorities"] = [
            {"did": authority["did"], "public_key": authority["public_key"], "role": "verifier"}]
    return out


def parse_authority(value: Any) -> Optional[dict]:
    if value is None:
        return None
    if not (isinstance(value, dict) and set(value) == {"did", "public_key"}
            and isinstance(value["did"], str) and _DID.fullmatch(value["did"])
            and isinstance(value["public_key"], str) and _KEY_HEX.fullmatch(value["public_key"])):
        raise RequestError("step_up_authority must be {did, public_key}, the key as 64 lowercase "
                           "hex characters (Ed25519)")
    return value


# ── findings ─────────────────────────────────────────────────────────────────

def _finding_of(fmt: str, name: str) -> str:
    if name.startswith("constraint:"):
        return "limits"
    return _FINDING[fmt].get(name, "structure")


def findings(fmt: str, checks: list) -> dict:
    """{finding: pass | fail | unverified | needs_state | not_defined}."""
    grouped: dict = {f: [] for f in FINDINGS}
    for c in checks:
        state = c["result"]
        if state not in (PASS, FAIL):
            state = NEEDS_STATE if c["check"] in _STATEFUL else SKIP
        grouped[_finding_of(fmt, c["check"])].append(state)
    passed = {c["check"] for c in checks if c["result"] == PASS}
    for name in _REQUIRED_CHECKS[fmt]:
        if name not in passed:
            grouped[_finding_of(fmt, name)].append(SKIP)
    out = {}
    for f, states in grouped.items():
        if not states:
            out[f] = NOT_DEFINED if f in _NOT_IN_FORMAT[fmt] else SKIP
        else:
            out[f] = next((s for s in (FAIL, SKIP, NEEDS_STATE) if s in states), PASS)
    return out


def _reasons(fmt: str, checks: list, found: dict, verdict: str) -> list:
    """Why not allow, one entry per open or failed check, failures first."""
    wanted = {DENY: (FAIL, SKIP), PENDING: (NEEDS_STATE,)}.get(verdict, ())
    out = []
    for state in wanted:
        for c in checks:
            f = _finding_of(fmt, c["check"])
            is_state = (NEEDS_STATE if c["result"] == SKIP and c["check"] in _STATEFUL
                        else c["result"])
            if is_state == state:
                out.append({"code": "step_up_required" if verdict == PENDING else CODE[f],
                            "check": c["check"], "result": c["result"], "detail": c["reason"]})
    named = {_finding_of(fmt, r["check"]) for r in out}
    if verdict == DENY:
        for f, state in found.items():
            if state in (FAIL, SKIP) and f not in named:
                out.append({"code": CODE[f], "check": f, "result": state,
                            "detail": "not reached; an earlier check already stopped the proof"})
    return out


# ── decision ─────────────────────────────────────────────────────────────────

def decide(*, fmt: Any, agent: Any, proof: Any, context: Any, authority: Optional[dict],
           at: int) -> dict:
    """The decision body. Pure: same arguments, same `core_digest`. Raises
    RequestError only when the request has no canonical form."""
    context = {} if context is None else context
    label = fmt if isinstance(fmt, str) and _FORMAT_LABEL.fullmatch(fmt) else None
    transaction = {
        "action": _action(fmt if label in SHOWS else "unsupported"),
        "requested_format": label,
        "agent_digest": digest({"agent": agent}),
        "proof_digest": digest({"proof": proof}),
        "context_digest": digest({"context": context}),
        "decided_at": at,
    }
    checks, facts, found, limits, spec = [], {}, None, [], None
    if label in SHOWS:
        spec, limits = FORMATS[label].SPEC, FORMATS[label].LIMITS
        if not isinstance(context, dict):
            checks = [{"check": "context", "result": FAIL, "reason": "context must be an object"}]
        else:
            try:
                result = check(label, proof, {**context, "agent": agent}, now=at)
                checks, facts = result["checks"], result["facts"]
            except (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError,
                    RecursionError) as e:
                # A proof that breaks the checker is not a proof. What had passed
                # before that point is not reported.
                checks = [{"check": "structure", "result": FAIL,
                           "reason": f"the proof cannot be read ({type(e).__name__})"}]
        found = findings(label, checks)
        transaction["findings"] = found

    mandate = policy(authority)
    record = enforce_check(mandate, transaction)
    verdict = record["verdict"]
    if found is not None:
        reasons = _reasons(label, checks, found, verdict)
    elif label in FORMATS:
        reasons = [{"code": "format_not_supported", "check": "format", "result": FAIL,
                    "detail": f"{label} does not bind the requesting agent offline; check it "
                              f"without a decision at POST /molcheck/foreign/verify"}]
    else:
        reasons = [{"code": "unknown_format", "check": "format", "result": FAIL,
                    "detail": "supported: " + ", ".join(sorted(SHOWS))}]
    reason = (f"{reasons[0]['code']}: {reasons[0]['check']}: {reasons[0]['detail']}"
              if reasons else record["reason"])
    return {
        "outcome": OUTCOME[verdict],
        "verdict": verdict,
        "reason": reason,
        "reasons": reasons,
        "grant_index": record["grant_index"],
        "trace": record["trace"],
        "record": {"core": record["core"], "core_digest": record["core_digest"]},
        "mandate": mandate,
        "transaction": transaction,
        "format": label,
        "spec": spec,
        "shows": SHOWS.get(label) if verdict == PERMIT else None,
        "checks": checks,
        "facts": facts,
        "limits": limits,
    }
