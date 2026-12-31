#!/usr/bin/env python3
"""Do the daily posts reach Lars only with evidence, and does the check still refuse?

    python3 scripts/check_post_evidence.py

Ops TAGESPOST-QUALITAET-1227 and MOLTGUARD-POST-REGEL-1229. For the invariant
c-daily-post-needs-evidence. Four things, each a finding of its own:

  * a file that calls `social_drafts.offer` without standing in OFFERS, so a new
    program cannot put unchecked drafts before Lars unnoticed. The two daily
    posts go through `post_evidence.offer` (read from the source, nothing runs);
  * one of the two drafts of 26 and 27 December 2026 passes the check;
  * a sentence that is its own fact is refused, which would mean the check
    refuses everything and a silent day proves nothing;
  * agents/moltguard.py does not ask agents/market_post_rules.py, or one of its
    three rules lets the market draft of 26 December through, or they refuse a
    plain reading of a market.

The last line is `daily posts <n>, findings <m>`. Exit 0 when m is 0, else 1, and
2 when a daily post is not found or the voice rules cannot be read.
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from agents import market_post_rules, post_evidence, voice_gate  # noqa: E402

DAILY = {"agents/moltbook_poster.py", "agents/moltguard.py"}
# Everybody else who puts drafts before Lars, and what checks the text there.
OFFERS = {
    "agents/post_evidence.py": "the check itself",
    "agents/proof_post.py": "figures from the registry export, voice_gate",
    "agents/syndicate.py": "teaser of a published article, voice_gate against it",
    "agents/herald_v3.py": "digest of measured markets, voice_gate against them",
    "agents/ambassador.py": "comment_gate; its post mode is off since 23.09.2026",
    "agents/board_digest.py": "repeats the board, content_violations",
}
DRAFTS = REPO / "tests" / "fixtures" / "daily_post_drafts_20261227.json"


def _calls(path: Path, module: str, name: str = "offer") -> bool:
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == name
               and isinstance(n.func.value, ast.Name) and n.func.value.id == module
               for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))))


def callers(module: str, root: Path = REPO) -> set[str]:
    files = [p for d in ("agents", "app", "scripts", "moltbook", "lib", "ops")
             for p in (root / d).rglob("*.py")]
    return {str(p.relative_to(root)) for p in files
            if f"{module}.offer(" in p.read_text(encoding="utf-8", errors="replace")
            and _calls(p, module)}


def refused(name: str, refresh: bool = False) -> bool:
    """Whether the draft of 26/27 December is refused, sentence by sentence."""
    draft = json.loads(DRAFTS.read_text(encoding="utf-8"))[name]
    facts, _ = post_evidence.register()
    held = {i: f._replace(check=lambda: None) for i, f in facts.items()}
    # Each sentence may lean on every fact there is, and still does not hold.
    text = [[(s, list(held)) for s in voice_gate.sentences(p)] for p in draft["body"].split("\n\n")]
    found = [p for paragraph in text for s, ids in paragraph
             for p in post_evidence._sentence_problems(s, ids, held)]
    whole = post_evidence.problems((draft["title"], list(held)), text, held, refresh=refresh)
    return bool(found) and any(p.startswith("voice_gate: ") for p in whole)


def passes(refresh: bool = False) -> bool:
    text = "MolTrust withholds the trust score of an agent with fewer than 3 endorsers."
    fact = {"f": post_evidence.Fact(text, "probe", lambda: None, True)}
    title = ("The trust score of an agent with fewer than 3 endorsers", ["f"])
    lead = "The score of an agent needs 3 endorsers before it is shown to anybody who asks."
    fact["g"] = post_evidence.Fact(lead, "probe", lambda: None)
    return not post_evidence.problems(title, [[(lead, ["g"]), (text, ["f"])]], fact, refresh=refresh)


def market_rule_findings() -> list[str]:
    out = []
    if not _calls(REPO / "agents" / "moltguard.py", "market_post_rules", "problems"):
        out.append("agents/moltguard.py does not ask market_post_rules")
    draft = json.loads(DRAFTS.read_text(encoding="utf-8"))["moltguard"]
    broken = market_post_rules.problems(draft["title"], draft["body"], "Will the U.S. invade Cuba in 2026?")
    out += [f"the market draft of December 2026 passes {rule}" for rule in ("rule 1", "rule 2", "rule 3")
            if not any(b.startswith(rule) for b in broken)]
    question = "Will the CEO be convicted of fraud in 2026?"
    if market_post_rules.problems(f'A reading of the market "{question}"', "MoltGuard reads the public Gamma "
                                  "API of Polymarket every two hours. Polymarket priced Yes at 4.5%.", question):
        out.append("a plain reading of a market is refused")
    return out


def main() -> int:
    try:
        voice_gate.load_rules(refresh=False)
    except RuntimeError as e:
        print(f"UNREADABLE: {e}")
        return 2
    lost = DAILY - callers("post_evidence")
    if lost:
        print("UNREADABLE: daily posts without post_evidence.offer: " + ", ".join(sorted(lost)))
        return 2
    findings = [f"{f} offers drafts and is not listed in OFFERS"
                for f in sorted(callers("social_drafts") - set(OFFERS))]
    findings += [f"the draft of {n} from December 2026 passes" for n in ("moltbook_poster", "moltguard")
                 if not refused(n)]
    if not passes():
        findings.append("a sentence that is its own fact is refused")
    findings += market_rule_findings()
    for f in findings:
        print(f"FINDING {f}")
    print(f"daily posts {len(DAILY)}, findings {len(findings)}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
