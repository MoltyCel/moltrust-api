"""The market post names volume in shares (ops FIX-TAGESPOST-VOLUMEN-DOLLAR-0101).

Market 7488575 on 01.01.2027: volume24hr 2,710,079. The trade feed of the same 24
hours had 2,707,957 shares for 671,561 USDC. The draft said "$2,710,079".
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

from agents import market_post_rules, post_evidence  # noqa: E402

SHARES, USDC = 2_710_079, 671_561
NOW = datetime.datetime(2026, 12, 27, 11, 20, tzinfo=datetime.timezone.utc)
MARKET = dict(json.loads((REPO / "tests/fixtures/polymarket/market_1107878.json").read_text()),
              volume24hr=SHARES, volume1wk=7 * 630_658)


@pytest.fixture
def text(monkeypatch):
    # agents/moltguard.py opens its log when imported, in the live tree.
    monkeypatch.setattr(logging, "FileHandler", lambda *a, **k: logging.NullHandler())
    import moltguard
    _, paragraphs, _ = moltguard.market_post(MARKET, {"timestamp": NOW.isoformat()}, NOW)
    return post_evidence.body(paragraphs)


def test_shares_are_called_shares_and_never_dollars(text):
    assert f"over the last 24 hours was {SHARES:,} shares." in text
    assert "it averaged 630,658 shares a day" in text
    # No trades are read, so the post knows no amount of money.
    assert "$" not in text and f"{USDC:,}" not in text


def test_the_post_passes_the_rule_on_the_unit(text):
    assert not [p for p in market_post_rules.problems("", text, MARKET["question"]) if p.startswith("rule 6")]


@pytest.mark.parametrize("sentence", [
    "Trading volume on Polymarket over the last 24 hours was $2,710,079.",
    "Over the last seven days it averaged $630,658 a day.",
    "The market has $5.7M total volume.",
    "At 2.3 times the average, $1,000 changed hands.",
])
def test_rule_6_fires(sentence):
    assert [p[:6] for p in market_post_rules.problems("", sentence, None)] == ["rule 6"]


@pytest.mark.parametrize("sentence", [
    "Trading volume on Polymarket over the last 24 hours was 2,710,079 shares.",
    "In the last 24 hours 2,707,957 shares changed hands for 671,561 USDC.",
    "Trading volume was 5,000 shares. Bitcoin stood at $55,000.",
    "A share pays $1 when the market resolves to Yes.",
])
def test_rule_6_is_silent(sentence):
    assert market_post_rules.problems("", sentence, None) == []


def test_the_question_of_the_market_may_name_dollars():
    question = "Will trading volume of Bitcoin reach $55,000 in December?"
    assert market_post_rules.problems(f'A reading of the market "{question}"', "", question) == []
