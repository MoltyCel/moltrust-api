"""ops NEWS-SCOUT-BREITE-1220 (Lars 20.12.2026): Deals and DACH sections,
watch list as a file, per-section limits, Telegram parts below 3800 chars.

The headlines are the ones Google News returned on 20.12.2026 for the test
cases of the order (look-back in MoltyCel/moltrust-security,
ops/news-scout-breite-1220/rueckblick.json).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from agents import news_scout as ns


def gn(title: str, source: str, link: str = "https://news.google.com/rss/articles/",
       published: str = "") -> dict:
    return {"title": f"{title} - {source}", "source": source, "link": link + title[:24],
            "published": published, "summary": ""}


@pytest.fixture(autouse=True)
def fresh_watchlist():
    ns.reset_watchlist()
    yield
    ns.reset_watchlist()


# ── Test cases of the order ─────────────────────────────────────────────────

PANW_CLUTCH = gn("Palo Alto Networks to acquire Israeli cyber startup Clutch Security in "
                 "$500 million deal", "CTech")
PANW_CLUTCH_2 = gn("Palo Alto Networks to Acquire Clutch Security to Track Agent Credentials",
                   "Security Boulevard")
PANW_CLUTCH_3 = gn("Behind Palo Alto Networks’ Clutch Acquisition for Shadow AI", "Cyber Magazine")
CYERA = gn("Cyera hits $20B valuation with $1B raise", "Axios")
CYERA_2 = gn("Cyera, a cybersecurity startup focused on agent safety, raises $1B", "Yahoo Finance")
ACCENTURE = gn("Accenture Acquires Indigo Consulting to Expand Identity Cybersecurity "
               "Capabilities in Canada", "Business Wire")
ACCENTURE_2 = gn("Accenture buys Montreal's Indigo Consulting to deepen identity security",
                 "Dealroom")
SAILPOINT = gn("SailPoint drifts higher as Q3 results feature stronger AI-related ARR than "
               "expected", "Seeking Alpha")
PAP = gn("The Personal Agent Protocol Is Here. Many Brands Aren’t Ready", "Forbes")


def test_palo_alto_clutch_is_a_deal_with_buyer_target_amount():
    assert ns.keep_item(PANW_CLUTCH, "Deals")
    d = ns.deal_details(PANW_CLUTCH)
    assert d["kind"] == "acquisition"
    assert d["buyer"] == "Palo Alto Networks"
    assert d["target"] == "Clutch Security"
    assert d["amount"] == "$500 million"
    assert d["source"] == "CTech"
    assert d["field"] == "nhi"


def test_palo_alto_clutch_agent_credentials_is_not_dropped_as_non_ai_agent():
    # "Agent Credentials" without an English AI word: the bare-agent rule
    # would drop it, Deals uses its own filter.
    assert ns.non_ai_agent(PANW_CLUTCH_2)
    assert ns.keep_item(PANW_CLUTCH_2, "Deals")


def test_three_reports_of_one_deal_share_a_key():
    keys = {ns.deal_key(i) for i in (PANW_CLUTCH, PANW_CLUTCH_2, PANW_CLUTCH_3)}
    assert keys == {"acquisition:clutch"}


def test_cyera_funding_skips_the_valuation():
    assert ns.keep_item(CYERA, "Deals")
    d = ns.deal_details(CYERA)
    assert d["kind"] == "funding"
    assert d["target"] == "Cyera"
    assert d["amount"] == "$1B"
    assert ns.deal_details(CYERA_2)["target"] == "Cyera"
    assert ns.deal_key(CYERA) == ns.deal_key(CYERA_2)


def test_accenture_indigo_is_an_iam_deal_without_amount():
    for item in (ACCENTURE, ACCENTURE_2):
        assert ns.keep_item(item, "Deals")
        d = ns.deal_details(item)
        assert d["buyer"] == "Accenture"
        assert d["target"] == "Indigo Consulting"
        assert d["amount"] is None
        assert d["field"] == "iam_platforms"
    assert ns.deal_key(ACCENTURE) == ns.deal_key(ACCENTURE_2)


def test_sailpoint_ai_arr_goes_to_competitors_not_deals():
    assert ns.keep_item(SAILPOINT, "Competitors")
    assert not ns.keep_item(SAILPOINT, "Deals")


def test_personal_agent_protocol_goes_to_competitors():
    assert ns.keep_item(PAP, "Competitors")


# ── Deals: negative cases ───────────────────────────────────────────────────

@pytest.mark.parametrize("title,source", [
    # deal word, field missing
    ("Cohu expands thermal portfolio by acquiring Oasis Materials", "TradingView"),
    ("ClickHouse raises $350M Series D", "TechCrunch"),
    # field, deal word missing
    ("SailPoint launches identity security for AI agents", "SecurityWeek"),
    # an advertising statistic, no deal
    ("Global ad investment jumps 11% in 2026: agentic commerce and generative search "
     "lead the wave", "Marketing4eCommerce"),
    # a large platform alone is no field
    ("Palo Alto Networks acquires observability startup Chronosphere", "Reuters"),
])
def test_deals_drop_headlines_without_deal_or_field(title, source):
    assert not ns.keep_item(gn(title, source), "Deals")


@pytest.mark.parametrize("title", [
    "Okta denies plans to acquire non-human identity startup Astrix Security",
    "Aembit says it has no plans for new funding",
    "Silverfort dementiert Übernahme durch CyberArk",
])
def test_negated_deal_word_is_no_deal(title):
    # CLAUDE.md "Eine Verneinung ist keine Bejahung": the negative case next
    # to the positive one.
    assert ns.deal_kind(gn(title, "X")) is None
    assert not ns.keep_item(gn(title, "X"), "Deals")


def test_positive_counterpart_of_the_negation():
    item = gn("Okta to acquire non-human identity startup Astrix Security", "X")
    assert ns.deal_kind(item) == "acquisition"
    assert ns.keep_item(item, "Deals")


def test_led_by_names_the_investor():
    item = gn("Aembit raises $25M Series B led by Acrew Capital", "FinSMEs")
    d = ns.deal_details(item)
    assert d["kind"] == "funding"
    assert d["buyer"] == "Acrew Capital"
    assert d["target"] == "Aembit"
    assert d["amount"] == "$25M"


def test_einordnung_is_one_labelled_sentence_from_the_headline():
    d = ns.deal_details(PANW_CLUTCH)
    text = ns.einordnung(d)
    assert "Palo Alto Networks" in text and "Clutch Security" in text
    assert "nichtmenschliche Identitäten" in text
    assert text.count(".") <= 1
    lines = ns._deal_lines(dict(PANW_CLUTCH))
    assert lines[1].startswith("  <i>Einordnung:</i> ")
    assert "Käufer: Palo Alto Networks" in lines[0] and "Betrag: $500 million" in lines[0]


# ── DACH ────────────────────────────────────────────────────────────────────

def test_dach_searches_use_german_locales():
    topic = next(t for t in ns.TOPICS if t["name"] == "DACH")
    feeds, queries = ns.topic_sources(topic)
    locales = {loc for _, loc in queries}
    assert locales == {"de-CH", "de-DE"}
    url = ns.google_news_url("KI-Agenten Sicherheit", "de-CH")
    assert "hl=de&gl=CH&ceid=CH:de" in url


@pytest.mark.parametrize("title,source", [
    ("Saviynt führt Identitätsanbieter für KI-Agenten mit Delegationskontrollen ein", "Unite.AI"),
    ("Autonome KI-Agenten: Zugriffe, Haftung und Governance absichern", "Security-Insider"),
    ("Microsoft fordert schärfere KI-Regulierung", "SwissCybersecurity.net"),
])
def test_dach_keeps_agent_identity_and_regulation(title, source):
    assert ns.keep_item(gn(title, source), "DACH")


@pytest.mark.parametrize("title,source", [
    ("14 Sicherheitschecks für mit KI gebaute Apps und wie du sie absicherst", "Blog"),
    ("Studie deckt auf: KI galoppiert der Cybersicherheit davon", "organisator.ch"),
    ("Zürich: Neue Tramlinie ab Dezember", "Tages-Anzeiger"),
    ("Immobilienagent in München verhaftet: Identität gefälscht", "tz"),
    ("Banken prüfen Zahlungen ohne KI", "NZZ"),
])
def test_dach_drops_general_pieces_and_negated_ai(title, source):
    assert not ns.keep_item(gn(title, source), "DACH")


# ── Watch list as a file ────────────────────────────────────────────────────

def test_watchlist_file_loads_and_names_the_required_groups():
    wl = ns.load_watchlist()
    for group in ("agent_identity", "nhi", "iam_platforms", "agentic_commerce", "evidence"):
        assert wl["vendors"][group]["names"], group
    assert "https://feeds.feedburner.com/finsmes" in wl["deal_feeds"]
    assert any("securityweek" in f for f in wl["deal_feeds"])
    assert any("crunchbase" in f for f in wl["deal_feeds"])


def test_a_new_vendor_is_one_line_in_the_file(tmp_path, monkeypatch):
    src = ns.WATCHLIST_FILE.read_text(encoding="utf-8")
    item = gn("Quarkbyte raises $12M", "FinSMEs")
    assert not ns.keep_item(item, "Deals")
    changed = src.replace("      - Akeyless\n", "      - Akeyless\n      - Quarkbyte\n", 1)
    path = tmp_path / "wl.yaml"
    path.write_text(changed, encoding="utf-8")
    monkeypatch.setattr(ns, "WATCHLIST_FILE", path)
    ns.reset_watchlist()
    assert ns.keep_item(item, "Deals")


def test_missing_watchlist_stops_the_run(tmp_path, monkeypatch):
    monkeypatch.setattr(ns, "WATCHLIST_FILE", tmp_path / "missing.yaml")
    ns.reset_watchlist()
    with pytest.raises(ns.WatchlistError):
        ns.watchlist()


def test_watchlist_without_a_section_stops_the_run(tmp_path, monkeypatch):
    src = ns.WATCHLIST_FILE.read_text(encoding="utf-8")
    path = tmp_path / "wl.yaml"
    path.write_text(src.replace("deal_feeds:", "deal_feeds_old:"), encoding="utf-8")
    monkeypatch.setattr(ns, "WATCHLIST_FILE", path)
    ns.reset_watchlist()
    with pytest.raises(ns.WatchlistError, match="deal_feeds"):
        ns.watchlist()


# ── Limits, story collapse, parts ───────────────────────────────────────────

def _deal_items(n: int) -> list[dict]:
    names = ["Aembit", "Astrix Security", "Oasis Security", "Token Security", "Veza",
             "Britive", "Corsha", "Akeyless", "Silverfort", "GitGuardian", "Zenity", "Lakera"]
    return [dict(gn(f"{names[i]} raises ${10 + i}M Series A for non-human identity security "
                    f"with a long descriptive headline to fill the line", "FinSMEs",
                    link=f"https://x.example/{i}/"), _score=10) for i in range(n)]


def test_each_section_has_its_own_limit():
    results = {
        "Deals": _deal_items(12),
        "Agent Economy": [dict(gn(f"AI agent identity item {i}", "TechCrunch",
                                  link=f"https://y.example/{i}/"), _score=10)
                          for i in range(9)],
    }
    shown = ns.shown_items(results)
    assert len(shown["Deals"]) == ns.topic_limit("Deals") == 8
    assert len(shown["Agent Economy"]) == ns.topic_limit("Agent Economy") == 4


def test_collapse_keeps_one_line_per_deal():
    items = [dict(i, _score=10) for i in (PANW_CLUTCH, PANW_CLUTCH_2, PANW_CLUTCH_3, CYERA)]
    kept = ns.collapse_stories(items, "Deals")
    assert len(kept) == 2
    assert kept[0]["_more"] == 2


def test_deal_memory_suppresses_the_same_deal_next_day():
    now = datetime(2026, 12, 18, 17, tzinfo=timezone.utc)
    topic = next(t for t in ns.TOPICS if t["name"] == "Deals")
    pub = (now - timedelta(hours=3)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    first = dict(PANW_CLUTCH, published=pub)
    kept, _ = ns.select_items(topic, [first], cutoff=now - timedelta(hours=48), sent=set(),
                              seen_urls=set(), deal_keys=set())
    stories = ns.remember_deals({}, {"Deals": kept}, now=now)
    assert stories == {"acquisition:clutch": "2026-12-18"}
    later = dict(PANW_CLUTCH_3, published=pub)
    kept2, _ = ns.select_items(topic, [later], cutoff=now - timedelta(hours=48), sent=set(),
                               seen_urls=set(), deal_keys=set(stories))
    assert kept2 == []


def test_telegram_parts_stay_below_3800_and_keep_every_item():
    results = {
        "Deals": _deal_items(8),
        "Competitors": [dict(gn(f"Okta launches AI agent identity feature number {i} with a "
                                f"long headline that keeps going and going", "SecurityWeek",
                                link=f"https://c.example/{i}/"), _score=10,
                             summary="x" * 300) for i in range(5)],
        "DACH": [dict(gn(f"KI-Agenten brauchen Identität, Beitrag {i} aus Zürich und München",
                         "NZZ", link=f"https://d.example/{i}/"), _score=10, summary="y" * 300)
                 for i in range(4)],
    }
    msg = ns.format_telegram(results)
    parts = ns.split_message(msg)
    assert len(parts) >= 2
    assert all(len(p) < 3800 for p in parts)
    for i, part in enumerate(parts, 1):
        assert "MolTrust News Scout" in part.split("\n", 1)[0]
        last = [x for x in part.split("\n") if x.strip()][-1]
        assert not ns._SECTION_LINE.match(last), f"part {i} ends with a heading"
    joined = "\n".join(parts)
    assert joined.count("• <a href=") == msg.count("• <a href=") == 17


def test_short_digest_is_one_part_unchanged():
    msg = ns.format_telegram({"Deals": _deal_items(1)})
    assert ns.split_message(msg) == [msg]


def test_titles_are_html_escaped():
    item = dict(gn("AT&T <beta> buys agent security firm Zenity", "X"), _score=10)
    msg = ns.format_telegram({"Deals": [item]})
    assert "AT&amp;T &lt;beta&gt;" in msg
