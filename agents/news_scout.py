"""MolTrust News Scout — Daily RSS/news scan for MolTrust-relevant developments."""

from __future__ import annotations

import json
import os
import re
import sys
import time
import hashlib
# defusedxml protects against XXE / Billion Laughs / DTD-bomb attacks on
# untrusted RSS feeds. It is declared in requirements.txt, so there is no
# stdlib fallback: falling back to xml.etree would silently drop exactly the
# protection this import exists for, on the one input that is fully external.
import defusedxml.ElementTree as ET  # type: ignore[import]
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import quote_plus

import httpx

# Der Pfad zum Repo, aus der Datei selbst. Python legt beim Skriptaufruf
# das Verzeichnis des Skripts auf sys.path, nicht das
# Arbeitsverzeichnis — ohne diese Zeile braucht der Aufruf ein
# PYTHONPATH aus der Crontab, und eine Crontab, die den Suchpfad setzt,
# ist dieselbe unsichtbare Ueberstimmung wie POLL_RPC_URL am 09.10.2026.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agents import news_scout_github as github
from agents import news_scout_services as services
from app import gh, notify

notify.silence_http_request_logs()

# ── Config ──────────────────────────────────────────────────────────────────

DATA_DIR = Path(os.path.expanduser("~/moltstack/data"))
LOG_DIR = Path(os.path.expanduser("~/moltstack/logs"))
CACHE_FILE = DATA_DIR / "news_sent_urls.json"
HEARTBEAT_FILE = DATA_DIR / "news_scout_heartbeat.json"


USER_AGENT = "MolTrust-NewsScout/1.0"
# Until 20.12.2026 MAX_ITEMS capped the whole digest at 12, four per section in
# topic order, so Competitors and Research often got nothing (ops
# NEWS-SCOUT-BREITE-1220). The cap is per section now, from `limits` in the
# watch list; MAX_ITEMS stays as the fallback for a section without an entry.
MAX_ITEMS = 4
LOOKBACK_HOURS = 48
# Telegram allows 4096 characters; each part of the digest stays below this.
TELEGRAM_PART_LIMIT = 3800

WATCHLIST_FILE = Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) \
    / "config" / "news_scout_watchlist.yaml"


class WatchlistError(RuntimeError):
    """The watch list is missing or malformed. The run stops: scanning with
    no list or half a list would report a quiet day that is not one."""


def load_watchlist(path: Path | None = None) -> dict:
    import yaml

    path = path or WATCHLIST_FILE
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as e:
        raise WatchlistError(f"watch list unreadable: {path}: {e}") from e
    if not isinstance(data, dict):
        raise WatchlistError(f"watch list is not a mapping: {path}")
    for key in ("vendors", "deal_topics", "deal_queries", "deal_feeds",
                "competitor_queries", "dach_queries", "limits", "einordnung"):
        if not data.get(key):
            raise WatchlistError(f"watch list without {key!r}: {path}")
    for group, spec in data["vendors"].items():
        if not isinstance(spec, dict) or not spec.get("names") or not spec.get("field") \
                or not isinstance(spec.get("alone"), bool):
            raise WatchlistError(f"vendor group {group!r} needs names, field and alone")
    for field in data["deal_topics"]:
        if field not in data["vendors"]:
            raise WatchlistError(f"deal topic {field!r} has no vendor group for its field name")
    for kind in ("acquisition", "funding"):
        if kind not in data["einordnung"]:
            raise WatchlistError(f"einordnung without {kind!r}")
    return data

# ── Topics ──────────────────────────────────────────────────────────────────

TOPICS = [
    {
        "emoji": "🏛️",
        "name": "Regulation",
        "keywords": [
            "agentic AI governance", "IMDA", "EU AI Act agents",
            "AI agent framework", "autonomous agents compliance",
        ],
        "feeds": [
            "https://news.ycombinator.com/rss",
            "https://techcrunch.com/feed/",
        ],
    },
    # Deals and DACH (ops NEWS-SCOUT-BREITE-1220) take their searches and feeds
    # from config/news_scout_watchlist.yaml and their own relevance test
    # instead of the keyword score: a FinSMEs headline "Aembit Raises $25M"
    # shares no words with any search term. Deals runs before Agent Economy,
    # so an acquisition shows with buyer, target and amount, and its other
    # reports stay out of the later sections.
    {
        "emoji": "💼",
        "name": "Deals",
        "keywords": [],
        "feeds": [],
    },
    {
        "emoji": "🤖",
        "name": "Agent Economy",
        "keywords": [
            "AI agent identity", "agent trust", "A2A protocol",
            "agent authorization", "x402", "MCP agent",
        ],
        "feeds": [
            "https://news.ycombinator.com/rss",
            "https://techcrunch.com/feed/",
            "https://www.theblock.co/rss.xml",
        ],
    },
    {
        "emoji": "🎯",
        "name": "Competitors",
        "keywords": [
            "AstraSync", "Know Your Agent", "agent registry",
            "agent identity platform",
        ],
        # Google News only. Plus `competitor_queries` from the watch list.
        "feeds": [],
    },
    # DACH: German-language Google News (de-CH, de-DE).
    {
        "emoji": "🏔️",
        "name": "DACH",
        "keywords": [],
        "feeds": [],
    },
    # GitHub: gists of watched authors, issues and discussions of watched
    # repositories, from config/news_scout_github.yaml through the GitHub API
    # (ops NEWS-SCOUT-GITHUB-QUELLE-1223). No feeds, no Google News.
    {
        "emoji": "🐙",
        "name": "GitHub",
        "keywords": [],
        "feeds": [],
    },
    # Services: at most five new paid services for agents from the weekly list
    # (ops DIENSTE-RADAR-1227). No feeds, no Google News.
    {
        "emoji": "🛒",
        "name": "Services",
        "keywords": [],
        "feeds": [],
    },
    {
        "emoji": "📄",
        "name": "Research",
        "keywords": [
            "agent trust", "agent identity", "verifiable credentials agent",
            "W3C DID agent", "agent authorization",
        ],
        "feeds": [
            "https://rss.arxiv.org/rss/cs.AI",
            "https://rss.arxiv.org/rss/cs.CR",
        ],
    },
]

# ── Source filters (ops NEWS-SCOUT, Lars 28.11.2026) ────────────────────────
#
# "Regulation" carries only items about regulating agents or AI. Before this,
# the "IMDA" keyword filled the section with IMDA customer stories, a tablet
# certification and revenue statistics, and the "AI agent framework" keyword
# with a biology database tool.
#
# Sources without an editorial desk are dropped in every section. Items whose
# only source is a secondary outlet (TokenPost rewriting a Visa update) stay in
# the digest marked "unbelegt", unless another source in the same run carries
# the same story. Both lists are matched against the normalised source name or
# host, so a new entry is one lowercase string.

# LinkedIn: company posts and advertising (digest of 22.12.2026, one Gartner
# download offer twice).
NO_EDITORIAL_SOURCES = {"howl.link", "linkedin", "linkedin.com"}
# Outlets that rewrite or repost what others published: TokenPost and KuCoin
# news rewrite company updates, Phys.org reposts university press releases
# (the HKU "Know Your Agent" report of 30.11.2026 came in both ways; the
# primary source is the report itself, hkuweb3.com/KYA/report).
SECONDARY_SOURCES = {"tokenpost", "kucoin", "phys.org"}
REGULATION_TOPIC = "Regulation"
RESEARCH_TOPIC = "Research"

