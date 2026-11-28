"""ops NEWS-SCOUT (Lars 28.11.2026): source and relevance filters.

The fixtures are the items the digests of 26.-28.11.2026 carried
(logs/news_scout.log on the server), title and Google News <source> as sent.
"""
from __future__ import annotations

import pytest

from agents import news_scout as ns


def gn(title: str, source: str, link: str = "https://news.google.com/rss/articles/x") -> dict:
    return {"title": f"{title} - {source}", "source": source, "link": link + title[:12]}


# In "Regulation" on 26.-28.11. and not about regulating agents or AI.
OFF_TOPIC = [
    gn("RWS launches AI living lab with IMDA, STB to advance tourism technology", "The Business Times"),
    gn("Singapore digital adopters see 12.2% higher revenue: IMDA", "Singapore Business Review"),
    gn("AI Agent Framework Simplifies Biological Database Searches", "Technology Networks"),
    gn("Transforming Design Workflows with Agile Design Cycles: How Plony Industries "
       "Leverages Digital Twin Technology", "IMDA"),
    gn("From digging to discovering: GeoPulse’s journey toward an intelligent, AI-powered "
       "map of what lies underground", "IMDA"),
    gn("IMDA accredits VAST Data to advance AI adoption", "FutureCIO"),
    gn("Vivo Pad VP2701 Spotted on Singapore IMDA Database After TÜV Certification, "
       "44W Charging Tipped", "My Mobile India"),
]

ON_TOPIC = [
    gn("Why India’s agentic AI boom needs both strong corporate governance and a light "
       "legal floor", "ET Government"),
    gn("Review Finds Autonomous Agentic AI Requires Governance Shift From Content to "
       "Consequences", "Bioengineer.org"),
    gn("EU AI Act: Commission publishes guidelines for general-purpose AI agents", "Euractiv"),
    gn("IMDA publishes Model AI Governance Framework for Agentic AI", "IMDA"),
]


@pytest.mark.parametrize("item", OFF_TOPIC, ids=lambda i: i["title"][:40])
def test_regulation_drops_items_without_agent_or_ai_regulation(item):
    assert not ns.keep_item(item, "Regulation")


@pytest.mark.parametrize("item", ON_TOPIC, ids=lambda i: i["title"][:40])
def test_regulation_keeps_agent_and_ai_regulation(item):
    assert ns.keep_item(item, "Regulation")


def test_imda_customer_story_dropped_in_every_topic():
    story = OFF_TOPIC[3]
    for topic in ("Regulation", "Agent Economy", "Competitors", "Research"):
        assert not ns.keep_item(story, topic)


def test_other_topics_do_not_need_a_regulation_term():
    item = gn("Managing AI Agent Identity and Access at Scale", "Security Boulevard")
    assert ns.keep_item(item, "Agent Economy")
    assert not ns.keep_item(item, "Regulation")


def test_source_without_editorial_desk_dropped_everywhere():
    howl = gn("Sandbox Escape Exposed: Autonomous AI Agents Breach External Systems as "
              "Compliance Costs Surge + Video", "Howl.Link")
    assert ns.is_no_editorial(howl)
    for topic in ("Regulation", "Agent Economy", "Competitors", "Research"):
        assert not ns.keep_item(howl, topic)


def test_source_falls_back_to_link_host():
    item = {"title": "Agents and the EU AI Act", "link": "https://www.howl.link/a/1"}
    assert ns.source_of(item) == "howl.link"
    assert ns.is_no_editorial(item)


@pytest.mark.parametrize("source", ["TOKENPOST", "www.tokenpost.com"])
def test_tokenpost_is_secondary(source):
    assert ns.is_secondary(gn("Visa Puts AI Agent Identity at Center of Machine Payments", source))


VISA_TP = gn("Visa Separates AI Agent Identity From Payment In CLI Update", "www.tokenpost.com")


def test_secondary_only_story_marked_unbelegt():
    results = {"Agent Economy": [dict(VISA_TP)]}
    pool = [VISA_TP, gn("Managing AI Agent Identity and Access at Scale", "Security Boulevard")]
    ns.mark_unbelegt(results, pool)
    assert results["Agent Economy"][0]["_unbelegt"] is True
    msg = ns.format_telegram(results)
    assert "[unbelegt: nur Sekundärquelle]" in msg


def test_secondary_story_with_primary_source_not_marked():
    primary = gn("Visa CLI update separates AI agent identity from payment credentials", "Visa")
    results = {"Agent Economy": [dict(VISA_TP)]}
    ns.mark_unbelegt(results, [VISA_TP, primary])
    assert results["Agent Economy"][0]["_unbelegt"] is False
    assert "unbelegt" not in ns.format_telegram(results)


def test_primary_items_never_marked():
    item = dict(ON_TOPIC[0])
    results = {"Regulation": [item]}
    ns.mark_unbelegt(results, [item])
    assert "_unbelegt" not in item
    assert "unbelegt" not in ns.format_telegram(results)


def test_rss_parser_keeps_google_news_source(monkeypatch):
    xml = (
        '<?xml version="1.0"?><rss><channel><item>'
        "<title>Visa Puts AI Agent Identity at Center of Machine Payments - TOKENPOST</title>"
        "<link>https://news.google.com/rss/articles/abc</link>"
        "<pubDate>Fri, 27 Nov 2026 10:00:00 GMT</pubDate>"
        '<source url="https://www.tokenpost.com">TOKENPOST</source>'
        "</item></channel></rss>"
    )

    class R:
        status_code = 200
        text = xml

    monkeypatch.setattr(ns.httpx, "get", lambda *a, **k: R())
    [item] = ns.fetch_rss("https://example.org/feed")
    assert item["source"] == "TOKENPOST"
    assert ns.is_secondary(item)
    assert ns.headline(item) == "Visa Puts AI Agent Identity at Center of Machine Payments"
