"""post-deep on a market about war (ops TAGESPOST-SENSIBLE-MAERKTE-0101).

The program runs the way cron runs it on the market of the draft Lars dropped on
31.12.2026 (BEITRAG-D4AAC9D768, Gamma 665374). Only the network is replaced: the
Gamma API, the news search and Telegram. Which markets belong to the group and
which headlines count is tested in tests/test_sensitive_markets.py.
"""
from __future__ import annotations

import datetime
import json
import logging
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

REPO = Path(__file__).resolve().parents[1]
for p in (str(REPO), str(REPO / "agents")):
    if p not in sys.path:
        sys.path.insert(0, p)

from agents import news_scout, post_evidence as pe  # noqa: E402
from app import notify, social_drafts  # noqa: E402

pytestmark = pytest.mark.usefixtures("voice_gate_fixture_rules")

NOW = datetime.datetime.now(datetime.timezone.utc)
YESTERDAY = NOW - datetime.timedelta(days=1)
HEADLINE = "Rubio says US struck Iran fearing it would retaliate for Israeli attack"
IRAN = json.loads((REPO / "tests/fixtures/polymarket/market_665374.json").read_text())
BITCOIN = dict(IRAN, id="7561663", question="Will Bitcoin reach $55,000 in December?")
API = "https://gamma-api.polymarket.com/markets/"


def falling(market: dict) -> dict:
    """The market with a deadline in 30 days and a fall the deadline does not explain."""
    last = (NOW + datetime.timedelta(days=30)).astimezone(ZoneInfo("America/New_York"))
    end = last.replace(hour=23, minute=59, second=0, microsecond=0)
    return dict(market, outcomePrices='["0.04", "0.96"]', oneDayPriceChange=-0.05,
                endDate=end.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                description='This market will resolve to "Yes" if the event happens by '
                            f'{last:%B} {last.day}, {last.year}, 11:59 PM ET. Otherwise "No".')


def news(title: str = HEADLINE, publisher: str = "ABC News", when: datetime.datetime = YESTERDAY) -> dict:
    return {"title": f"{title} - {publisher}", "source": publisher, "link": "https://news.example/1",
            "summary": "", "published": when.strftime("%a, %d %b %Y %H:%M:%S GMT")}


@pytest.fixture
def world(monkeypatch, tmp_path):
    """run(markets, reports) runs post-deep. The drafts and the messages it left."""
    # agents/moltguard.py opens its log when imported, in the live tree.
    monkeypatch.setattr(logging, "FileHandler", lambda *a, **k: logging.NullHandler())
    import moltguard as mg
    drafts, messages, asked = [], [], []
    monkeypatch.setattr(social_drafts, "offer", lambda *a, **k: drafts.append((a, k)) or "3F9A0C71DE")
    monkeypatch.setattr(social_drafts, "all_drafts", lambda: [])
    monkeypatch.setattr(notify, "send_telegram", lambda text, **k: messages.append((text, k)) or True)
    monkeypatch.setattr(mg, "SCAN_FILE", tmp_path / "scan.json")
    monkeypatch.setattr(news_scout, "FETCH_ERRORS", [])

    def run(markets: list[dict], reports: list[dict], tags: dict | None = None):
        known = {m["id"]: m for m in markets}

        def get(url, **k):
            asked.append(url)
            market_id, _, rest = url.removeprefix(API).partition("/")
            status, answer = 200, known[market_id]
            if rest == "tags":
                answer = (tags or {}).get(market_id, [])
                status = 500 if answer is None else 200
            return httpx.Response(status, json=answer, request=httpx.Request("GET", url))

        monkeypatch.setattr(httpx, "get", get)
        monkeypatch.setattr(news_scout, "fetch_google_news", lambda q, locale="en-US": list(reports))
        (tmp_path / "scan.json").write_text(json.dumps({
            "timestamp": NOW.isoformat(),
            "anomalies": [{"market": {"id": m["id"]}, "flags": []} for m in markets]}))
        mg.cmd_post_deep()
        return drafts, messages, asked

    run.mg = mg
    return run


def text_of(drafts) -> str:
    (args, _), = drafts
    return args[2][0]


# ── rule 1: no question about the cause ──

def test_rule_1_the_post_asks_the_readers_nothing(world):
    drafts, _, _ = world([falling(IRAN)], [news()])
    text = text_of(drafts).replace(IRAN["question"], "")
    assert "?" not in text
    assert "please post" not in text and "what moved" not in text