_AI_TERMS = re.compile(
    r"\b(?:ai|a\.i\.|artificial intelligence|agents?|agentic|llms?|"
    r"genai|generative ai|machine learning|algorithmic)\b"
)
_REGULATION_TERMS = re.compile(
    r"\b(?:regulat\w*|legislat\w*|laws?|lawmakers?|ai act|bill|rules?|"
    r"rulemaking|guidelines?|guidance|governance|complian\w*|supervis\w*|"
    r"oversight|polic(?:y|ies)|policymakers?|regulators?|"
    r"ministry|parliament|congress|senate|commission|consultation|mandatory|"
    r"liability|accountability|enforcement|ban|bans|banned)\b"
)
# "Research" (ops NEWS-SCOUT, Lars 01.12.2026) carries only work on agent
# identity, authorization or payments. The arXiv cs.AI/cs.CR feeds otherwise
# bring every paper that mentions an agent: on 30.11. a Kochen-Specker bound
# and a video-game player. Title and abstract are read, since arXiv titles
# rarely name the topic. Bare "identity", "trust" and "certificate" do not
# count: the video-game abstract tracks objects "with persistent identity",
# the Kochen-Specker abstract asks whether to "trust" a result and checks
# "certificates". Bare "delegate" does not count either: "developers delegate
# bug fixing to agents" is no authorization topic.
_RESEARCH_AGENT_TERMS = re.compile(
    r"\b(?:agents?|agentic|llms?|multi-agent|autonomous systems?)\b"
)
_RESEARCH_TOPIC_TERMS = re.compile(
    r"\b(?:"
    r"(?:agent|digital|decentrali[sz]ed|self-sovereign|machine|workload|non-human)"
    r"[ -]identit(?:y|ies)|identity (?:verification|management|provider|binding|layer)|"
    r"know your agent|kya|decentrali[sz]ed identifiers?|verifiable credentials?|"
    r"authori[sz]\w*|authenticat\w*|access control|permissions?|privileges?|"
    r"delegation chains?|delegated (?:authority|access|credentials?|permissions?)|"
    r"(?:authority|permission|access|credential) delegation|delegation of (?:authority|access)|"
    r"confused deputy|mandates?|least privilege|capabilit(?:y|ies) tokens?|"
    r"payments?|x402|stablecoins?|wallets?|micropayments?|settlement"
    r")\b"
)
_DID = re.compile(r"\bDIDs?\b")  # case-sensitive: "did" is an English verb

# "agent" without AI (ops NEWS-SCOUT-2, Lars 06.12.2026). Google News answers
# "agent identity" and "agent registry" with police, intelligence, property and
# insurance agents as well: on 06.12. "Mistaken ICE Agent identity leads to
# gunfire" stood under Research, on 23.11. "Land Registry plea to agents"
# (Estate Agent Today) and on 05.12. "Taiwan mulls foreign agent registry"
# under Competitors. An item is dropped in every section if it names a non-AI
# agent and no AI agent, or if it says "agent" and nothing about AI at all.
# "Know Your Agent" counts as AI context: provider headlines often name only
# the product ("Vouched Adds Know Your Agent Detection to FICO Marketplace").
_NON_AI_AGENT = re.compile(
    r"\b(?:foreign|ice|fbi|federal|border patrol|secret service|dea|cia|"
    r"immigration|customs|undercover|secret|double|special|"
    r"real[- ]estate|estate|letting|property|insurance|travel|talent|sports|"
    r"free|literary|booking|shipping|"
    r"nerve|chemical|cleaning|bleaching|reducing|oxidi[sz]ing|blistering)"
    r"[- ]agents?\b"
    r"|\bagent orange\b"
    r"|\b(?:immobilien|versicherungs|reise)(?:agent|agenten|makler)\w*"
)
_AI_AGENT = re.compile(
    r"\b(?:ai|a\.i\.|llm|genai|autonomous|software|coding|chatbot|"
    r"ai-powered|machine)[- ]agents?\b"
    r"|\bagentic\b|\bmulti-agent\b|\bagentforce\b"
)
_AI_CONTEXT = re.compile(
    r"\b(?:ai|a\.i\.|artificial intelligence|llms?|genai|generative ai|"
    r"machine learning|chatbots?|agentic|multi-agent|agentforce|mcp|a2a|x402|"
    r"model context protocol|language models?|know[- ]your[- ]agent|erc-8004|"
    r"openai|anthropic|claude|gpt|gemini|copilot)\b"
    r"|\bagent[- ](?:identity|identities|memory|registry|economy|payments?|"
    r"protocol|skills|framework|platform|trust|authori[sz]ation|wallets?|"
    r"commerce|security|governance|harness|control|environments?|ids?)\b"
)
# "no AI", "without AI": a negated AI term is no AI context (CLAUDE.md, "Eine
# Verneinung ist keine Bejahung"). Removed before _AI_CONTEXT is searched.
_NEGATED_AI = re.compile(
    r"\b(?:no|not|without|never|zero|non)[- ]+(?:an?[- ]+|the[- ]+)?"
    r"(?:ai|a\.i\.|artificial intelligence|llms?|genai|machine learning|chatbots?)\b"
)
_AGENT_WORD = re.compile(r"\bagents?\b")

_STOPWORDS = {
    "with", "from", "that", "this", "into", "over", "about", "after", "their",
    "what", "when", "will", "have", "says", "said", "news", "update", "launch",
    "launches", "new",
}


def normalise_source(name: str) -> str:
    name = (name or "").strip().lower()
    name = re.sub(r"^https?://", "", name)
    name = re.sub(r"^www\.", "", name)
    return name.split("/")[0].strip()


def source_of(item: dict) -> str:
    """Publisher of an item: the <source> element Google News sends, else the
    host of the link (HN, TechCrunch, arXiv feeds)."""
    return normalise_source(item.get("source") or item.get("link", ""))


def _matches(source: str, names: set[str]) -> bool:
    return any(source == n or source.startswith(n + ".") for n in names)


def is_no_editorial(item: dict) -> bool:
    return _matches(source_of(item), NO_EDITORIAL_SOURCES)


def is_secondary(item: dict) -> bool:
    return _matches(source_of(item), SECONDARY_SOURCES)


def headline(item: dict) -> str:
    """Title without the " - Publisher" suffix Google News appends."""
    title = strip_html(item.get("title", ""))
    src = (item.get("source") or "").strip().lower()
    if src and " - " in title and title.rsplit(" - ", 1)[1].strip().lower() == src:
        return title.rsplit(" - ", 1)[0].strip()
    return title


def regulation_relevant(item: dict) -> bool:
    """True if the headline is about regulating agents or AI: it names AI or
    agents and a regulatory term. The summary is not read; Google News repeats
    the title there, and feed summaries mention "AI" in passing."""
    text = headline(item).lower()
    return bool(_AI_TERMS.search(text)) and bool(_REGULATION_TERMS.search(text))


def is_imda_story(item: dict) -> bool:
    """An IMDA page that is no regulation item: customer stories and
    accreditation notes published by IMDA itself or reported about it."""
    if regulation_relevant(item):
        return False
    return source_of(item) in {"imda", "imda.gov.sg"} or "imda" in headline(item).lower()


