"""What the daily market post needs besides a price (ops MARKET-POST-MINDESTGEHALT-0101).

Lars 01.01.2027, after BEITRAG-15B262B5F6, BEITRAG-70B1BB2927 and BEITRAG-C56B055BAF,
each a price reading with a question at the end:

  1. No market post asks the readers what moved the price.
  2. A reading alone is no post. It needs a dated public report on the topic or a
     value from a second source. With neither there is no draft, and Lars is told.

The program runs the way cron runs it. Only the network is replaced: the Gamma API,
Coinbase, the news search and Telegram.
"""
from __future__ import annotations

import datetime
import json
import logging
import sys
from pathlib import Path

import httpx
import pytest

REPO = Path(__file__).resolve().parents[1]
for p in (str(REPO), str(REPO / "agents")):
    if p not in sys.path:
        sys.path.insert(0, p)

from agents import event_report as er  # noqa: E402
from agents import market_post_rules, news_scout, post_evidence  # noqa: E402
from app import notify, social_drafts  # noqa: E402

pytestmark = pytest.mark.usefixtures("voice_gate_fixture_rules")

NOW = datetime.datetime.now(datetime.timezone.utc)
YESTERDAY = NOW - datetime.timedelta(days=1)
COINBASE = "https://api.coinbase.com/v2/prices/BTC-USD/spot"
CUBA = json.loads((REPO / "tests/fixtures/polymarket/market_1107878.json").read_text())
BITCOIN = dict(CUBA, id="8168299", question="Will Bitcoin dip to $48,000 in January?")
FED = dict(CUBA, id="3215011",
           question="Will the Fed decrease interest rates by 25 bps after the January 2027 meeting?")
FED_HEADLINE = "Fed cuts interest rates by 25 bps"
QUESTION_AT_THE_END = "If you know a public source for what moved this price, please post it here."


def news(title: str = FED_HEADLINE, when: datetime.datetime = YESTERDAY) -> dict:
    return {"title": f"{title} - Reuters", "source": "Reuters", "link": "https://news.example/1",
            "summary": "", "published": when.strftime("%a, %d %b %Y %H:%M:%S GMT")}


@pytest.fixture
def world(monkeypatch, tmp_path):
    """run(markets, reports, spot) runs post-deep. The drafts and the messages it left."""
    # agents/moltguard.py opens its log when imported, in the live tree.
    monkeypatch.setattr(logging, "FileHandler", lambda *a, **k: logging.NullHandler())
    import moltguard as mg
    drafts, messages, asked = [], [], []
    monkeypatch.setattr(social_drafts, "offer", lambda *a, **k: drafts.append((a, k)) or "3F9A0C71DE")
    monkeypatch.setattr(social_drafts, "all_drafts", lambda: [])
    monkeypatch.setattr(notify, "send_telegram", lambda text, **k: messages.append((text, k)) or True)
    monkeypatch.setattr(mg, "SCAN_FILE", tmp_path / "scan.json")
    monkeypatch.setattr(news_scout, "FETCH_ERRORS", [])

    def run(markets: list[dict], reports: list[dict] = (), spot=None):
        """`spot` holds the answers of Coinbase in turn, the last one stays. None is an error 500."""
        known, prices = {m["id"]: m for m in markets}, list(spot or [None])

        def get(url, **k):
            asked.append(url)
            status, answer = 200, {}
            if url == COINBASE:
                price = prices.pop(0) if len(prices) > 1 else prices[0]
                status = 200 if price else 500
                answer = {"data": {"amount": price, "base": "BTC", "currency": "USD"}}
            else:
                market_id, _, rest = url.rpartition("/markets/")[2].partition("/")
                answer = [] if rest == "tags" else known[market_id]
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


# ── rule 1: no question at the end, for any market ──

