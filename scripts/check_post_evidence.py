#!/usr/bin/env python3
"""Do the daily posts reach Lars only with evidence, and does the check still refuse?

    python3 scripts/check_post_evidence.py

Ops TAGESPOST-QUALITAET-1227, MOLTGUARD-POST-REGEL-1229, TAGESPOST-SENSIBLE-MAERKTE-0101,
TAGESPOST-MINDESTGEHALT-1231, FIX-TAGESPOST-VOLUMEN-DOLLAR-0101 and
FIX-HERALD-VOLUMEN-DOLLAR-0101. For the invariant c-daily-post-needs-evidence. Nine things, each a finding of its own:

  * a file that calls `social_drafts.offer` without standing in OFFERS, so a new
    program cannot put unchecked drafts before Lars unnoticed. The two daily
    posts go through `post_evidence.offer` (read from the source, nothing runs);
  * one of the two drafts of 26 and 27 December 2026 passes the check;
  * a sentence that is its own fact is refused, which would mean the check
    refuses everything and a silent day proves nothing;
  * agents/moltguard.py does not ask agents/market_post_rules.py, or one of its
    three rules lets the market draft of 26 December through, or they refuse a
    plain reading of a market;
  * agents/moltguard.py does not ask agents/sensitive_markets.py or
    agents/event_report.py, the invasion of Iran is no sensitive market, a Bitcoin
    market is one, or the sentences Lars dropped on 31 December pass;
  * the specification retold on 31 December 2026 passes one of the three rules on
    subject, title and source;
  * a volume of Polymarket, which is a number of shares, passes with a dollar sign,
    or the same sentence in shares is refused;
  * the Herald digest or its card names that volume as money, or the Herald takes
    a text from the model that does;
  * the market post has a subject with the reading alone, has none with a dated
    report or a second value, or asks the readers something (ops
    MARKET-POST-MINDESTGEHALT-0101).

The last line is `daily posts <n>, findings <m>`. Exit 0 when m is 0, else 1, and
2 when a daily post is not found or the voice rules cannot be read.
"""
from __future__ import annotations

import ast
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from agents import event_report, market_post_rules, post_evidence, sensitive_markets, spot_price, voice_gate  # noqa: E402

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
RETOLD = REPO / "tests" / "fixtures" / "daily_post_draft_20261231.json"
READING = REPO / "tests" / "fixtures" / "polymarket" / "market_1107878.json"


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
    lead = "Our check PROBE-17 found 12 agents that nobody had vouched for when it ran."
    fact["g"] = post_evidence.Fact(lead, "probe", lambda: None, True, finding="PROBE-17")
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


def sensitive_findings() -> list[str]:
    path = REPO / "agents" / "moltguard.py"
    out = [f"agents/moltguard.py does not ask {module}.{name}"
           for module, name in (("sensitive_markets", "by_words"), ("sensitive_markets", "by_tags"),
                                ("event_report", "find")) if not _calls(path, module, name)]
    iran = "Will the U.S. invade Iran before 2027?"
    if not sensitive_markets.by_words(iran) or not sensitive_markets.by_tags([{"slug": "military-strikes"}]):
        out.append("the invasion of Iran is not a sensitive market")
    if sensitive_markets.by_words("Will Bitcoin reach $55,000 in December?") \
            or sensitive_markets.by_tags([{"slug": "multi-strikes"}]):
        out.append("a Bitcoin market is a sensitive market")
    for rule, text in (("rule 4", "If you know a public source for what moved this price, please post it here."),
                       ("rule 5", "The market data does not show what moved the rest.")):
        if not any(b.startswith(rule) for b in market_post_rules.problems("", text, iran, True)):
            out.append(f"the draft of 31 December 2026 passes {rule}")
    if not any(b.startswith("rule 4") for b in market_post_rules.problems(
            "", "If you know a public source for what moved this price, please post it here.", "A market")):
        out.append("the closing question of the market post passes rule 4")
    if market_post_rules.problems(f'A reading of the market "{iran}"', "Polymarket priced Yes at 0.4%.", iran, True):
        out.append("a plain reading of a sensitive market is refused")
    return out