def _research_text(item: dict) -> str:
    """Headline plus abstract, without the arXiv "Announce Type" preamble."""
    summary = strip_html(item.get("summary", ""))
    summary = re.sub(r"^arXiv:\S+\s+Announce Type:\s*\S+\s*Abstract:\s*", "", summary)
    return f"{headline(item)} {summary}"


def research_relevant(item: dict) -> bool:
    """True if the item is about agents and about identity, authorization or
    payments."""
    text = _research_text(item)
    low = text.lower()
    if not _RESEARCH_AGENT_TERMS.search(low):
        return False
    return bool(_RESEARCH_TOPIC_TERMS.search(low)) or bool(_DID.search(text))


def _agent_text(item: dict) -> str:
    """Headline plus summary, lowercase, negated AI terms removed."""
    text = f"{headline(item)} {strip_html(item.get('summary', ''))}".lower()
    return _NEGATED_AI.sub(" ", text)


def non_ai_agent(item: dict, bare_agent: bool = True) -> bool:
    """True if the item is about agents of another kind: it names a non-AI agent
    and no AI agent, or it says "agent" and nothing about AI. arXiv items count
    as AI context, the feeds are cs.AI and cs.CR.

    bare_agent=False skips the second test. Deals and DACH use it: their own
    filter already demands a field or AI term, and "to Track Agent
    Credentials" (Palo Alto/Clutch, 18.12.2026) or "KI-Agenten" carry no
    English AI word."""
    text = _agent_text(item)
    if _NON_AI_AGENT.search(text) and not _AI_AGENT.search(text):
        return True
    if not bare_agent:
        return False
    if not _AGENT_WORD.search(text):
        return False
    if _matches(source_of(item), {"arxiv.org"}):
        return False
    return not (_AI_CONTEXT.search(text) or _AI_AGENT.search(text))


# "Competitors" (ops NEWS-SCOUT-2, Lars 06.12.2026) carries only providers of
# Know Your Agent and agent trust. The digests of 22.11.-05.12. carried
# regulators (MAS "proposes Know-Your-Agent rules", Binance "publishes a
# framework"), opinion pieces ("Know your agent or you will pay the price",
# Corporate Compliance Insights), a marketing survey that borrowed the phrase
# (Typeface), and an A2A essay (Communications of the ACM). Kept is a headline
# in which a company does something with KYA or agent trust: a named provider,
# or a launch verb, with no regulator in the headline.
COMPETITORS_TOPIC = "Competitors"
# Providers seen in the digests with a KYA or agent-trust product. A named
# provider is kept without a KYA term in the headline ("AstraSync raises ...").
KYA_PROVIDERS = (
    "astrasync", "vouched", "seon", "oscilar", "shufti", "lexisnexis risk",
    "incode", "okta", "threatfabric", "zetrix", "aws agent registry",
)
_KYA_PROVIDER = re.compile(r"\b(?:" + "|".join(re.escape(p) for p in KYA_PROVIDERS) + r")\b")
_KYA_TERMS = re.compile(
    r"\bknow[- ]your[- ]agent\b|\bagent (?:trust|identity|verification|"
    r"authentication|authori[sz]ation|registry|reputation)\b|"
    r"\btrusted (?:ai )?agents?\b|\bagent trust\b"
)
_KYA_ABBR = re.compile(r"\bKYA\b")  # case-sensitive, "kya" is no word
_PROVIDER_VERBS = re.compile(
    r"\b(?:launch(?:es|ed)?|adds?|added|expands?|introduces?|unveils?|"
    r"releases?|rolls? out|brings?|features?|moves?|partners?|integrates?|"
    r"debuts?|offers?|announces?|ships?|raises?|acquires?|gives?|automates?)\b"
)
_REGULATOR = re.compile(
    r"\b(?:mas|sec|cftc|hkma|fca|finma|esma|eba|central bank|regulators?|ministry|"
    r"government|parliament|congress|senate|commission|lawmakers?|"
    r"rules?|bill|law|laws|framework|guidelines?|sandbox|proposes?|plans?)\b"
)


def competitors_relevant(item: dict) -> bool:
    """True if the headline is about a provider of KYA or agent trust, or
    names a vendor from the watch list (large platforms only together with
    AI-agent context)."""
    head = headline(item)
    low = head.lower()
    if _KYA_PROVIDER.search(low):
        return True
    group = vendor_group(head)
    if group is not None:
        if group["alone"]:
            return True
        if _has_ai_agent_context(low):
            return True
    if not (_KYA_TERMS.search(low) or _KYA_ABBR.search(head)):
        return False
    return bool(_PROVIDER_VERBS.search(low)) and not _REGULATOR.search(low)


# ── Watch list matching (ops NEWS-SCOUT-BREITE-1220) ─────────────────────────

_WL_CACHE: dict = {}


def watchlist() -> dict:
    """The watch list with compiled patterns, loaded once per process."""
    if "data" not in _WL_CACHE:
        data = load_watchlist()
        groups = []
        for name, spec in data["vendors"].items():
            groups.append({
                "name": name, "field": spec["field"], "alone": spec["alone"],
                "re": _phrase_re(spec["names"]),
            })
        topics = [(field, _phrase_re(phrases)) for field, phrases in data["deal_topics"].items()]
        _WL_CACHE["github"] = github.load_config()
        _WL_CACHE["data"] = data
        _WL_CACHE["groups"] = groups
        _WL_CACHE["topics"] = topics
    return _WL_CACHE


def reset_watchlist() -> None:
    _WL_CACHE.clear()


def _phrase_re(phrases: list[str]) -> re.Pattern:
    alts = sorted((re.escape(str(p).strip()) for p in phrases if str(p).strip()),
                  key=len, reverse=True)
    return re.compile(r"(?<![\w-])(?:" + "|".join(alts) + r")(?![\w-])", re.IGNORECASE)


def vendor_group(text: str) -> dict | None:
    """The first watch-list group whose vendor the text names, else None."""
    for group in watchlist()["groups"]:
        if group["re"].search(text):
            return group
    return None


def vendor_name(text: str) -> str | None:
    for group in watchlist()["groups"]:
        m = group["re"].search(text)
        if m:
            return m.group(0)
    return None


def _has_ai_agent_context(low: str) -> bool:
    low = _NEGATED_AI.sub(" ", low)
    return bool(_AI_CONTEXT.search(low) or _AI_AGENT.search(low) or _AGENT_WORD.search(low))


# ── Deals (ops NEWS-SCOUT-BREITE-1220, Lars 20.12.2026) ──────────────────────
#
# Acquisitions and funding rounds in five fields: non-human identities, IAM,
# agent security, agent payments and agentic commerce, evidence and audit. The
# headline must carry a deal word and either a deal-topic phrase or a vendor
# from the watch list (a large platform only with a topic phrase). Before the
# search, negated deal words are removed ("denies plans to acquire", "no
# funding"), per CLAUDE.md "Eine Verneinung ist keine Bejahung".
DEALS_TOPIC = "Deals"
DACH_TOPIC = "DACH"
GITHUB_TOPIC = "GitHub"
SERVICES_TOPIC = "Services"
OWN_FILTER_TOPICS = (DEALS_TOPIC, DACH_TOPIC)