@pytest.mark.parametrize("market, reports, spot", [
    (FED, [news()], None),
    (BITCOIN, [], ["48719.78"]),
    (CUBA, [news("US strikes Cuba in a major escalation")], None),
], ids=["report", "second value", "sensitive"])
def test_rule_1_no_market_post_asks_what_moved_the_price(world, market, reports, spot):
    text = text_of(world([market], reports, spot)[0]).replace(market["question"], "")
    assert not market_post_rules.ASKS.search(text)
    assert "please post" not in text and "what moved" not in text


def test_rule_1_a_template_with_the_question_is_refused(world, monkeypatch, caplog):
    real = world.mg.market_post

    def post(*a):
        title, paragraphs, facts = real(*a)
        facts["extra"] = post_evidence.Fact(QUESTION_AT_THE_END, "probe", lambda: None, name="Polymarket")
        paragraphs[-1].append((QUESTION_AT_THE_END, ["extra"]))
        return title, paragraphs, facts

    monkeypatch.setattr(world.mg, "market_post", post)
    with caplog.at_level("INFO"):
        drafts, _, _ = world([FED], [news()])
    assert drafts == [] and "draft refused: rule 4: a question to the readers" in caplog.text


# ── rule 2: a report or a second value ──

def test_rule_2_a_report_on_the_topic_carries_the_post(world):
    drafts, messages, asked = world([FED], [news()])
    day = f"{YESTERDAY.day} {YESTERDAY:%B %Y}"
    assert f'Reuters reported on {day}: "{FED_HEADLINE}".' in text_of(drafts)
    assert messages == [] and COINBASE not in asked


def test_rule_2_a_second_value_carries_the_post(world):
    drafts, messages, _ = world([BITCOIN], spot=["48719.78"])
    assert ("Coinbase quoted Bitcoin at 48,719.78 US dollars at the same time, 1.5% above the "
            "48,000.00 US dollars in the question.") in text_of(drafts)
    assert COINBASE in drafts[0][1]["context"] and messages == []


@pytest.mark.parametrize("market, reports, spot, why", [
    (FED, [], None, "Für diese Frage gibt es keinen Vergleichskurs."),
    (FED, [news(when=NOW - datetime.timedelta(days=8))], None, "keinen Vergleichskurs"),
    (FED, [news("Fed names a new head of supervision")], None, "keinen Vergleichskurs"),
    (BITCOIN, [], None, "Der Kurs von Coinbase war nicht lesbar."),
], ids=["nothing", "old report", "other topic", "Coinbase down"])
def test_rule_2_with_neither_there_is_no_draft_and_lars_is_told(world, caplog, market, reports, spot, why):
    other = dict(BITCOIN, id="8168206")
    with caplog.at_level("INFO"):
        drafts, messages, asked = world([market, other], reports, spot)
    assert drafts == []
    (text, how), = messages
    assert text.startswith("Keine Tagespost von moltguard_v1: kein datierter Bericht zum Thema und kein "
                           "Vergleichswert aus einer zweiten Quelle.")
    assert market["question"] in text and why in text and how["art"] == "tagespost-ohne-bericht"
    # The reason the watchdog knows as a silence on purpose.
    assert "Run done: no post, reason no_report_on_the_event" in caplog.text
    # The day has no post. The next market is not a way around it.
    assert not any(other["id"] in url for url in asked)


def test_rule_2_next_to_a_sensitive_market_a_second_value_is_not_enough(world):
    war = dict(BITCOIN, question="Will Bitcoin dip to $48,000 in January after an invasion of Taiwan?")
    drafts, messages, asked = world([war], spot=["48719.78"])
    assert drafts == [] and COINBASE not in asked
    assert "kein datierter Bericht zum Ereignis" in messages[0][0]


def test_rule_2_the_template_alone_has_no_subject(world):
    """Even if the program forgot to ask, agents/post_evidence.py refuses the bare reading."""
    title, paragraphs, facts = world.mg.market_post(FED, {"timestamp": NOW.isoformat()}, NOW)
    facts = {k: f._replace(check=lambda: None) for k, f in facts.items()}
    assert any("no subject" in p for p in post_evidence.problems(title, paragraphs, facts))