# ── rule 2: no hint that the cause is open ──

def test_rule_2_the_post_does_not_say_that_the_cause_is_open(world):
    drafts, _, _ = world([falling(IRAN)], [news()])
    text = text_of(drafts)
    assert "days are left" in text          # the deadline itself is a fact and stays
    for hint in ("does not show", "the rest", "The deadline explains"):
        assert hint not in text, hint


@pytest.mark.parametrize("sentence, rule", [
    ("Tell us what moved the price of this market.", "rule 4"),
    ("The reason for the move is unclear.", "rule 5"),
    ("The market data does not name who traded.", "rule 5"),
])
def test_a_template_that_breaks_rule_1_or_2_is_refused(world, monkeypatch, caplog, sentence, rule):
    real = world.mg.market_post

    def post(*a):
        title, paragraphs, facts = real(*a)
        facts["extra"] = pe.Fact(sentence, "probe", lambda: None, True)
        return title, paragraphs + [[(sentence, ["extra"])]], facts

    monkeypatch.setattr(world.mg, "market_post", post)
    with caplog.at_level("INFO"):
        drafts, _, _ = world([falling(IRAN)], [news()])
    assert drafts == [] and f"draft refused: {rule}" in caplog.text


# ── rule 3: only with a dated public report ──

def test_rule_3_the_post_cites_the_report_with_its_date(world):
    drafts, messages, _ = world([falling(IRAN)], [news()])
    day = f"{YESTERDAY.day} {YESTERDAY:%B %Y}"
    assert f'ABC News reported on {day}: "{HEADLINE}".' in text_of(drafts)
    assert "https://news.example/1" in drafts[0][1]["context"]
    assert messages == []


@pytest.mark.parametrize("reports", [
    [],
    [news(when=NOW - datetime.timedelta(days=8))],
    [news("US strikes Cuba in a major escalation")],
    [news(publisher="A Blog Nobody Knows")],
])
def test_rule_3_without_a_report_there_is_no_draft_and_lars_is_told(world, caplog, reports):
    with caplog.at_level("INFO"):
        drafts, messages, asked = world([falling(IRAN), falling(BITCOIN)], reports)
    assert drafts == []
    (text, how), = messages
    assert text.startswith("Keine Tagespost von moltguard_v1: kein datierter Bericht")
    assert IRAN["question"] in text and how["art"] == "tagespost-ohne-bericht"
    assert "Run done: no post, reason no_report_on_the_event" in caplog.text
    # The day has no post. The next market is not a way around it.
    assert not any(BITCOIN["id"] in url for url in asked)


def test_a_search_that_failed_is_told_apart_from_no_report(world, monkeypatch):
    monkeypatch.setattr(news_scout, "FETCH_ERRORS", ["429"])
    _, messages, _ = world([falling(IRAN)], [])
    assert "nicht lesbar" in messages[0][0]


def test_a_report_that_is_gone_on_the_second_look_stops_the_draft(world, monkeypatch, caplog):
    from agents import event_report
    monkeypatch.setattr(event_report, "problem", lambda q, r: "the news search no longer lists the report")
    drafts, _, _ = world([falling(IRAN)], [news()])
    assert drafts == [] and "no longer lists the report" in caplog.text


# ── every other market ──

def test_a_market_outside_the_group_may_rest_on_a_second_value(world, monkeypatch):
    from agents import spot_price
    monkeypatch.setattr(spot_price, "_read", lambda url: 48719.78)
    drafts, messages, _ = world([falling(BITCOIN)], [])
    text = text_of(drafts)
    assert "the cause of the rest" in text and "Coinbase quoted" in text
    assert "reported on" not in text and messages == []


def test_a_market_known_only_by_its_tag_needs_a_report(world):
    hormuz = falling(dict(IRAN, id="2176270", question="Strait of Hormuz traffic returns to normal by December 31?"))
    drafts, messages, _ = world([hormuz], [], {"2176270": [{"slug": "diplomacy-ceasefire"}]})
    assert drafts == [] and len(messages) == 1


def test_a_market_whose_tags_cannot_be_read_is_skipped(world, caplog):
    drafts, messages, _ = world([falling(BITCOIN)], [news()], {BITCOIN["id"]: None})
    assert drafts == [] and messages == []
    assert f"market {BITCOIN['id']} skipped, not readable" in caplog.text
