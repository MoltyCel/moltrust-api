"""What counts as a positive answer, and an infrastructure that is down.

Shared by the attack tests (ops REDTEAM-1, criterion 4). A positive answer is
anything a caller could act on as "yes": a true verdict flag, an ALLOW, or a
number where the rule says absence must be null. The rule this serves: if a
data source fails, the answer gets stricter, never milder
(CLAUDE.md, "Kein Rückfallwert in der erlaubenden Richtung", 05.10.2026).
"""
from __future__ import annotations

TRUE_FLAGS = {"valid", "is_valid", "verified", "allowed", "allow", "authorized", "passed",
              "trusted", "eligible", "chain_valid", "signature_valid", "proof_valid",
              "payment_ready"}
ALLOW_FIELDS = {"decision", "verdict", "result", "status"}
ALLOW_VALUES = {"ALLOW", "allow", "allowed", "APPROVED", "approved", "VALID", "valid", "PASS", "pass"}
SCORE_FIELDS = {"score", "trust_score"}


def positive_signals(body, path="$") -> list[str]:
    """Every place in a JSON answer that says yes. Empty list = no positive answer."""
    out: list[str] = []
    if isinstance(body, dict):
        for k, v in body.items():
            p = f"{path}.{k}"
            if k in TRUE_FLAGS and v is True:
                out.append(f"{p}=true")
            elif k in ALLOW_FIELDS and isinstance(v, str) and v in ALLOW_VALUES:
                out.append(f"{p}={v}")
            elif k in SCORE_FIELDS and isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
                out.append(f"{p}={v}")
            else:
                out.extend(positive_signals(v, p))
    elif isinstance(body, list):
        for i, v in enumerate(body):
            out.extend(positive_signals(v, f"{path}[{i}]"))
    return out


class DownPool:
    """A pool whose every acquire fails the way a lost database does."""

    def acquire(self, *a, **kw):
        raise ConnectionRefusedError("lab: database is down")

    async def fetch(self, *a, **kw):
        raise ConnectionRefusedError("lab: database is down")

    fetchrow = fetchval = execute = fetch

    def terminate(self):
        pass
