"""ops NEWS-SCOUT-BREITE-1220, criterion 7: what the live digests of 21.12. and
22.12.2026 got wrong. The headlines and links are the ones the digests carried.
"""
from __future__ import annotations

import hashlib
import json

import httpx
import pytest

from agents import news_scout as ns

# Shown on 21.12. and again, with the same link, on 22.12.2026.
REPEATED = [
    "https://news.google.com/rss/articles/CBMijAFBVV95cUxPZmVUY3VxeHRFeDREellBOHIxYU9FUU1BNF9GdXoyNHpwUXVmbzhLdVAtTC1ia0dPWGVtWTNoY0pYRmFMQU4xQ1JqUlFlcUFoeElQRUE5VGVMN1VWTng1Y1F1YkdobFFCc3R3LWJUVDZ4S2kwbWhtQjYyTjQ0Tnk4TFZ3c21uTHpXRXJmdg?oc=5",
    "https://news.google.com/rss/articles/CBMigAFBVV95cUxORnFGOHJNVHFBZEk2R1A3YU9PMDhLQmdWeTdLRks5ZTdCWWQ5MTE3TjV1V2RsMERRU1JfZXdlMldFQzhranl5RjJTVFRCUXF4Vk1ILW94THZBOUg1OU1kaXVyN2tCM0JqTnRmMXhSemUxdS13RDg1c3NPendVeHhrSA?oc=5",
]


def gn(title: str, source: str, link: str = "https://news.google.com/x") -> dict:
    return {"title": f"{title} - {source}", "source": source, "link": link, "published": "",
            "summary": ""}


@pytest.fixture(autouse=True)
def fresh_watchlist():
    ns.reset_watchlist()
    yield
    ns.reset_watchlist()


# ── Cache of sent URLs ──────────────────────────────────────────────────────

@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(ns, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ns, "CACHE_FILE", tmp_path / "news_sent_urls.json")
    return tmp_path / "news_sent_urls.json"


def full_cache(path) -> list[str]:
    """500 hashes that all sort above the new ones, the state a cache reaches
    when it keeps the largest hashes for months."""
    old = sorted("f" + hashlib.sha256(str(i).encode()).hexdigest()[1:] for i in range(500))
    path.write_text(json.dumps(old))
    return old


def test_full_cache_keeps_the_urls_sent_last(cache):
    full_cache(cache)
    sent = ns.load_cache()
    sent |= {ns.url_key(u) for u in REPEATED}
    ns.save_cache(sent)
    after = ns.load_cache()
    assert len(after) == 500
    for url in REPEATED:
        assert ns.url_key(url) in after


def test_cache_drops_the_oldest_first(cache):
    old = full_cache(cache)
    ns.save_cache(ns.load_cache() | {ns.url_key(REPEATED[0])})
    ns.save_cache(ns.load_cache() | {ns.url_key(REPEATED[1])})
    stored = json.loads(cache.read_text())
    assert stored[-2:] == [ns.url_key(u) for u in REPEATED]
    assert old[0] not in stored and old[1] not in stored and old[2] in stored


def test_cache_below_the_limit_keeps_everything(cache):
    ns.save_cache({"b", "a"})
    ns.save_cache(ns.load_cache() | {"0"})
    assert ns.load_cache() == {"a", "b", "0"}
    assert json.loads(cache.read_text())[-1] == "0"


# ── Deal facts ──────────────────────────────────────────────────────────────

ARCTIC = gn("Arctic Wolf Agrees to Buy AI Agent Security Firm: Tool Can Allow Actions if Check "
            "Breaks", "Tech Times")
ARCTIC_DE = gn("Die geplante Übernahme von RAD Security durch Arctic Wolf soll Kontrollen für "
               "die KI-Nutzung hinzufügen", "Unite.AI")


def test_agrees_to_buy_is_not_part_of_the_buyer():
    d = ns.deal_details(ARCTIC)
    assert d["buyer"] == "Arctic Wolf"
    assert d["target"] is None  # the headline names no company
    facts, text = ns._deal_lines(dict(ARCTIC))
    assert "Käufer: Arctic Wolf ·" in facts and "Ziel: nicht erkannt" in facts
    assert "Arctic Wolf kauft ein nicht genanntes Unternehmen und holt" in text


def test_unnamed_target_gives_no_story_key():
    # "acquisition:ai" would hide every later deal whose target starts with AI
    assert ns.deal_key(ARCTIC) == ""


@pytest.mark.parametrize("title,buyer,target", [
    ("Okta agreed to acquire Aembit", "Okta", "Aembit"),
    ("Okta agrees to buy identity security startup Aembit", "Okta", "Aembit"),
    ("Okta is set to acquire Aembit for $300M", "Okta", "Aembit"),
    # a company whose name ends in a descriptor keeps it
    ("Okta acquires The Browser Company", "Okta", "The Browser Company"),
])
def test_buyer_and_target_of_announced_deals(title, buyer, target):
    d = ns.deal_details(gn(title, "X"))
    assert (d["buyer"], d["target"]) == (buyer, target)


def test_german_acquisition_headline_is_a_deal():
    assert ns.keep_item(ARCTIC_DE, "Deals")
    d = ns.deal_details(ARCTIC_DE)
    assert (d["buyer"], d["target"]) == ("Arctic Wolf", "RAD Security")
    assert ns.deal_key(ARCTIC_DE) == "acquisition:rad"


# ── Agent Economy ───────────────────────────────────────────────────────────

def test_linkedin_posts_are_no_editorial_source():
    item = gn("Get the Gartner® Report On Machine and AI Agent Identity", "LinkedIn")
    assert not ns.keep_item(item, "Agent Economy")
    # a report about LinkedIn by an outlet stays
    assert ns.keep_item(gn("LinkedIn tests AI agent identity checks", "TechCrunch"),
                        "Agent Economy")


def test_same_headline_twice_is_one_line_in_every_section():
    items = [dict(gn("AI agent identity report", "SC Media", f"https://a.example/{i}"), _score=10)
             for i in range(2)]
    other = dict(gn("AI agent identity report, part two", "SC Media", "https://a.example/3"),
                 _score=10)
    kept = ns.collapse_stories(items + [other], "Agent Economy")
    assert [k["link"] for k in kept] == ["https://a.example/0", "https://a.example/3"]
    assert kept[0]["_more"] == 1


# ── 429 from Google News ────────────────────────────────────────────────────

def _answers(monkeypatch, codes):
    waits = []
    replies = iter(codes)

    def get(url, **kw):
        return httpx.Response(next(replies), text="<rss><channel/></rss>")

    monkeypatch.setattr(ns.httpx, "get", get)
    monkeypatch.setattr(ns.time, "sleep", waits.append)
    ns.FETCH_ERRORS.clear()
    return waits


def test_429_is_retried_twice_with_a_longer_wait(monkeypatch):
    waits = _answers(monkeypatch, [429, 429, 200])
    ns.fetch_rss("https://news.google.com/rss/search?q=x")
    assert ns.FETCH_ERRORS == []
    assert waits == [8.0, 30.0]


def test_429_after_all_retries_is_counted(monkeypatch):
    _answers(monkeypatch, [429, 429, 429])
    assert ns.fetch_rss("https://news.google.com/rss/search?q=x") == []
    assert ns.FETCH_ERRORS == ["429"]
