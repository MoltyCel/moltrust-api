"""Which markets are sensitive, which headlines count as a report, and the two rules
for the text (ops TAGESPOST-SENSIBLE-MAERKTE-0101). Each with a case that must stay
silent. The questions are from Polymarket and the headlines from Google News, read
on 31.12.2026, except where a case needs a word that was not there.
"""
from __future__ import annotations

import datetime

import pytest

from agents import event_report as er
from agents import market_post_rules as rules
from agents import sensitive_markets as sm

NOW = datetime.datetime(2026, 12, 31, 13, 0, tzinfo=datetime.timezone.utc)
IRAN = "Will the U.S. invade Iran before 2027?"
FORCE = frozenset({sm.FORCE})


@pytest.mark.parametrize("question, kind", [
    (IRAN, sm.FORCE),
    ("Will the U.S. invade Cuba in 2026?", sm.FORCE),
    ("Israel x Iran ceasefire continues through December 31?", sm.FORCE),
    ("EU country blames Russia for new sabotage attack by December 31, 2026?", sm.FORCE),
    ("Houthis capture Taiz city by December 31?", sm.FORCE),
    ("US strike on Mexico by March 31?", sm.FORCE),
    ("Terror attack in Paris before March?", sm.FORCE),
    ("Will more than 100 people be killed in the storm?", sm.DEATH),
    ("Will the senator die before 2028?", sm.DEATH),
    ("Taylor Swift pregnant before 2027?", sm.HEALTH),
    ("Will the king be hospitalized in January?", sm.HEALTH),
    ("Will the senator have a heart attack?", sm.HEALTH),
])
def test_the_words_of_a_question_put_it_in_the_group(question, kind):
    assert sm.by_words(question) == {kind}


@pytest.mark.parametrize("question", [
    "Will Bitcoin reach $55,000 in December?",
    "Will Chris Murphy win the 2028 Democratic presidential nomination?",
    "Will Kevin Warsh cut rates in January?",
    "Will the strike price of the option be above 50?",
    "Over 7.5 strikeouts for the starting pitcher?",
    "Will the teachers' strike in Chicago end by May?",
    "Will the EU and China strike a deal by June?",
    "Will the trade war with Canada end in 2027?",
    "Will Star Wars be the highest grossing movie?",
    "Death Stranding 3 announced before 2028?",
    "Will Bitcoin form a death cross in March?",
    "Will Die Linke enter the Bundestag?",
    "LoL: Total Kills Over/Under 25.5 in Game 1?",
    "Will a 51% attack hit Bitcoin Gold?",
    "New nuclear power plant approved in Texas?",
    "Golden State Warriors vs. Spurs",
])
def test_the_same_words_in_another_sense_do_not(question):
    assert sm.by_words(question) == frozenset()


def test_the_tags_are_whole_names():
    assert sm.by_tags([{"slug": "iran"}, {"slug": "military-strikes"}]) == {sm.FORCE}
    assert sm.by_tags([{"slug": "multi-strikes"}, {"slug": "trade-war"}]) == frozenset()
    assert sm.by_tags([]) == frozenset()


@pytest.mark.parametrize("question, parties, query", [
    (IRAN, ["Iran"], "U.S. invade Iran when:7d"),
    ("Will the U.S. invade Cuba in 2026?", ["Cuba"], "U.S. invade Cuba when:7d"),
    ("Israel x Iran ceasefire continues through January 8, 2027?", ["Israel", "Iran"],
     "Israel Iran ceasefire continues when:7d"),
    ("Will China invade Taiwan by end of 2026?", ["China", "Taiwan"], "China invade Taiwan when:7d"),
    ("New US military action by March 31?", ["US"], "US military action when:7d"),
])
def test_the_parties_and_the_search(question, parties, query):
    assert er.names(question) == parties
    assert er._query(question) == query


@pytest.mark.parametrize("title, question", [
    ("Rubio says US struck Iran fearing it would retaliate for Israeli attack", IRAN),
    ("Iranian troops open fire at the border", IRAN),
    ("War-weary Americans grow less willing to defend Taiwan against a possible Chinese attack",
     "Will China invade Taiwan by end of 2026?"),
    ("Ukraine and Russia trade blame over violations as Christmas truce begins",
     "Russia x Ukraine ceasefire by December 31, 2026?"),
])
def test_a_report_on_the_event_counts(title, question):
    assert er.matches(title, question, FORCE)