_ACQ_WORDS = (
    r"acquir\w*|acquisition|takeover|buys?|bought|to buy|merger|merges?|snaps? up|"
    r"übernimmt|übernahme|übernommen|übernehmen|kauft|gekauft|zukauf"
)
_FUND_WORDS = (
    r"raises?|raised|raising|funding|financing|series [a-f]|seed round|pre-seed|"
    r"growth investment|strategic investment|investment from|invests? in|valuation|led by|"
    r"growth round|funding round|"
    r"finanzierungsrunde|finanzierung|sammelt|investiert|investition|beteiligung|serie [a-f]"
)
_ACQ = re.compile(r"\b(?:" + _ACQ_WORDS + r")\b")
_FUND = re.compile(r"\b(?:" + _FUND_WORDS + r")\b")
_NEGATED_DEAL = re.compile(
    r"\b(?:no|not|never|without|den(?:y|ies|ied)|rules? out|ruled out|kein\w*|nicht|dementiert)"
    r"\b(?:\W+\w+){0,3}?\W+(?:" + _ACQ_WORDS + "|" + _FUND_WORDS + r")\b"
)
_MONEY = re.compile(
    r"(?:US\s?)?\$\s?\d+(?:[.,]\d+)?\s?(?:billion|million|bn|mn|[bmk])?\b"
    r"|€\s?\d+(?:[.,]\d+)?\s?(?:billion|million|bn|mn|[bmk]|mio\.?|mrd\.?)?"
    r"|\b(?:chf|eur|usd)\s?\d+(?:[.,]\d+)?\s?(?:billion|million|bn|mn|mio\.?|mrd\.?|millionen|milliarden)?"
    r"|\b\d+(?:[.,]\d+)?\s?(?:mio\.?|millionen|mrd\.?|milliarden)\s?(?:euro|franken|chf|eur|dollar|usd)",
    re.IGNORECASE,
)
_VALUATION_AFTER = re.compile(r"^\s*(?:\w+\s+)?(?:valuation|bewertung)\b", re.IGNORECASE)
_LED_BY = re.compile(r"\bled by ([A-Z][\w&.'’-]*(?:\s+[A-Z][\w&.'’-]*){0,4})")
_ACQ_PATTERNS = [
    re.compile(r"^(?P<buyer>.+?)\s+(?:to acquire|acquires|acquired|has acquired|will acquire|"
               r"(?:has\s+)?agree[sd] to (?:acquire|buy)|(?:is\s+)?set to (?:acquire|buy)|"
               r"completes acquisition of|closes acquisition of|"
               r"buys|to buy|bought|snaps up|übernimmt|kauft)\s+(?P<target>.+)$", re.IGNORECASE),
    re.compile(r"^(?P<buyer>.+?)\s+(?:plans|confirms|completes|closes|announces|eyes|in talks for)"
               r"\s+(?P<target>.+?)\s+(?:acquisition|deal|purchase|buy|übernahme)\b", re.IGNORECASE),
    re.compile(r"^(?P<buyer>.+?)['’]s?\s+(?:acquisition of|purchase of)\s+(?P<target>.+)$",
               re.IGNORECASE),
    re.compile(r"^behind (?P<buyer>.+?)['’]s?\s+(?P<target>.+?)\s+acquisition\b", re.IGNORECASE),
    # "Die geplante Übernahme von RAD Security durch Arctic Wolf soll ...": case
    # matters, the buyer ends at the first word in lower case
    re.compile(r"\b[Üü]bernahme von (?P<target>.+?) durch "
               r"(?P<buyer>[A-ZÄÖÜ][\w&.-]*(?:\s+[A-ZÄÖÜ][\w&.-]*){0,3})"),
]
_FUND_PATTERN = re.compile(
    r"^(?P<target>.+?)\s+(?:raises|raised|secures|secured|lands|closes|nabs|bags|gets|hits|"
    r"receives|received|"
    r"announces|completes|sammelt|erhält|holt)\s+", re.IGNORECASE)
_TARGET_TAIL = re.compile(
    r"\s+(?:for|in|to|amid|as|after|from|with|at|im|für|um|zu|in a|–|-|—)\s+.*$|[,:;(].*$",
    re.IGNORECASE)
_TARGET_DESCRIPTOR = re.compile(
    r"^(?:(?:[\w'’.-]+\s+){0,4}?)(?:startup|start-up|firm|company|provider|specialist|maker|"
    r"vendor|unternehmen|anbieter)\s+", re.IGNORECASE)
# "AI Agent Security Firm": a description without a name. Only words from this
# list count, so "The Browser Company" stays a name.
_UNNAMED_TARGET = re.compile(
    r"^(?:(?:an?|the|its|ai|agents?|agentic|security|identity|cyber|cybersecurity|data|cloud|"
    r"software|access|management|governance|compliance|payments?|non-human|machine|"
    r"israeli|german|swiss|british|french|indian|european|us|uk)\s+)*"
    r"(?:startup|start-up|firm|company|provider|specialist|maker|vendor|unternehmen|anbieter)$",
    re.IGNORECASE)
_PLACE_POSSESSIVE = re.compile(r"^[A-Z][\w-]+['’]s\s+(?=[A-Za-z])")
_BUYER_PREFIX = re.compile(r"^(?:report|exclusive|breaking|update)\s*:\s*", re.IGNORECASE)
_TICKER = re.compile(r"\s*\((?:nasdaq|nyse)?:?\s*[A-Z]{1,5}\)")


def _deal_text(item: dict) -> str:
    return _NEGATED_DEAL.sub(" ", headline(item).lower())


def deal_kind(item: dict) -> str | None:
    """"acquisition", "funding" or None, from the headline without negations."""
    low = _deal_text(item)
    if _ACQ.search(low):
        return "acquisition"
    if _FUND.search(low):
        return "funding"
    return None


def deal_field(item: dict) -> str | None:
    """The watch-list field of a deal: first deal-topic phrase in the headline,
    else the group of a vendor that counts alone. None if neither."""
    head = headline(item)
    wl = watchlist()
    for field, pattern in wl["topics"]:
        if pattern.search(head):
            return field
    group = vendor_group(head)
    if group is not None and group["alone"]:
        return group["name"]
    return None


def deals_relevant(item: dict) -> bool:
    return deal_kind(item) is not None and deal_field(item) is not None


def deal_amount(item: dict) -> str | None:
    """First amount in headline, then summary, skipping valuations."""
    for text in (headline(item), strip_html(item.get("summary", ""))):
        low = text
        if "not disclosed" in low.lower() or "undisclosed" in low.lower():
            return None
        for m in _MONEY.finditer(text):
            if _VALUATION_AFTER.match(text[m.end():]):
                continue
            return m.group(0).strip()
    return None


def _clean_party(text: str) -> str:
    text = _BUYER_PREFIX.sub("", text.strip())
    text = _TICKER.sub("", text)
    return text.strip(" \"'“”‘’")


def _clean_target(text: str) -> str:
    text = _TARGET_TAIL.sub("", text.strip())
    text = _PLACE_POSSESSIVE.sub("", text)
    if _UNNAMED_TARGET.match(text.strip()):
        return ""
    text = _TARGET_DESCRIPTOR.sub("", text)
    return _clean_party(text)


