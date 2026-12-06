"""MolTrust News Scout — Daily RSS/news scan for MolTrust-relevant developments."""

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

from app import notify

notify.silence_http_request_logs()

# ── Config ──────────────────────────────────────────────────────────────────

DATA_DIR = Path(os.path.expanduser("~/moltstack/data"))
LOG_DIR = Path(os.path.expanduser("~/moltstack/logs"))
CACHE_FILE = DATA_DIR / "news_sent_urls.json"
HEARTBEAT_FILE = DATA_DIR / "news_scout_heartbeat.json"


USER_AGENT = "MolTrust-NewsScout/1.0"
MAX_ITEMS = 12
LOOKBACK_HOURS = 48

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
        "feeds": [],  # Google News only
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

NO_EDITORIAL_SOURCES = {"howl.link"}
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


def non_ai_agent(item: dict) -> bool:
    """True if the item is about agents of another kind: it names a non-AI agent
    and no AI agent, or it says "agent" and nothing about AI. arXiv items count
    as AI context, the feeds are cs.AI and cs.CR."""
    text = _agent_text(item)
    if _NON_AI_AGENT.search(text) and not _AI_AGENT.search(text):
        return True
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
    """True if the headline is about a provider of KYA or agent trust."""
    head = headline(item)
    low = head.lower()
    if _KYA_PROVIDER.search(low):
        return True
    if not (_KYA_TERMS.search(low) or _KYA_ABBR.search(head)):
        return False
    return bool(_PROVIDER_VERBS.search(low)) and not _REGULATOR.search(low)


def _story_words(item: dict) -> set[str]:
    words = re.findall(r"[a-z0-9]+", headline(item).lower())
    return {w for w in words if len(w) > 3 and w not in _STOPWORDS}


def same_story(a: dict, b: dict) -> bool:
    wa, wb = _story_words(a), _story_words(b)
    if not wa or not wb:
        return False
    shared = wa & wb
    return len(shared) >= 3 and len(shared) >= 0.5 * min(len(wa), len(wb))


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
    if is_no_editorial(item):
        return False
    if is_imda_story(item):
        return False
    if non_ai_agent(item):
        return False
    if topic_name == REGULATION_TOPIC and not regulation_relevant(item):
        return False
    if topic_name == RESEARCH_TOPIC and not research_relevant(item):
        return False
    if topic_name == COMPETITORS_TOPIC and not competitors_relevant(item):
        return False
    return True


# ── Helpers ─────────────────────────────────────────────────────────────────


def load_cache() -> set:
    if CACHE_FILE.exists():
        try:
            return set(json.loads(CACHE_FILE.read_text()))
        except (json.JSONDecodeError, TypeError):
            return set()
    return set()


def save_cache(urls: set):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # Keep last 500 URLs to avoid unbounded growth
    trimmed = sorted(urls)[-500:]
    CACHE_FILE.write_text(json.dumps(trimmed, indent=2))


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


def fetch_rss(url: str, timeout: float = 15.0) -> list[dict]:
    """Fetch and parse an RSS/Atom feed. Returns list of {title, link, published, summary}."""
    try:
        resp = httpx.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout, follow_redirects=True)
        if resp.status_code != 200:
            print(f"  RSS {resp.status_code}: {url}")
            return []
    except httpx.HTTPError as e:
        print(f"  RSS error: {url} — {e}")
        return []

    items = []
    try:
        root = ET.fromstring(resp.text)
    except ET.ParseError:
        print(f"  RSS parse error: {url}")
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


def fetch_google_news(keyword: str) -> list[dict]:
    """Fetch Google News RSS for a keyword."""
    url = f"https://news.google.com/rss/search?q={quote_plus(keyword)}&hl=en&gl=US&ceid=US:en"
    return fetch_rss(url)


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


def scan_all() -> dict[str, list[dict]]:
    """Scan all topics. Returns {topic_name: [scored items]}."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=LOOKBACK_HOURS)
    sent = load_cache()
    seen_urls = set()  # dedup within run
    results = {}
    pool = []  # every item fetched, for the corroboration check

    for topic in TOPICS:
        topic_items = []
        print(f"\n{'='*40}\n{topic['emoji']} {topic['name']}")

        # Fetch configured RSS feeds
        feed_items = []
        for feed_url in topic["feeds"]:
            print(f"  Fetching {feed_url[:60]}...")
            feed_items.extend(fetch_rss(feed_url))
            time.sleep(1)

        # Fetch Google News for each keyword
        for kw in topic["keywords"]:
            print(f"  Google News: {kw}")
            feed_items.extend(fetch_google_news(kw))
            time.sleep(1.5)  # be gentle

        print(f"  Raw items: {len(feed_items)}")
        pool.extend(feed_items)
        dropped = 0

        # Filter + score
        for item in feed_items:
            link = item.get("link", "").strip()
            if not link:
                continue

            uk = url_key(link)
            if uk in seen_urls or uk in sent:
                continue

            # Date filter
            pub_dt = parse_date(item.get("published", ""))
            if pub_dt and pub_dt < cutoff:
                continue

            score = score_item(item, topic["keywords"])
            if score < 3:
                continue

            if not keep_item(item, topic["name"]):
                dropped += 1
                continue

            seen_urls.add(uk)
            item["_score"] = score
            item["_topic"] = topic["name"]
            topic_items.append(item)

        # Sort by score desc
        topic_items.sort(key=lambda x: x["_score"], reverse=True)
        print(f"  Matched: {len(topic_items)} (filtered out: {dropped})")
        if topic_items:
            results[topic["name"]] = topic_items

    mark_unbelegt(results, pool)
    return results


def format_telegram(results: dict[str, list[dict]]) -> str:
    """Format results as Telegram message."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    lines = [f"📡 <b>MolTrust News Scout — {today}</b>", ""]

    total = sum(len(v) for v in results.values())
    if total < 3:
        lines.append("Quiet day — fewer than 3 relevant items found.")
        if results:
            lines.append("")

    topic_map = {t["name"]: t["emoji"] for t in TOPICS}
    budget = MAX_ITEMS
    for topic_name, items in results.items():
        if budget <= 0:
            break
        emoji = topic_map.get(topic_name, "📌")
        lines.append(f"{emoji} <b>{topic_name}</b>")
        for item in items[:min(4, budget)]:
            title = strip_html(item.get("title", "Untitled"))[:120]
            summary = truncate(item.get("summary", ""), 90)
            link = item.get("link", "")
            mark = " <i>[unbelegt: nur Sekundärquelle]</i>" if item.get("_unbelegt") else ""
            lines.append(f"• <a href=\"{link}\">{title}</a>{mark}")
            if summary:
                lines.append(f"  {summary}")
            budget -= 1
        lines.append("")

    if total == 0:
        lines.append("No relevant items in the last 48h.")

    return "\n".join(lines)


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

        if test_mode:
            print("\n[TEST] Telegram message NOT sent. Use without --test to send.")
        else:
            if send_telegram(msg, art="scout-bericht"):
                print("Telegram digest sent.")
            else:
                print("Telegram send failed.")

            # Update cache with sent URLs
            sent = load_cache()
            for items in results.values():
                for item in items[:MAX_ITEMS]:
                    sent.add(url_key(item.get("link", "")))
            save_cache(sent)

        save_heartbeat("ok", f"{total} items")

    except Exception as e:
        save_heartbeat("error", str(e)[:200])
        raise


if __name__ == "__main__":
    main()