def test_a_spot_price_that_moved_since_the_reading_stops_the_draft(world, caplog):
    drafts, _, _ = world([BITCOIN], spot=["48719.78", "52000.00"])
    assert drafts == [] and "the spot price moved from 48,719.78 to 52,000.00" in caplog.text


# ── which headline is about the topic ──

@pytest.mark.parametrize("title, question", [
    (FED_HEADLINE, FED["question"]),
    ("Bitcoin dips to $48,000 as stocks slide", BITCOIN["question"]),
    ("Trump to visit China in April", "Will Trump visit China by June 30?"),
    ("Trump says he will not veto bill to toughen controls on AI chip exports",
     "Will Trump veto the chip export bill?"),
    ("Leeds United FC win at Everton", "Will Leeds United FC win on 2027-01-01?"),
])
def test_a_headline_on_the_topic_counts(title, question):
    assert er.matches(title, question, frozenset())


@pytest.mark.parametrize("title, question", [
    ("Trump raises tariffs on China", "Will Trump visit China by June 30?"),
    ("Rubio wins Republican presidential nomination",
     "Will Vance win the 2028 Republican presidential nomination?"),
    ("Bayern FC win again", "Will Leeds United FC win on 2027-01-01?"),
    ("Bitcoin conference opens in Las Vegas", BITCOIN["question"]),
    # Read on 01.01.2027: pages made for every game, and tips.
    ("Boston Bruins vs Chicago Blackhawks Box Score - January 01, 2027 - The Athletic",
     "Boston Bruins vs. Chicago Blackhawks"),
    ("Philadelphia 76ers at Milwaukee Bucks - NBA Game Summary - Jan 01, 2027", "76ers vs. Bucks"),
    ("Iowa-Notre Dame CFP predictions for Cotton Bowl, picks against spread", "Iowa vs. Notre Dame"),
    ("Will the Fed decrease interest rates by 25 bps?", FED["question"]),
    ("Polymarket odds: Fed to decrease interest rates by 25 bps", FED["question"]),
])
def test_a_headline_on_something_else_does_not(title, question):
    assert not er.matches(title, question, frozenset())


# ── which question has a second value ──

@pytest.mark.parametrize("question, asked", [
    ("Will Bitcoin reach $52,000 on January 1?", 52000),
    ("Will the price of Bitcoin be above $92,500.50 on January 1?", 92500.5),
    ("Will Bitcoin hit $150k by December 31, 2027?", 150000),
])
def test_a_question_on_the_price_of_a_coin_has_a_second_value(monkeypatch, question, asked):
    from agents import spot_price
    monkeypatch.setattr(spot_price, "_read", lambda url: 48719.78)
    assert spot_price.find(question) == spot_price.Spot("Bitcoin", 48719.78, asked, COINBASE)


@pytest.mark.parametrize("question", [
    "Will the price of Bitcoin be between $90,000 and $92,000 on January 1?",
    "Will Bitcoin reach $2.5T in market value?",
    "Will MicroStrategy's Bitcoin reach $55,000?",
    "Will Satoshi move any Bitcoin by June 30, 2027?",
    "Will the average Ornn H100 rental price in January 2027 be above $2.50?",
])
def test_any_other_question_has_none_and_asks_nobody(monkeypatch, question):
    from agents import spot_price
    monkeypatch.setattr(spot_price, "_read", lambda url: pytest.fail("Coinbase was asked"))
    assert spot_price.find(question) is None


@pytest.mark.parametrize("data", [
    {"amount": "48719.78", "currency": "EUR"}, {"amount": "0", "currency": "USD"},
    {"amount": "nan", "currency": "USD"}, {"currency": "USD"}])
def test_an_answer_without_a_price_in_dollars_is_no_value(monkeypatch, data):
    from agents import spot_price
    monkeypatch.setattr(httpx, "get", lambda url, **k: httpx.Response(
        200, json={"data": data}, request=httpx.Request("GET", url)))
    with pytest.raises((ValueError, KeyError)):
        spot_price.find(BITCOIN["question"])