def deal_details(item: dict) -> dict:
    """Buyer or investor, target, amount and source of a deal headline.
    Fields the headline does not carry are None."""
    head = headline(item)
    kind = deal_kind(item)
    buyer = target = None
    if kind == "acquisition":
        for pattern in _ACQ_PATTERNS:
            m = pattern.search(head)
            if m:
                buyer = _clean_party(m.group("buyer"))
                target = _clean_target(m.group("target"))
                break
    elif kind == "funding":
        m = _FUND_PATTERN.search(head)
        if m:
            # "Zero-bypass inline AI security: Aurascape raises": the name
            # follows the colon
            target = _clean_target(m.group("target").rsplit(":", 1)[-1])
        led = _LED_BY.search(head) or _LED_BY.search(strip_html(item.get("summary", "")))
        if led:
            buyer = led.group(1).strip()
    if not buyer:
        buyer = None
    if not target:
        target = None
    return {
        "kind": kind,
        "buyer": buyer,
        "target": target,
        "amount": deal_amount(item),
        "source": (item.get("source") or source_of(item) or None),
        "field": deal_field(item),
    }


def einordnung(details: dict) -> str:
    """One sentence on what the deal means for MolTrust, from the headline's
    facts only, built from the template in the watch list."""
    wl = watchlist()
    groups = {g["name"]: g for g in wl["groups"]}
    field = groups[details["field"]]["field"] if details.get("field") in groups else "dieses Feld"
    template = wl["data"]["einordnung"][details["kind"] or "funding"]
    amount = details.get("amount")
    unnamed = ("ein nicht genanntes Unternehmen" if details["kind"] == "acquisition"
               else "Das Unternehmen")
    return template.format(
        buyer=details.get("buyer") or "Der Käufer",
        target=details.get("target") or unnamed,
        field=field,
        amount=f" ({amount})" if amount else "",
    )


def deal_score(item: dict) -> int:
    """Order within Deals: named vendor, then topic phrase, then amount."""
    head = headline(item)
    score = 0
    if vendor_group(head) is not None:
        score += 10
    if any(p.search(head) for _, p in watchlist()["topics"]):
        score += 5
    if deal_amount(item):
        score += 2
    return score


def deal_key(item: dict) -> str:
    """Story key for collapsing the many reports of one deal: kind plus the
    first word of the parsed target, else of the watch-list vendor the
    headline names. "Clutch Security", "Clutch" and "Behind Palo Alto
    Networks' Clutch Acquisition" give one key. Empty if neither is known."""
    d = deal_details(item)
    if d["kind"] is None:
        return ""
    name = d["target"] or vendor_name(headline(item)) or ""
    name = re.sub(r"[^a-z0-9äöü ]", " ", name.lower())
    first = name.split()[:1]
    return f"{d['kind']}:{first[0]}" if first else ""


# Deals shown on earlier days, so the same deal does not return the next day
# from another outlet (look-back 07.-20.12.2026: F5/Zenity on five days).
DEAL_STORY_FILE = DATA_DIR / "news_deal_stories.json"
DEAL_STORY_DAYS = 14


def load_deal_stories(now: datetime | None = None) -> dict[str, str]:
    """{deal key: ISO date first shown}, entries older than DEAL_STORY_DAYS
    dropped. A missing file is an empty memory; an unreadable one too, but
    the run says so in its log."""
    now = now or datetime.now(timezone.utc)
    if not DEAL_STORY_FILE.exists():
        return {}
    try:
        data = json.loads(DEAL_STORY_FILE.read_text())
    except (json.JSONDecodeError, OSError) as e:
        print(f"  deal memory unreadable ({type(e).__name__}); deals may repeat")
        return {}
    keep = {}
    for key, day in data.items():
        try:
            when = datetime.fromisoformat(day)
        except (TypeError, ValueError):
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if now - when <= timedelta(days=DEAL_STORY_DAYS):
            keep[key] = day
    return keep


def remember_deals(stories: dict[str, str], shown: dict[str, list[dict]],
                   now: datetime | None = None) -> dict[str, str]:
    day = (now or datetime.now(timezone.utc)).date().isoformat()
    for item in shown.get(DEALS_TOPIC, []):
        key = item.get("_story_key")
        if key:
            stories.setdefault(key, day)
    return stories


# ── DACH (ops NEWS-SCOUT-BREITE-1220) ────────────────────────────────────────
#
# German-language Google News (de-CH, de-DE). Kept is a headline with AI or
# agent context and a topic word (identity, security, payments, regulation,
# deals), or a vendor from the watch list that counts alone. Negated AI
# terms ("ohne KI", "keine KI") are removed first.
_DE_AI = re.compile(
    r"\b(?:ki|künstliche[nr]? intelligenz|ki-agent\w*|agentic|agentisch\w*|"
    r"ai|ai-agent\w*|llms?|chatgpt|openai|anthropic|claude|copilot|mcp)\b"
)
_DE_NEGATED_AI = re.compile(
    r"\b(?:ohne|keine?|kein|nicht|no|not|without)[- ]+(?:die[- ]+|der[- ]+)?"
    r"(?:ki|künstliche[nr]? intelligenz|ai)\b"
)
_DE_TOPIC = re.compile(
    r"\b(?:identität\w*|identity|zugriff\w*|zugang\w*|berechtigung\w*|"
    r"sicherheit\w*|security|cyber\w*|angriff\w*|"
    r"zahlung\w*|payments?|bezahl\w*|commerce|"
    r"regulier\w*|compliance|verordnung|ai act|ki-verordnung|haftung|aufsicht|finma|bafin|"
    r"nachweis\w*|audit\w*|vertrauen|trust|"
    r"übernahme|übernimmt|finanzierung\w*|investiert|sammelt)\b"
)


# Agent-specific AI terms. A headline with one of them needs any topic word;
# a headline with only "KI" needs a topic word other than security or cyber.
# The look-back of 07.-20.12.2026 filled DACH with general KI-and-security
# pieces ("14 Sicherheitschecks für mit KI gebaute Apps").
_DE_AGENT_AI = re.compile(
    r"\b(?:ki-agent\w*|ai-agent\w*|agentic|agentisch\w*|autonome[nr]? agent\w*|"
    r"ki agent\w*|ai agents?)\b"
)
_DE_GENERIC_TOPIC = re.compile(r"(?:sicherheit\w*|security|cyber\w*|angriff\w*)")


def dach_relevant(item: dict) -> bool:
    head = headline(item)
    low = _DE_NEGATED_AI.sub(" ", head.lower())
    group = vendor_group(head)
    if group is not None and group["alone"]:
        return True
    topics = {m.group(0) for m in _DE_TOPIC.finditer(low)}
    if not topics:
        return False
    if _DE_AGENT_AI.search(low):
        return True
    if not _DE_AI.search(low):
        return False
    return any(not _DE_GENERIC_TOPIC.fullmatch(t) for t in topics)


def dach_score(item: dict) -> int:
    head = headline(item)
    score = 3
    if vendor_group(head) is not None:
        score += 10
    if re.search(r"\b(?:zürich|zurich|münchen|munich)\b", head.lower()):
        score += 5
    return score


def github_relevant(item: dict) -> bool:
    # the whole title, not headline(): the digest check takes what follows the
    # last " - " for a publisher, and a thread title may carry its topic there
    return github.relevant(strip_html(item.get("title", "")), item.get("link", ""),
                           watchlist()["github"])


def _story_words(item: dict) -> set[str]:
    words = re.findall(r"[a-z0-9]+", headline(item).lower())
    return {w for w in words if len(w) > 3 and w not in _STOPWORDS}


