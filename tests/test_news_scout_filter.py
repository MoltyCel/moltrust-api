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


# ── Research (ops NEWS-SCOUT, Lars 01.12.2026) ───────────────────────────────
# The four items of the 30.11.2026 digest, title and the opening of the
# abstract as the arXiv feed sends them.

def arxiv(title: str, abstract: str, aid: str) -> dict:
    return {"title": title, "link": f"https://arxiv.org/abs/{aid}",
            "summary": f"arXiv:{aid}v1 Announce Type: new  Abstract: {abstract}"}


RESEARCH_OFF = [
    arxiv("From Watching to Playing: Auto-Playing Video Games with a Self-Constructed "
          "Code World Model",
          "Vision-language model (VLM) agents can play video games by selecting actions "
          "from successive screenshots. First, a visual Observer detects game objects and "
          "tracks them across frames with persistent identity.", "2611.35702"),
    arxiv("Climbing the SkyLadder: A Certified Lower Bound of 25 for Kochen-Specker Sets "
          "in $\\mathbb{R}^3$",
          "Can an AI agent find new techniques for a search problem that experts already "
          "optimised? Can we trust a \"no\" answer that the agent's own code produced? "
          "Certification requires complete coverage by certificate checkers that Lean 4 "
          "proves sound. The retained verification records account for all structures.",
          "2611.35799"),
    gn("What did the agent do? A field guide to agent trust", "Medium"),
]

RESEARCH_ON = [
    arxiv("SudoBench: A Contextual Authorization Benchmark for LLM Agents",
          "LLM agents act for users on content that other parties wrote. To act "
          "correctly, an agent must know who gave an instruction and what that party may "
          "do.", "2611.35886"),
    arxiv("Trident: A Tri-LLM Architecture for Securing Dynamic Agentic AI Systems",
          "TRIDENT splits the agent across three LLMs: a Planner-LLM that never reads raw "
          "untrusted text, a Data-LLM that reads it but holds no permissions, and a "
          "Policy-LLM that writes the policies.", "2611.35150"),
    arxiv("Agents that pay: settling x402 micropayments on Base", "We study agents "
          "that pay per request.", "2612.00001"),
    arxiv("Binding LLM agents to W3C DIDs", "Each agent holds a DID.", "2612.00002"),
]


@pytest.mark.parametrize("item", RESEARCH_OFF, ids=lambda i: i["title"][:40])
def test_research_drops_work_without_identity_authorization_or_payments(item):
    assert not ns.keep_item(item, "Research")


@pytest.mark.parametrize("item", RESEARCH_ON, ids=lambda i: i["title"][:40])
def test_research_keeps_identity_authorization_and_payments(item):
    assert ns.keep_item(item, "Research")


def test_research_filter_only_in_research():
    item = RESEARCH_OFF[0]
    assert not ns.research_relevant(item)
    assert ns.keep_item(item, "Agent Economy")


def test_lowercase_did_is_not_a_decentralised_identifier():
    item = arxiv("What the agent did next", "The agent did not stop.", "2612.00003")
    assert not ns.research_relevant(item)


# HKU "Know Your Agent" report, 30.11.2026: Phys.org reposts the HKU release.
# Primary source: https://www.hkuweb3.com/reports/kya/kya-report-01-en.pdf

def test_physorg_repost_is_secondary_and_corroborated_by_hku_release():
    phys = gn("First Know Your Agent report maps a trust gap as AI agents enter the economy",
              "Phys.org")
    hku = gn("HKU Report Calls for Trust-Building as AI Agents Enter the Real Economy",
             "The University of Hong Kong (HKU)")
    assert ns.is_secondary(phys) and not ns.is_secondary(hku)
    alone = {"Agent Economy": [dict(phys)]}
    ns.mark_unbelegt(alone, [phys])
    assert alone["Agent Economy"][0]["_unbelegt"] is True
    both = {"Agent Economy": [dict(phys)]}
    ns.mark_unbelegt(both, [phys, hku])
    assert both["Agent Economy"][0]["_unbelegt"] is False


def test_kucoin_rewrite_is_secondary():
    item = gn("Visa Upgrades CLI to Separate Identity Verification and Stablecoin "
              "Payments for AI Agents", "KuCoin")
    assert ns.is_secondary(item)


def test_generic_delegate_is_not_authorization():
    item = arxiv("SWE-sweep: Can Agents Autonomously Find and Fix Bugs?",
                 "Developers increasingly delegate bug fixing to LLM agents.", "2612.00004")
    assert not ns.research_relevant(item)
    chain = arxiv("Delegation chains for agents", "Agents act under delegated authority.",
                  "2612.00005")
    assert ns.research_relevant(chain)
