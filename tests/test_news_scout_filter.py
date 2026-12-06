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


# ── "agent" without AI, Competitors (ops NEWS-SCOUT-2, Lars 06.12.2026) ──────
# Titles and Google News sources as the digests of 22.11.-06.12.2026 carried
# them (logs/news_scout.log and its rotations on the server).

ALL_TOPICS = ("Regulation", "Agent Economy", "Competitors", "Research")

NON_AI = [
    gn("Mistaken ICE Agent identity leads to gunfire in Stanislaus County", "FOX40"),
    gn("Taiwan mulls foreign agent registry, plans amendments to anti-infiltration law",
       "ThePrint"),
    gn("Land Registry plea to agents to sign up to new search service", "Estate Agent Today"),
    # Google News puts the publisher into the summary as well.
    dict(gn("Why knowing your local market is no longer enough", "Elite Agent"),
         summary='<a href="https://news.google.com/x">Why knowing your local market is no '
                 'longer enough</a>&nbsp;&nbsp;<font color="#6f6f6f">Elite Agent</font>'),
    gn("Insurance agent registry opens for 2027 licence renewals", "Insurance Journal"),
    gn("Real estate agents without AI still close more deals", "Inman"),
    gn("Neue Pflichten für Versicherungsagenten ab Januar", "NZZ"),
]


@pytest.mark.parametrize("item", NON_AI, ids=lambda i: i["title"][:40])
def test_non_ai_agent_dropped_everywhere(item):
    assert ns.non_ai_agent(item)
    for topic in ALL_TOPICS:
        assert not ns.keep_item(item, topic)


AI_AGENTS = [
    gn("Salesforce Launches Agent Memory, Agent Identity to Follow in December", "Brief IA"),
    gn("x402 lets AI agents pay for APIs on their own, within limits", "Crypto Briefing"),
    gn("We have high output but low confidence: 11 leaders on the AI agent trust problem",
       "The New Stack"),
    gn("ICE deploys AI agents to triage visa paperwork", "Reuters"),
    gn("Shufti Features Know Your Agent, Patented Age Verification, and Document "
       "Intelligence in its Innovation Drop Fall Edition", "GlobeNewswire"),
    gn("Scaling an autonomous agent from one team to fifty: A serverless-to-container "
       "decision framework", "The New Stack"),
    gn("Agent Security & Identity (Part 2): Who Are You, Who's Your Agent, And What "
       "Should They Be Allowed?", "HackerNoon"),
    gn("BNB Chain ERC-8004 Registry Records 392,228 Agent IDs", "www.tokenpost.com"),
]


@pytest.mark.parametrize("item", AI_AGENTS, ids=lambda i: i["title"][:40])
def test_ai_agent_items_are_not_dropped_as_non_ai(item):
    assert not ns.non_ai_agent(item)


def test_negated_ai_is_no_ai_context():
    item = gn("Agents without AI still close more deals", "Inman")
    assert ns.non_ai_agent(item)
    item = gn("Agents with AI close more deals", "Inman")
    assert not ns.non_ai_agent(item)


def test_arxiv_agent_paper_counts_as_ai_context():
    chain = arxiv("Delegation chains for agents", "Agents act under delegated authority.",
                  "2612.00005")
    assert not ns.non_ai_agent(chain)
    assert ns.keep_item(chain, "Research")


def test_items_without_agent_are_untouched():
    item = gn("EU AI Act: Commission publishes guidelines for general-purpose AI", "Euractiv")
    assert not ns.non_ai_agent(item)


COMPETITORS_ON = [
    gn("Shufti Features Know Your Agent, Patented Age Verification, and Document "
       "Intelligence in its Innovation Drop Fall Edition", "GlobeNewswire"),
    gn("SEON Moves Beyond Know Your Agent to Approve Trusted AI Agents Without Adding "
       "Friction to Customers", "WBOC TV"),
    gn("Oscilar Launches Agentic Intelligence to Bring 'Know Your Agent' Into Real-Time "
       "Risk Decisions", "Business Wire"),
    gn("Vouched Adds Know Your Agent Detection to FICO Marketplace (FICO)", "GuruFocus"),
    gn("As FBI Warns of Agentic AI Attacks, LexisNexis Risk Solutions Brings Know Your "
       "Agent Intelligence to Healthcare", "PR Newswire"),
    gn("SEON expands Know Your Agent tools for AI agents", "The Paypers"),
    gn("AstraSync raises seed round for AI agent credentials", "TechCrunch"),
    gn("Incode’s Know Your Agent Controls Access for Customer AI Agents", "Unite.AI"),
    gn("Can Okta's Agent Identity Platform Capture the AI Security Opportunity?",
       "Yahoo Finance Singapore"),
    gn("AWS Automates Agent Registry Updates with Event-Driven Architecture",
       "The Chenab Times"),
]

COMPETITORS_OFF = [
    gn("Singapore's MAS Proposes 'Know-Your-Agent' Rules, Sandbox for AI-Driven "
       "Stablecoin Payments", "BigGo Finance"),
    gn("MAS Plans a 'Know Your Agent' Protocol for AI in Finance", "OneSafe"),
    gn("Binance publishes 'Know Your Agent' framework for AI financial agents", "NewsBytes"),
    gn("You’ve Heard of Know Your Customer; Now It’s Time to Know Your Agent",
       "Corporate Compliance Insights"),
    gn("Know your agent or you will pay the price", "The Star"),
    gn("Know Your Agent: Nearly One in Four Financial Services Marketing Leaders Now Write "
       "First for AI Agents, New Typeface Signal Report Finds", "Business Wire"),
    gn("Patterns Endure: A2A Needs an Agent Registry Before It Needs More Agents",
       "Communications of the ACM"),
    gn("Agent skills registry — browse & install", "explainx.ai"),
    gn("CFTC Chair Selig Asks Whether AI Trading Agents Need 'Know-Your-Agent' Rules",
       "CoinMarketCap"),
    gn("Know your agent: HKMA sets sights on AI risks in banking", "FinanceAsia"),
    gn("‘Know Your Agent’ will be the new rule of the AI age", "Financial Times"),
    gn("Filing hurricane claim could raise rates; Pensacola agent says know your "
       "deductible first", "WEAR TV"),
    gn("Japan weighs foreign agent registry for lobbyists to curb interference",
       "Nikkei Asia"),
    gn("Land Registry plea to agents to sign up to new search service", "Estate Agent Today"),
    gn("Taiwan mulls foreign agent registry, plans amendments to anti-infiltration law",
       "ThePrint"),
]


@pytest.mark.parametrize("item", COMPETITORS_ON, ids=lambda i: i["title"][:40])
def test_competitors_keeps_kya_and_agent_trust_providers(item):
    assert ns.keep_item(item, "Competitors")


@pytest.mark.parametrize("item", COMPETITORS_OFF, ids=lambda i: i["title"][:40])
def test_competitors_drops_regulators_opinion_and_non_ai(item):
    assert not ns.keep_item(item, "Competitors")


def test_competitors_filter_only_in_competitors():
    item = COMPETITORS_OFF[0]
    assert not ns.competitors_relevant(item)
    assert ns.keep_item(item, "Agent Economy")


def test_provider_name_needs_word_boundary():
    item = gn("This season's top AI agent launches", "The Verge")
    assert not ns.competitors_relevant(item)