def same_story(a: dict, b: dict) -> bool:
    wa, wb = _story_words(a), _story_words(b)
    if not wa or not wb:
        return False
    shared = wa & wb
    return len(shared) >= 3 and len(shared) >= 0.5 * min(len(wa), len(wb))


def same_headline(a: dict, b: dict) -> bool:
    ha, hb = headline(a).strip().lower(), headline(b).strip().lower()
    return bool(ha) and ha == hb


def mark_unbelegt(results: dict[str, list[dict]], pool: list[dict]) -> None:
    """Set item["_unbelegt"] on secondary-source items that no other source in
    the run corroborates. pool is every item fetched in the run."""
    primaries = [p for p in pool if p.get("link") and not is_secondary(p)
                 and not is_no_editorial(p)]
    for items in results.values():
        for item in items:
            if is_secondary(item):
                item["_unbelegt"] = not any(same_story(item, p) for p in primaries)


def keep_item(item: dict, topic_name: str) -> bool:
    if topic_name == GITHUB_TOPIC:
        # The sources are picked by hand. The rules below are for news: "Travel
        # agent sample" is an AI agent in the AP2 repository.
        return github_relevant(item)
    if topic_name == SERVICES_TOPIC:
        # Filtered and ranked by the weekly run; a product page is the point here.
        return services.relevant(item)
    if is_no_editorial(item):
        return False
    if is_imda_story(item):
        return False
    if non_ai_agent(item, bare_agent=topic_name not in OWN_FILTER_TOPICS):
        return False
    if topic_name == REGULATION_TOPIC and not regulation_relevant(item):
        return False
    if topic_name == RESEARCH_TOPIC and not research_relevant(item):
        return False
    if topic_name == COMPETITORS_TOPIC and not competitors_relevant(item):
        return False
    if topic_name == DEALS_TOPIC and not deals_relevant(item):
        return False
    if topic_name == DACH_TOPIC and not dach_relevant(item):
        return False
    return True


# ── Helpers ─────────────────────────────────────────────────────────────────


CACHE_LIMIT = 500


def _cache_entries() -> list[str]:
    """Hashes of the sent URLs in the order they were sent."""
    if CACHE_FILE.exists():
        try:
            return list(json.loads(CACHE_FILE.read_text()))
        except (json.JSONDecodeError, TypeError):
            return []
    return []


def load_cache() -> set:
    return set(_cache_entries())


def save_cache(urls: set):
    """Append what is new and keep the CACHE_LIMIT entries sent last. Until
    23.12.2026 this kept sorted(urls)[-500:]. The entries are hashes, so a full
    cache dropped a new URL with a small hash at once, and the item came back
    the next day (digests of 21.12. and 22.12.2026)."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    stored = _cache_entries()
    known = set(stored)
    entries = [e for e in stored if e in urls] + sorted(u for u in urls if u not in known)
    CACHE_FILE.write_text(json.dumps(entries[-CACHE_LIMIT:], indent=2))


def save_heartbeat(status: str, detail: str = ""):
    HEARTBEAT_FILE.write_text(json.dumps({
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "status": status,
        "detail": detail,
    }, indent=2))


def url_key(url: str) -> str:
    """Normalize URL for dedup. SHA-256 (MD5 is broken)."""
    return hashlib.sha256(url.strip().lower().encode()).hexdigest()


def parse_date(date_str: str) -> datetime | None:
    """Best-effort parse of RSS date strings."""
    if not date_str:
        return None
    # Strip timezone abbreviations like "EST", "GMT"
    cleaned = re.sub(r'\s+[A-Z]{2,4}$', '', date_str.strip())
    for fmt in (
        "%a, %d %b %Y %H:%M:%S %z",
        "%a, %d %b %Y %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
    ):
        try:
            dt = datetime.strptime(cleaned, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError:
            continue
    return None


# ── Feed fetching ───────────────────────────────────────────────────────────


# Fetches that returned nothing because of an error, per run. Goes into the
# heartbeat detail: with 45 searches a run, Google News answers some with 429
# (look-back of 20.12.2026), and a digest built from half the searches must
# say so instead of reading as a quiet day.
FETCH_ERRORS: list[str] = []
# The live runs of 21.12. and 22.12.2026 still lost 5 and 2 searches with one
# retry after 8 seconds.
RETRY_429_SECONDS = (8.0, 30.0)


def fetch_rss(url: str, timeout: float = 15.0) -> list[dict]:
    """Fetch and parse an RSS/Atom feed. Returns list of {title, link, published, summary}.
    A 429 is retried after each of the RETRY_429_SECONDS."""
    try:
        resp = httpx.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout, follow_redirects=True)
        for wait in RETRY_429_SECONDS:
            if resp.status_code != 429:
                break
            time.sleep(wait)
            resp = httpx.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout,
                             follow_redirects=True)
        if resp.status_code != 200:
            print(f"  RSS {resp.status_code}: {url}")
            FETCH_ERRORS.append(f"{resp.status_code}")
            return []
    except httpx.HTTPError as e:
        print(f"  RSS error: {url} — {e}")
        FETCH_ERRORS.append(type(e).__name__)
        return []

    items = []
    try:
        root = ET.fromstring(resp.text)
    except ET.ParseError:
        print(f"  RSS parse error: {url}")
        FETCH_ERRORS.append("parse")
        return []

    # Handle RSS 2.0
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = item.findtext("pubDate") or item.findtext("dc:date") or ""
        desc = (item.findtext("description") or "").strip()
        source = (item.findtext("source") or "").strip()
        items.append({"title": title, "link": link, "published": pub, "summary": desc,
                      "source": source})

    # Handle Atom
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    for entry in root.findall(".//atom:entry", ns):
        title = (entry.findtext("atom:title", namespaces=ns) or "").strip()
        link_el = entry.find("atom:link[@rel='alternate']", ns) or entry.find("atom:link", ns)
        link = link_el.get("href", "") if link_el is not None else ""
        pub = entry.findtext("atom:published", namespaces=ns) or entry.findtext("atom:updated", namespaces=ns) or ""
        desc = (entry.findtext("atom:summary", namespaces=ns) or "").strip()
        items.append({"title": title, "link": link, "published": pub, "summary": desc})

    return items


def google_news_url(keyword: str, locale: str = "en-US") -> str:
    """Google News RSS search URL. locale is "<hl>-<gl>": en-US, de-CH, de-DE."""
    hl, gl = locale.split("-", 1)
    return (f"https://news.google.com/rss/search?q={quote_plus(keyword)}"
            f"&hl={hl}&gl={gl}&ceid={gl}:{hl}")


def fetch_google_news(keyword: str, locale: str = "en-US") -> list[dict]:
    """Fetch Google News RSS for a keyword."""
    return fetch_rss(google_news_url(keyword, locale))


def topic_sources(topic: dict) -> tuple[list[str], list[tuple[str, str]]]:
    """(feeds, [(query, locale)]) of a topic, the watch-list parts included."""
    name = topic["name"]
    feeds = list(topic["feeds"])
    queries = [(kw, "en-US") for kw in topic["keywords"]]
    if name in (COMPETITORS_TOPIC, DEALS_TOPIC, DACH_TOPIC):
        data = watchlist()["data"]
        if name == COMPETITORS_TOPIC:
            queries += [(q, "en-US") for q in data["competitor_queries"]]
        elif name == DEALS_TOPIC:
            feeds += list(data["deal_feeds"])
            queries += [(q["q"], q.get("locale", "en-US")) for q in data["deal_queries"]]
        else:
            queries += [(q["q"], q.get("locale", "de-CH")) for q in data["dach_queries"]]
    return feeds, queries


def topic_keywords(topic: dict) -> list[str]:
    """Keywords the score reads: the topic's own plus, for Competitors, the
    watch-list searches."""
    if topic["name"] == COMPETITORS_TOPIC:
        return list(topic["keywords"]) + list(watchlist()["data"]["competitor_queries"])
    return list(topic["keywords"])


def topic_limit(topic_name: str) -> int:
    limits = watchlist()["data"]["limits"]
    return int(limits.get(topic_name, limits.get("default", MAX_ITEMS)))


def item_score(item: dict, topic: dict) -> int:
    if topic["name"] == DEALS_TOPIC:
        return deal_score(item) if deals_relevant(item) else 0
    if topic["name"] == DACH_TOPIC:
        return dach_score(item) if dach_relevant(item) else 0
    if topic["name"] == GITHUB_TOPIC:
        return github.score(item, watchlist()["github"]) if github_relevant(item) else 0
    if topic["name"] == SERVICES_TOPIC:
        return 10  # equal, so the order of the list stays
    return score_item(item, topic_keywords(topic))


def collapse_stories(items: list[dict], topic_name: str) -> list[dict]:
    """One line per story in Deals, DACH and Competitors: a deal reported by
    six outlets shows once, with the count of the others. In the other sections
    only the same headline twice is one line. Items arrive sorted by score."""
    by_story = topic_name in OWN_FILTER_TOPICS + (COMPETITORS_TOPIC,)
    kept: list[dict] = []
    for item in items:
        key = deal_key(item) if topic_name == DEALS_TOPIC else ""
        twin = None
        for k in kept:
            if (key and key == k.get("_story_key")) or (
                    same_story(item, k) if by_story else same_headline(item, k)):
                twin = k
                break
        if twin is not None:
            twin["_more"] = twin.get("_more", 0) + 1
            twin.setdefault("_twins", []).append(item)
            continue
        item["_story_key"] = key
        kept.append(item)
    return kept


# ── Scoring ─────────────────────────────────────────────────────────────────


def score_item(item: dict, keywords: list[str]) -> int:
    """Score an item's relevance. Higher = more relevant."""
    text = f"{item.get('title', '')} {item.get('summary', '')}".lower()
    score = 0
    for kw in keywords:
        kw_lower = kw.lower()
        if kw_lower in text:
            # Exact phrase match in title = high
            if kw_lower in item.get("title", "").lower():
                score += 10
            else:
                score += 5
        else:
            # Partial: check if all words present
            words = kw_lower.split()
            if len(words) > 1 and all(w in text for w in words):
                score += 3
    return score


