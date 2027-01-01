"""Every sentence of a daily post rests on a fact that holds (ops TAGESPOST-QUALITAET-1227).

The refused drafts run in tests/test_daily_post_refused.py the way cron runs them.
Here: each rule of agents/post_evidence.py with a case that fails and one that
passes, and a good draft of each program that reaches social_drafts.offer().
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

NOW = datetime.datetime(2026, 12, 27, 11, 20, tzinfo=datetime.timezone.utc)
MARKET = json.loads((REPO / "tests/fixtures/polymarket/market_1107878.json").read_text())
# The market is about war, so its post needs a report (ops TAGESPOST-SENSIBLE-MAERKTE-0101).
REPORT = event_report.Report("US strikes Cuba in a major escalation", "AP News",
                             datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1), "https://news.example/1")
FACTS = {
    "score": pe.Fact("By PROBE-1, MolTrust withholds the trust score of an agent with fewer than 3 endorsers.",
                     "app/x.py:N", lambda: None, True, finding="PROBE-1"),
    "sybil": pe.Fact("ERC-8004 warns that Sybil attacks can inflate the reputation of fake agents.", "eip",
                     lambda: None, name="ERC-8004"),
    "truth": pe.Fact("Verifying a credential does not imply the truth of the claims in it.", "w3c",
                     lambda: None),
}
TITLE = ("Sybil attacks and the score of an agent with fewer than 3 endorsers", ["sybil", "score"])
GOOD = [[(FACTS["sybil"].text, ["sybil"]), (FACTS["score"].text, ["score"])]]


@pytest.fixture
def offered(monkeypatch):
    out = []
    monkeypatch.setattr(social_drafts, "offer", lambda *a, **k: out.append((a, k)) or "3F9A0C71DE")
    monkeypatch.setattr(social_drafts, "all_drafts", lambda: [])
    return out


@pytest.fixture
def mg(monkeypatch, tmp_path):
    # agents/moltguard.py opens its log when imported, in the live tree.
    monkeypatch.setattr(logging, "FileHandler", lambda *a, **k: logging.NullHandler())
    import moltguard
    scan = {"timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "anomalies": [{"market": {"id": "1107878"}, "flags": [{"type": "volume_spike"}]}]}
    (tmp_path / "scan.json").write_text(json.dumps(scan))
    monkeypatch.setattr(moltguard, "SCAN_FILE", tmp_path / "scan.json")
    monkeypatch.setattr(moltguard, "read_market", lambda i: dict(MARKET))
    monkeypatch.setattr(moltguard, "_report_for", lambda *a: REPORT)
    monkeypatch.setattr(event_report, "problem", lambda *a: None)
    return moltguard


# ── a sentence against its facts ──

@pytest.mark.parametrize("sentence, ids, reason", [
    ("Sybil attacks can inflate the reputation of fake agents.", [], "names no fact"),
    ("Sybil attacks can inflate the reputation of fake agents.", ["nope"], "do not exist"),
    ("MolTrust withholds the trust score of an agent with fewer than 5 endorsers.", ["score"], "5"),
    ("MolTrust withholds the trust score of an agent with fewer than five endorsers.", ["score"], "five"),
    ("Sybil attacks always inflate the reputation of fake agents.", ["sybil"], "always"),
    ("Sybil attacks can inflate the reputation of fake agents, and MolTrust stops them.", ["sybil"],
     "stops"),
    ("Verifying a credential implies the truth of the claims in it.", ["truth"], "negation"),
    ("Sybil attacks can not inflate the reputation of fake agents.", ["sybil"], "negation"),
    ("We inflate the reputation of agents.", ["sybil"], "without a fact about MolTrust"),
])
def test_a_sentence_that_says_more_than_its_facts_is_refused(sentence, ids, reason):
    found = pe._sentence_problems(sentence, ids, FACTS)
    assert found and any(reason in f for f in found), found


@pytest.mark.parametrize("sentence, ids", [
    ("The reputation of fake agents can be inflated by a Sybil attack.", ["sybil"]),
    ("MolTrust withholds the score when an agent has fewer than three endorsers.", ["score"]),
    ("The claims in a credential and their truth are not implied by verifying it.", ["truth"]),
    ("A Sybil attack in the US can inflate the reputation of agents in US.", None),
])
def test_a_sentence_in_the_words_of_its_facts_passes(sentence, ids):
    facts = dict(FACTS, us=pe.Fact("A Sybil attack in the US can inflate the reputation of agents.", "x",
                                   lambda: None))
    assert pe._sentence_problems(sentence, ids or ["us"], facts) == []


# ── the draft ──

def test_a_draft_whose_facts_hold_reaches_lars_with_its_sources(offered):
    got = pe.offer("moltbook_poster", TITLE, GOOD, FACTS, account="a", submolt="s", headline="h")
    assert got == ("3F9A0C71DE", "ok")
    (args, kw), = offered
    assert args == ("moltbook_poster", ["moltbook"], [f"{FACTS['sybil'].text} {FACTS['score'].text}"])
    assert kw["title"] == TITLE[0] and kw["target"] == {"account": "a", "submolt": "s"}
    assert "app/x.py:N" in kw["context"] and "eip" in kw["context"]


def test_a_fact_that_does_not_hold_today_stops_the_draft(offered, caplog):
    facts = dict(FACTS, score=FACTS["score"]._replace(check=lambda: "GET /x is not live"))
    got = pe.offer("moltbook_poster", TITLE, GOOD, facts, account="a", submolt="s", headline="h")
    assert got == (None, pe.REFUSED) and offered == []
    assert "fact score does not hold: GET /x is not live" in caplog.text


def test_the_voice_gate_stops_a_draft_whose_facts_hold(offered, caplog):
    title = ("Can Sybil attacks inflate the reputation of fake agents?", ["sybil"])
    got = pe.offer("moltbook_poster", title, GOOD, FACTS, account="a", submolt="s", headline="h")
    assert got == (None, pe.REFUSED) and offered == []
    assert "voice_gate: g1x_rhetorical_opener" in caplog.text


def test_without_the_voice_rules_nothing_goes_out(offered, monkeypatch, tmp_path):
    from agents import voice_gate
    voice_gate._CACHE.clear()
    monkeypatch.setattr(voice_gate, "DOC_SCAN", tmp_path / "missing.md")
    got = pe.offer("moltbook_poster", TITLE, GOOD, FACTS, account="a", submolt="s", headline="h")
    assert got == (None, pe.REFUSED) and offered == []


# ── the register ──

def test_every_fact_names_a_source_and_every_topic_known_facts():
    raw = json.loads(pe.REGISTER.read_text())
    for name, fact in raw["facts"].items():
        assert bool(pe.OURS.search(fact["text"])) <= bool(fact.get("ours")), name
        if fact.get("ours") and not fact.get("finding") and not fact.get("position"):
            assert fact.get("code") and (fact.get("route") or fact.get("live")), name
        if fact.get("code"):
            assert pe.code_problem(**fact["code"]) is None, name
        assert pe._sentence_problems(fact["text"], [name], pe.register()[0]) == [], name
    for topic, ids in raw["topics"].items():
        assert len(ids) >= 4 and set(ids) <= set(raw["facts"]), topic
        # voice_gate g2f wants a number in every post, and it can only come from here.
        assert any(c.isdigit() for i in ids for c in raw["facts"][i]["text"]), topic


SPEC = {"name": "The spec", "text": "The spec says that agents are not safe."}


def _pages(monkeypatch, pages):
    def page(url):
        if url not in pages:
            raise pe.requests.ConnectionError(url)
        return pages[url]
    monkeypatch.setattr(pe, "_page", page)


@pytest.mark.parametrize("fact, reason", [
    ({}, "names no source"),
    ({"ours": True, "code": {"path": "app/keyless_register.py", "symbol": "verify_pop"}}, "live answer"),
    ({"code": {"path": "app/keyless_register.py", "symbol": "sybil_shield"}}, "has no sybil_shield"),
    ({"code": {"path": "app/keyless_register.py", "symbol": "CHALLENGE_TTL_SECONDS", "value": 60}},
     "another value"),
    ({"code": {"path": "app/keyless_register.py", "symbol": "verify_pop"}, "route": "GET /shield"},
     "GET /shield is not live"),
    (SPEC | {"quote": {"url": "https://spec", "text": "agents are safe"}}, "the quote is not at"),
    (SPEC | {"quote": {"url": "https://gone", "text": "x"}}, "source not readable"),
])
def test_a_fact_without_its_source_does_not_hold(monkeypatch, fact, reason):
    _pages(monkeypatch, {pe.API + "/openapi.json": '{"paths": {"/x": {"get": {}}}}',
                         "https://spec": "<html><p>agents are\n <b>not</b> safe</p></html>"})
    assert reason in pe._register_problem(fact)


def test_a_fact_with_its_source_holds(monkeypatch):
    _pages(monkeypatch, {pe.API + "/openapi.json": '{"paths": {"/x": {"get": {}}}}',
                         "https://spec": "<html><p>agents are\n <b>not</b> safe</p></html>"})
    assert pe._register_problem(SPEC | {"quote": {"url": "https://spec", "text": "agents are not safe"}}) is None
    assert pe._register_problem({"ours": True, "route": "GET /x", "code": {
        "path": "app/keyless_register.py", "symbol": "CHALLENGE_TTL_SECONDS", "value": 300}}) is None


# ── the market post ──

def test_the_cuba_market_gives_a_draft_that_holds(offered, mg):
    assert mg.cmd_post_deep() == "3F9A0C71DE"
    (args, kw), = offered
    text = args[2][0]
    assert kw["title"] == 'A reading of the market "Will the U.S. invade Cuba in 2026?"'
    assert "https://gamma-api.polymarket.com/markets/1107878" in text
    for word in ("Scenario", "Sybil", "odds", "identity"):
        assert word not in text


def test_the_numbers_are_those_of_the_market(mg):
    scan = {"timestamp": NOW.isoformat()}
    _, paragraphs, _ = mg.market_post(MARKET, scan, NOW)
    text = pe.body(paragraphs)
    # outcomePrices 0.045, oneDayPriceChange -0.0375, volume24hr 563,863, volume1wk 1,687,319
    assert "At 11:20 UTC on 27 December 2026, Polymarket priced Yes at 4.5%" in text
    assert "A day earlier it was 8.2%, and a week earlier 5.3%." in text
    assert "was 563,863 shares." in text and "241,046 shares a day" in text and "2.3 times that average" in text
    # 1 - (1 - 0.0825) ^ (4.735 / 5.735) = 0.0686
    assert "by the end of 31 December 2026, Eastern Time, and 4.7 days are left" in text
    assert "from 8.2% to 6.9%" in text
    assert "The deadline explains 1.3 of the 3.7 percentage points" in text


def test_a_market_without_a_deadline_is_not_explained_by_one(mg):
    m = dict(MARKET, description='This market will resolve to "Yes" if the price is above 5 on '
                                 'December 31, 2026. Otherwise, it will resolve to "No".')
    _, paragraphs, _ = mg.market_post(m, {"timestamp": NOW.isoformat()}, NOW)
    assert "deadline" not in pe.body(paragraphs) and "days are left" not in pe.body(paragraphs)


@pytest.mark.parametrize("change", [
    {"closed": True}, {"outcomes": '["Up", "Down"]'}, {"oneDayPriceChange": None}, {"volume1wk": None}])
def test_a_thin_reading_gives_no_post(mg, change):
    assert mg.market_post(dict(MARKET, **change), {"timestamp": NOW.isoformat()}, NOW) is None


def test_a_price_that_moved_since_the_reading_stops_the_draft(offered, mg, monkeypatch, caplog):
    prices = iter(['["0.045", "0.955"]', '["0.200", "0.800"]'])
    monkeypatch.setattr(mg, "read_market", lambda i: dict(MARKET, outcomePrices=next(prices)))
    with caplog.at_level("INFO"):
        assert mg.cmd_post_deep() is None
    assert offered == []
    assert "the price moved from 4.5% to 20.0%" in caplog.text
    assert "Run done: no post, reason evidence_missing" in caplog.text


@pytest.mark.parametrize("change", [
    {"volume24hr": 9e6}, {"volume1wk": None}, {"endDate": "2027-07-01T03:59:00Z"}, {"closed": True},
    {"oneDayPriceChange": 0.2}])
def test_every_field_the_post_states_is_read_twice(mg, monkeypatch, change):
    monkeypatch.setattr(mg, "read_market", lambda i: dict(MARKET))
    assert mg._market_problem(MARKET, 0.045) is None
    monkeypatch.setattr(mg, "read_market", lambda i: dict(MARKET, **change))
    assert mg._market_problem(MARKET, 0.045)


def test_an_old_scan_stops_the_sentence_about_the_scanner(mg):
    old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=9)).isoformat()
    assert "old" in mg._scan_problem({"timestamp": old})
    fresh = datetime.datetime.now(datetime.timezone.utc).isoformat()
    assert mg._scan_problem({"timestamp": fresh}) is None


def test_a_market_offered_this_week_is_not_offered_again(offered, mg, monkeypatch, caplog):
    monkeypatch.setattr(social_drafts, "all_drafts", lambda: [{
        "source": "moltguard", "status": "dropped",
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "title": 'A reading of the market "Will the U.S. invade Cuba in 2026?"'}])
    with caplog.at_level("INFO"):
        assert mg.cmd_post_deep() is None
    assert offered == [] and "reason no_market_to_describe" in caplog.text