def unit_findings() -> list[str]:
    """The two sentences of the market post until 01.01.2027, and the same two in shares."""
    out = []
    for sentence in ("Trading volume on Polymarket over the last 24 hours was {}2,710,079{}.",
                     "Over the last seven days it averaged {}630,658{} a day."):
        if not any(b.startswith("rule 6") for b in market_post_rules.problems("", sentence.format("$", ""), None)):
            out.append(f"a volume in shares passes as dollars: {sentence.format('$', '')}")
        if market_post_rules.problems("", sentence.format("", " shares"), None):
            out.append(f"a volume in shares is refused: {sentence.format('', ' shares')}")
    return out


def herald_findings() -> list[str]:
    """Market 8139999 on 01.01.2027: 597,854 shares, traded for about 199,000 USDC."""
    from agents import digest_card, herald_v3
    pick = {"marketId": "8139999", "marketQuestion": "A market", "anomalyScore": 70,
            "signals": {"volumeChange24h": 597854, "volumeSpike": True}}
    texts = {"data of the Herald digest": herald_v3.digest_data([pick], 20),
             "fallback text of the Herald digest": herald_v3.digest_fallback_text([pick], 20),
             "card of the Herald digest": digest_card.meta_line(pick["signals"])}
    out = [f"the {name} does not name the volume in shares" for name, text in texts.items()
           if "598K shares" not in text or "$" in text]
    ask = herald_v3.generate_with_claude
    try:
        for text, kept in (("A market took a $598K swing in 24h.", False),
                           ("598K shares changed hands in 24h.", True)):
            herald_v3.generate_with_claude = lambda *a, _text=text, **k: _text
            if (herald_v3.generate_digest_text([pick], 20) == text) is not kept:
                out.append(f"the Herald {'refuses' if kept else 'takes'} the text: {text}")
    finally:
        herald_v3.generate_with_claude = ask
    return out


def subject_findings() -> list[str]:
    """The retold specification, each sentence its own fact: only the three rules can stop it."""
    draft = json.loads(RETOLD.read_text(encoding="utf-8"))
    facts: dict[str, post_evidence.Fact] = {}
    text = []
    for paragraph in draft["body"].split("\n\n"):
        text.append([])
        for s in voice_gate.sentences(paragraph):
            key = f"s{len(facts)}"
            facts[key] = post_evidence.Fact(s, draft["sources"][0], lambda: None, name="W3C data model")
            text[-1].append((s, [key]))
    found = post_evidence.problems((draft["title"], list(facts)), text, facts, refresh=False)
    return [f"the retold specification of 31 December 2026 passes the rule on its {rule}"
            for rule, sign in (("subject", "no subject"), ("title", "the title repeats"),
                               ("source", "does not name its source")) if not any(sign in f for f in found)]


def reading_findings() -> list[str]:
    """The template with the reading alone, with a report and with a second value. Nothing is fetched."""
    handler = logging.FileHandler
    logging.FileHandler = lambda *a, **k: logging.NullHandler()      # moltguard opens its log when imported
    try:
        from agents import moltguard
    finally:
        logging.FileHandler = handler
    now = datetime.now(timezone.utc)
    market = json.loads(READING.read_text(encoding="utf-8")) | {"question": "Will Bitcoin reach $55,000 in December?"}
    report = event_report.Report("Bitcoin reaches $55,000", "Reuters", now, "https://news.example/1")
    spot = spot_price.Spot("Bitcoin", 48719.78, 55000.0, spot_price.URL.format(pair="BTC-USD"))
    out = []
    for name, more, carries in (("the reading alone", (), False), ("a dated report", (report,), True),
                                ("a second value", (None, spot), True)):
        _, paragraphs, facts = moltguard.market_post(market, {"timestamp": now.isoformat()}, now, *more)
        if bool(post_evidence._subject_problems(paragraphs, facts)) is carries:
            out.append(f"the market post with {name} {'is refused' if carries else 'passes'}")
        text = post_evidence.body(paragraphs)
        if any(p.startswith("rule 4") for p in market_post_rules.problems("", text, market["question"])):
            out.append(f"the market post with {name} asks the readers something")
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
    findings += market_rule_findings() + sensitive_findings() + subject_findings() + unit_findings()
    findings += herald_findings() + reading_findings()
    for f in findings:
        print(f"FINDING {f}")
    print(f"daily posts {len(DAILY)}, findings {len(findings)}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