def strip_html(text: str) -> str:
    """Remove HTML tags from string."""
    return re.sub(r'<[^>]+>', '', text).strip()


def truncate(text: str, length: int = 100) -> str:
    text = strip_html(text).replace('\n', ' ').strip()
    if len(text) <= length:
        return text
    return text[:length].rsplit(' ', 1)[0] + "…"


# ── Main logic ──────────────────────────────────────────────────────────────


def fetch_topic(topic: dict) -> list[dict]:
    """Every item the topic's feeds and Google News searches return."""
    if topic["name"] == GITHUB_TOPIC:
        since = datetime.now(timezone.utc) - timedelta(hours=LOOKBACK_HOURS)
        items, errors = github.fetch(watchlist()["github"], gh.token(), since, USER_AGENT)
        FETCH_ERRORS.extend(errors)
        return items
    if topic["name"] == SERVICES_TOPIC:
        items, errors = services.fetch(gh.token(), datetime.now(timezone.utc), USER_AGENT)
        FETCH_ERRORS.extend(errors)
        return items
    feeds, queries = topic_sources(topic)
    items = []
    for feed_url in feeds:
        print(f"  Fetching {feed_url[:60]}...")
        items.extend(fetch_rss(feed_url))
        time.sleep(1)
    for kw, locale in queries:
        print(f"  Google News [{locale}]: {kw}")
        items.extend(fetch_google_news(kw, locale))
        time.sleep(1.5)  # be gentle
    return items


def select_items(topic: dict, feed_items: list[dict], *, cutoff: datetime,
                 sent: set, seen_urls: set, upto: datetime | None = None,
                 deal_keys: set | None = None) -> tuple[list[dict], int]:
    """Filter, score and sort one topic's items. Returns (items, dropped).
    seen_urls is updated, so an item shows in the first topic that keeps it.
    deal_keys holds the stories Deals kept; a later section skips other
    reports of the same deal. upto (for the look-back run) drops items
    published after the run time."""
    topic_items = []
    dropped = 0
    deal_keys = deal_keys if deal_keys is not None else set()
    for item in feed_items:
        link = item.get("link", "").strip()
        if not link:
            continue
        uk = url_key(link)
        if uk in seen_urls or uk in sent:
            continue
        pub_dt = parse_date(item.get("published", ""))
        if pub_dt and pub_dt < cutoff:
            continue
        if upto is not None and pub_dt and pub_dt > upto:
            continue
        score = item_score(item, topic)
        if score < 3:
            continue
        if not keep_item(item, topic["name"]):
            dropped += 1
            continue
        if deal_keys and deals_relevant(item) and deal_key(item) in deal_keys:
            # a deal reported on an earlier day, or already in Deals today
            seen_urls.add(uk)
            continue
        seen_urls.add(uk)
        item = dict(item)
        item["_score"] = score
        item["_topic"] = topic["name"]
        topic_items.append(item)
    topic_items.sort(key=lambda x: x["_score"], reverse=True)
    if topic["name"] == GITHUB_TOPIC:
        topic_items = github.order(topic_items, watchlist()["github"])
    kept = collapse_stories(topic_items, topic["name"])
    if topic["name"] == DEALS_TOPIC:
        deal_keys.update(k for k in (i.get("_story_key") for i in kept) if k)
    return kept, dropped


