"""post-deep refuses three kinds of text about a running market (ops MOLTGUARD-POST-REGEL-1229).

The program runs the way cron runs it, on a market whose draft holds, with one
more sentence in it. The sentence is its own checked fact, so the evidence check
lets it through and only the rule can stop it. The patterns themselves are tested
in tests/test_market_post_rules.py.
"""
import datetime
import json
import logging
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
for p in (str(REPO), str(REPO / "agents")):
    if p not in sys.path:
        sys.path.insert(0, p)

from agents import event_report  # noqa: E402
from agents import post_evidence as pe  # noqa: E402
from app import social_drafts  # noqa: E402

pytestmark = pytest.mark.usefixtures("voice_gate_fixture_rules")

MARKET = json.loads((REPO / "tests/fixtures/polymarket/market_1107878.json").read_text())
# The market is about war, so its post needs a report (ops TAGESPOST-SENSIBLE-MAERKTE-0101).
REPORT = event_report.Report("US strikes Cuba in a major escalation", "AP News",
                             datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1), "https://news.example/1")


@pytest.fixture
def offered(monkeypatch):
    out = []
    monkeypatch.setattr(social_drafts, "offer", lambda *a, **k: out.append((a, k)) or "3F9A0C71DE")
    monkeypatch.setattr(social_drafts, "all_drafts", lambda: [])
    return out


@pytest.fixture
def run(monkeypatch, tmp_path, caplog, offered):
    """Run post-deep with `sentence` added to the draft. The log of the run."""
    # agents/moltguard.py opens its log when imported, in the live tree.
    monkeypatch.setattr(logging, "FileHandler", lambda *a, **k: logging.NullHandler())
    import moltguard as mg
    scan = {"timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "anomalies": [{"market": {"id": "1107878"}, "flags": [{"type": "volume_spike"}]}]}
    (tmp_path / "scan.json").write_text(json.dumps(scan))
    monkeypatch.setattr(mg, "SCAN_FILE", tmp_path / "scan.json")
    monkeypatch.setattr(mg, "read_market", lambda i: dict(MARKET))
    monkeypatch.setattr(mg, "_report_for", lambda *a: REPORT)
    monkeypatch.setattr(event_report, "problem", lambda *a: None)
    real = mg.market_post

    def with_sentence(sentence):
        def post(*a):
            title, paragraphs, facts = real(*a)
            facts["extra"] = pe.Fact(sentence, "probe", lambda: None, True)
            return title, paragraphs + [[(sentence, ["extra"])]], facts
        monkeypatch.setattr(mg, "market_post", post)
        with caplog.at_level("INFO"):
            mg.cmd_post_deep()
        return caplog.text
    return with_sentence


def test_rule_1_no_suspicion_next_to_a_named_market(run, offered):
    log = run("The volume of the last day points to wash trading in this market.")
    assert offered == []
    assert "draft refused: rule 1" in log and "Run done: no post, reason market_post_rule" in log


def test_rule_1_no_traders_of_a_named_market(run, offered):
    log = run("Two wallets hold most of the Yes shares in this market.")
    assert offered == []
    assert "draft refused: rule 1" in log


def test_rule_2_no_advice_to_people_who_trade(run, offered):
    log = run("Avoid this market until the deadline has passed.")
    assert offered == []
    assert "draft refused: rule 2" in log


def test_rule_3_no_product_next_to_a_suspicion(run, offered):
    log = run("MolTrust reads the trades of this market for signs of collusion.")
    assert offered == []
    assert "draft refused: rule 3" in log


def test_a_sentence_that_breaks_no_rule_reaches_lars(run, offered):
    run("We read this market until the end of the year.")
    assert len(offered) == 1


def test_the_template_names_no_trader_and_no_flag(run, offered):
    run("We read this market until the end of the year.")
    text = offered[0][0][2][0]
    for word in ("trader", "flag", "unusual", "compare"):
        assert word not in text, word
