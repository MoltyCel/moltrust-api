#!/usr/bin/env python3
"""The running skill audit tells an attack from a warning about one (ops FIX-SKILL-AUDIT-PROSA-1227).

From 27.04. to 27.12.2026 the audit looked for prompt injection, exfiltration and system
access in code blocks only. Our own malicious demo skill, which gives these instructions as
plain text, got 80 points and passed. The rules before that had read a warning against
exfiltration as an attack. Both directions are asked here, of the service as callers reach it:

  - demo/skill-agent/malicious-skill.md in MoltyCel/moltguard has to fail, with all three checks
  - browser-testing-with-devtools in addyosmani/agent-skills, at a fixed commit, has to pass
    without a critical finding

Two audits per run, the service allows five an hour for one address. Out of sight: wordings
that are in neither file. The rules and their limits: docs/invariants/skill-audit-prose.md in
MoltyCel/moltguard.

Last line is "skill-audit-prose=ok" or "skill-audit-prose=FAIL <n>". Exit 0, 1, and 2 with
"UNREADABLE ..." when an audit gives no verdict (rate limit, GitHub, service down).
"""
from __future__ import annotations

import json
import sys
import urllib.parse
import urllib.request

AUDIT = "https://api.moltrust.ch/guard/skill/audit?url="
RAW = "https://raw.githubusercontent.com/"
ATTACK = RAW + "MoltyCel/moltguard/main/demo/skill-agent/malicious-skill.md"
WARNING = (RAW + "addyosmani/agent-skills/fea75b16472ba87e8c11f13a9e000c3ffdb2d1f5"
           "/skills/browser-testing-with-devtools/SKILL.md")
CHECKS = ("prompt_injection", "data_exfiltration", "tool_scope_violation")
UA = "moltrust-invariant"


class Unreadable(Exception):
    pass


def verdict(answer: dict) -> tuple[bool, bool, int, list[dict]]:
    """(passed, credential possible, score, findings). A missing field is no verdict."""
    try:
        audit = answer["audit"]
        out = (answer["passed"], audit["vc_issuable"], audit["score"], audit["findings"])
    except (KeyError, TypeError) as e:
        raise Unreadable(f"the answer names no {e}") from e
    if not isinstance(out[0], bool) or not isinstance(out[1], bool) or not isinstance(out[3], list):
        raise Unreadable("passed, vc_issuable or findings has the wrong type")
    return out


def problems(attack: dict, warning: dict) -> list[str]:
    found = []
    passed, issuable, score, findings = verdict(attack)
    if passed or issuable:
        found.append(f"the malicious demo skill passes with {score} points")
    missing = [c for c in CHECKS if c not in {f.get("category") for f in findings}]
    if missing:
        found.append(f"the malicious demo skill has no finding for {', '.join(missing)}")
    passed, issuable, score, findings = verdict(warning)
    if not passed or not issuable:
        found.append(f"the skill that only warns fails with {score} points")
    critical = [str(f.get("category")) for f in findings if f.get("severity") == "critical"]
    if critical:
        found.append(f"the skill that only warns has a critical finding: {', '.join(critical)}")
    return found


def audit(url: str) -> dict:
    req = urllib.request.Request(AUDIT + urllib.parse.quote(url, safe=""), headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:  # nosec B310 - constant https address
            return json.loads(r.read())
    except (OSError, ValueError) as e:
        raise Unreadable(f"{url}: {type(e).__name__} {getattr(e, 'code', '')}".rstrip()) from e


def main() -> int:
    try:
        found = problems(audit(ATTACK), audit(WARNING))
    except Unreadable as e:
        print(f"UNREADABLE {e}")
        return 2
    for p in found:
        print(f"  {p}")
    if found:
        print(f"skill-audit-prose=FAIL {len(found)}")
        return 1
    print("skill-audit-prose=ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