def scan_all() -> dict[str, list[dict]]:
    """Scan all topics. Returns {topic_name: [scored items]}."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=LOOKBACK_HOURS)
    sent = load_cache()
    seen_urls: set = set()  # dedup within run
    deal_keys: set = set(load_deal_stories())  # deals already reported
    FETCH_ERRORS.clear()
    results = {}
    pool = []  # every item fetched, for the corroboration check

    for topic in TOPICS:
        print(f"\n{'='*40}\n{topic['emoji']} {topic['name']}")
        feed_items = fetch_topic(topic)
        print(f"  Raw items: {len(feed_items)}")
        pool.extend(feed_items)
        topic_items, dropped = select_items(topic, feed_items, cutoff=cutoff,
                                            sent=sent, seen_urls=seen_urls,
                                            deal_keys=deal_keys)
        print(f"  Matched: {len(topic_items)} (filtered out: {dropped})")
        if topic_items:
            results[topic["name"]] = topic_items

    mark_unbelegt(results, pool)
    return results


def shown_items(results: dict[str, list[dict]]) -> dict[str, list[dict]]:
    """What the digest shows: each section up to its own limit."""
    return {name: items[:topic_limit(name)] for name, items in results.items()}


def _deal_lines(item: dict) -> list[str]:
    d = deal_details(item)
    who = "Käufer" if d["kind"] == "acquisition" else "Investor"
    facts = (f"  {who}: {d['buyer'] or 'nicht genannt'} · Ziel: {d['target'] or 'nicht erkannt'}"
             f" · Betrag: {d['amount'] or 'nicht genannt'} · Quelle: {d['source'] or 'unbekannt'}")
    if item.get("_more"):
        facts += f" (+{item['_more']} weitere)"
    return [facts, f"  <i>Einordnung:</i> {einordnung(d)}"]


def format_telegram(results: dict[str, list[dict]]) -> str:
    """Format results as one Telegram message; split_message cuts it into
    parts for sending. Sections stay separate, each with its own limit."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    lines = [f"📡 <b>MolTrust News Scout — {today}</b>", ""]

    shown = shown_items(results)
    total = sum(len(v) for v in shown.values())
    if total < 3:
        lines.append("Quiet day — fewer than 3 relevant items found.")
        if results:
            lines.append("")

    topic_map = {t["name"]: t["emoji"] for t in TOPICS}
    for topic_name, items in shown.items():
        if not items:
            continue
        emoji = topic_map.get(topic_name, "📌")
        lines.append(f"{emoji} <b>{topic_name}</b>")
        for item in items:
            title = html_escape(strip_html(item.get("title", "Untitled"))[:120])
            link = html_escape(item.get("link", ""))
            mark = " <i>[unbelegt: nur Sekundärquelle]</i>" if item.get("_unbelegt") else ""
            lines.append(f"• <a href=\"{link}\">{title}</a>{mark}")
            if topic_name == DEALS_TOPIC:
                lines.extend(html_escape_lines(_deal_lines(item)))
                continue
            if topic_name == SERVICES_TOPIC:
                lines.extend(html_escape_lines(services.lines(item)))
                continue
            summary = html_escape(truncate(item.get("summary", ""), 90))
            if summary:
                lines.append(f"  {summary}")
            if item.get("_more"):
                lines.append(f"  (+{item['_more']} weitere Quellen)")
        lines.append("")

    if total == 0:
        lines.append("No relevant items in the last 48h.")
    # A GitHub list that is not read would look like a quiet day on GitHub.
    unread = [e.split(":", 2) for e in FETCH_ERRORS if e.startswith("github:")]
    if unread:
        reasons = ", ".join(sorted({reason for _, _, reason in unread}))
        lines.append(html_escape(f"GitHub: {len(unread)} Quellen nicht vollständig gelesen "
                                 f"({reasons})"))
    missed = services.notice(FETCH_ERRORS)
    if missed:
        lines.append(html_escape(missed))

    return "\n".join(lines)


def html_escape(text: str) -> str:
    """Escape &, < and > for Telegram HTML. Feed titles carry them raw
    ("AT&T", "<5% ARR"), and one stray "<" makes Telegram reject the whole
    message."""
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def html_escape_lines(lines: list[str]) -> list[str]:
    """Escape the deal facts but keep the <i> label of the Einordnung."""
    out = []
    for line in lines:
        label = "  <i>Einordnung:</i> "
        if line.startswith(label):
            out.append(label + html_escape(line[len(label):]))
        else:
            out.append(html_escape(line))
    return out


_SECTION_LINE = re.compile(r"^\S+ <b>[^<]+</b>\s*$")


def split_message(msg: str, limit: int = TELEGRAM_PART_LIMIT) -> list[str]:
    """Cut the digest into parts below `limit` characters, at item
    boundaries. A section heading never ends a part; a part after the first
    repeats the digest title with its number, and a cut section repeats its
    heading. Every part stays below the limit, the numbering included."""
    lines = msg.split("\n")
    title = lines[0]
    blocks: list[list[str]] = []  # heading block or item block
    for line in lines[1:]:
        if _SECTION_LINE.match(line) or line.startswith("• ") or not blocks:
            blocks.append([line])
        else:
            blocks[-1].append(line)
    budget = limit - len(title) - len(" (99/99)") - 1
    parts: list[list[str]] = []
    cur: list[str] = []
    size = 0
    heading = None
    for block in blocks:
        text = "\n".join(block)
        if _SECTION_LINE.match(block[0]):
            heading = block[0]
        need = len(text) + 1
        if cur and size + need > budget:
            # move a trailing heading into the next part
            carry: list[str] = []
            while cur and (not cur[-1].strip() or _SECTION_LINE.match(cur[-1])):
                carry.insert(0, cur.pop())
            parts.append(cur)
            cur = [x for x in carry if x.strip()]
            if heading and not any(_SECTION_LINE.match(x) for x in cur) \
                    and not _SECTION_LINE.match(block[0]):
                cur = [heading + " (Forts.)"]
            size = sum(len(x) + 1 for x in cur)
        cur.extend(block)
        size += need
    if cur:
        parts.append(cur)
    if len(parts) <= 1:
        return [msg]
    n = len(parts)
    out = []
    for i, part in enumerate(parts, 1):
        head = title if i == 1 else title.replace("</b>", f" ({i}/{n})</b>", 1)
        body = "\n".join(part).strip("\n")
        out.append(f"{head}\n\n{body}" if i > 1 else f"{head}\n{body}")
    return out


def send_telegram(message: str, *, channel: str = notify.WORKLOG, art: str) -> bool:
    # Through app/notify.py since ops NOTIFY-2 (27.10.2026): gate, throttle and
    # the send log apply here too. Until then this posted to Telegram itself.
    if notify.send_telegram(message, channel=channel, parse_mode="HTML", art=art):
        return True
    print(f"  Telegram not sent ({notify.letzter_grund() or 'failed'}); message was:")
    print(message)
    return False


def main():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    test_mode = "--test" in sys.argv

    print(f"News Scout {'[TEST]' if test_mode else '[LIVE]'} — {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")

    try:
        results = scan_all()
        msg = format_telegram(results)

        print("\n" + "=" * 40)
        print(msg)
        print("=" * 40)

        total = sum(len(v) for v in results.values())
        print(f"\nTotal items: {total}")

        parts = split_message(msg)
        print(f"Telegram parts: {len(parts)} ({', '.join(str(len(p)) for p in parts)} chars)")

        if test_mode:
            print("\n[TEST] Telegram message NOT sent. Use without --test to send.")
        else:
            failed = 0
            for part in parts:
                if not send_telegram(part, art="scout-bericht"):
                    failed += 1
            if failed:
                print(f"Telegram send failed ({failed}/{len(parts)} parts).")
            else:
                print("Telegram digest sent.")

            # Update cache with the URLs the digest showed, twins included
            sent = load_cache()
            for items in shown_items(results).values():
                for item in items:
                    for shown in [item] + item.get("_twins", []):
                        sent.add(url_key(shown.get("link", "")))
            save_cache(sent)
            stories = remember_deals(load_deal_stories(), shown_items(results))
            DEAL_STORY_FILE.write_text(json.dumps(stories, indent=1, sort_keys=True))

        shown_total = sum(len(v) for v in shown_items(results).values())
        detail = f"{shown_total} items shown, {total} matched"
        if FETCH_ERRORS:
            detail += f", {len(FETCH_ERRORS)} fetches failed"
        save_heartbeat("ok", detail)

    except Exception as e:
        save_heartbeat("error", str(e)[:200])
        raise


if __name__ == "__main__":
    main()