@pytest.mark.parametrize("title", [
    "US strikes Cuba in a major escalation leading to a diplomatic rupture",      # another country
    "Iran signs a trade agreement with India",                                   # another event
    "Will the US attack Iran?",
    "Opinion: The motives behind the attack on Iran",
    "Inside Trump’s deceptive war on Iran",
    "Here’s why experts say the attack on Iran violates international law",
    "Polymarket odds of a US strike on Iran fall to 4%",
])
def test_another_story_a_question_an_opinion_or_the_odds_do_not(title):
    assert not er.matches(title, IRAN, FORCE)


def test_a_question_without_a_name_has_no_report():
    assert not er.matches("Troops cross the border", "Will a new war start by March?", FORCE)


def _item(title="US struck Iran again", source="Reuters", published="Wed, 30 Dec 2026 18:00:00 GMT"):
    return {"title": f"{title} - {source}", "source": source, "published": published, "link": "https://n/1"}


def _find(monkeypatch, *items, **k):
    monkeypatch.setattr(er.news_scout, "fetch_google_news", lambda q: list(items))
    return er.find(IRAN, FORCE, NOW, **k)


def test_find_gives_headline_publisher_and_date(monkeypatch):
    long = "ABC News - Breaking News, Latest News and Videos"
    got = _find(monkeypatch, _item('US struck "nuclear" site in Iran', long))
    assert got == er.Report("US struck 'nuclear' site in Iran", "ABC News",
                            datetime.datetime(2026, 12, 30, 18, tzinfo=datetime.timezone.utc), "https://n/1")
    assert er.problem(IRAN, got) is None
    monkeypatch.setattr(er.news_scout, "fetch_google_news", lambda q: [])
    assert er.problem(IRAN, got)


@pytest.mark.parametrize("item", [
    _item(published="Wed, 23 Dec 2026 18:00:00 GMT"),       # older than seven days
    _item(published="Fri, 01 Jan 2027 18:00:00 GMT"),       # from the future
    _item(published=""),
    _item(source="Polymarket"),
    _item(source="NewsCord"),
    _item(title="US STRUCK IRAN AGAIN"),
])
def test_find_passes_over_what_is_no_dated_report(monkeypatch, item):
    assert _find(monkeypatch, item) is None
    assert _find(monkeypatch, item, _item()).title == "US struck Iran again"


def test_find_asks_the_caller_about_the_headline(monkeypatch):
    items = _item("Cause of the blast in Iran attack is unclear"), _item()
    got = _find(monkeypatch, *items, usable=lambda t: not rules.problems("", t, IRAN, True))
    assert got.title == "US struck Iran again"


# ── the two rules for the text ──

@pytest.mark.parametrize("text, rule", [
    ("If you know a public source for what moved this price, please post it here.", "rule 4"),
    ("What moved the price?", "rule 4"),
    ("Share your view below.", "rule 4"),
    ("Does anyone have a source.", "rule 4"),
    ("The market data does not show what caused the rest.", "rule 5"),
    ("The Gamma API doesn't name the people who traded, so a flag leaves the cause open.", "rule 5"),
    ("The reason for the fall is still unknown.", "rule 5"),
    ("The price fell without a clear reason.", "rule 5"),
    ("The deadline explains 1.3 of the 3.7 percentage points by which the price fell.", "rule 5"),
    ("It remains to be seen how the talks end.", "rule 5"),
])
def test_the_rules_for_a_sensitive_market_fire(text, rule):
    assert any(p.startswith(rule) for p in rules.problems("", text, IRAN, True)), text
    # Rule 5 holds for sensitive markets only, rule 4 for every named market.
    assert any(p.startswith("rule 4") for p in rules.problems("", text, IRAN)) or rule == "rule 5"
    assert not any(p.startswith("rule 5") for p in rules.problems("", text, IRAN))


@pytest.mark.parametrize("text", [
    f'At 13:00 UTC on 31 December 2026, Polymarket priced Yes at 0.4% in the market "{IRAN}".',
    "A day earlier it was 0.2%, and a week earlier 0.5%.",
    'ABC News reported on 30 December 2026: "Rubio says US struck Iran".',
    "Such a price falls by itself as the time runs out. With an unchanged chance per day, one day "
    "less would have moved it from 9.0% to 8.7%.",
    "The figures above stand at https://gamma-api.polymarket.com/markets/665374 in the fields "
    "outcomePrices, oneDayPriceChange, volume24hr and volume1wk.",
])
def test_the_sentences_of_the_post_keep_them(text):
    assert rules.problems("", text, IRAN, True) == []
