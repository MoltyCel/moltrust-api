"""Offline checks for foreign agent proofs: x401, ACK-ID, AP2, ERC-8004.

`check(fmt, proof, context, now)` returns a dict with the verdict, every check
that ran, the facts read from the proof and the mapping onto AAE fields
(draft-kroehl-agentic-trust-aae-03). See app/foreign_proof/common.py for the
verdict vocabulary.
"""
from __future__ import annotations

from typing import Any, Optional

from app.foreign_proof import ack_id, ap2, erc8004, x401
from app.foreign_proof.common import INVALID, ProofError, Report, now_utc, printable

FORMATS = {
    "x401": x401,
    "ack-id": ack_id,
    "ap2": ap2,
    "erc-8004": erc8004,
}


def check(fmt: str, proof: Any, context: dict, now: Optional[float] = None) -> dict:
    module = FORMATS[fmt]
    report = Report(fmt)
    at = now_utc(now)
    try:
        module.verify(proof, context if isinstance(context, dict) else {}, at, report)
    except ProofError as e:
        report.fail("structure", str(e))
    verdict = report.verdict()
    report.facts = {k: printable(v) for k, v in report.facts.items()}
    for c in report.checks:
        c["check"], c["reason"] = printable(c["check"]), printable(c["reason"])
    return {
        "format": fmt,
        "spec": module.SPEC,
        "verdict": verdict,
        "valid": verdict == "VALID",
        "checks": report.checks,
        "facts": report.facts,
        "aae_mapping": module.aae_mapping(report.facts),
        "limits": module.LIMITS,
    }


__all__ = ["FORMATS", "INVALID", "check"]
