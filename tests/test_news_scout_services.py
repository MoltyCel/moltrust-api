"""ops DIENSTE-RADAR-1227: the weekly list of new paid services as a section of
the News Scout, at most five entries, each shown once."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from agents import news_scout as ns
from agents import news_scout_services as services
from scripts import check_news_scout_services as inbox_check
from scripts import news_scout_digest_check as check

MONDAY = datetime(2026, 12, 28, 17, 0, tzinfo=timezone.utc)


def entry(i: int, **changes) -> dict:
    return {"dienst": f"Parts & Bids {i}", "betreiber": "Example Parts Ltd", "land": "UK",
            "preis": "$49/mo", "pruefung": "API-Schlüssel", "bezug": "@moltrust/x402", "punkte": 9 - i,
            "link": f"https://parts{i}.example.com/", "quelle": "MCP Registry",
            "neu_am": "2026-12-26", **changes}


def answer(entries, until="2026-12-28T05:00:00Z") -> str:
    return json.dumps({"woche": "2026-W53", "bis": until, "treffer_gesamt": 30, "treffer": entries})


@pytest.fixture
def scout(tmp_path, monkeypatch):
    """The whole scan on a Monday; `state` holds the list in the server inbox, None for no file.
    GitHub answers 404 for the list, as it does for the server's token."""
    state = {"text": answer([entry(i) for i in range(7)]), "now": MONDAY}
    inbox = tmp_path / "home" / "ops-inbox" / "dienste-radar.json"
    inbox.parent.mkdir(parents=True)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return state["now"] if tz is None else state["now"].astimezone(tz)

    def get(url, **kw):
        if "/moltrust-security/" in url:
            return httpx.Response(404, text="{}")
        return httpx.Response(200, text="<rss><channel/></rss>")

    empty = {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []}

    def post(url, **kw):
        v = kw["json"]["variables"]
        if "login" in v:
            return httpx.Response(200, json={"data": {"user": {"login": v["login"], "gists": empty}}})
        return httpx.Response(200, json={"data": {"repository": {
            "nameWithOwner": f"{v['owner']}/{v['name']}", "isPrivate": False,
            "issues": empty, "discussions": empty}}})

    def scan():
        inbox.unlink(missing_ok=True)
        if state["text"] is not None:
            inbox.write_text(state["text"], encoding="utf-8")
        return ns.scan_all()

    state["scan"] = scan
    monkeypatch.setattr(services, "INBOX", inbox, raising=False)
    monkeypatch.setattr(ns, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ns, "CACHE_FILE", tmp_path / "news_sent_urls.json")
    monkeypatch.setattr(ns, "DEAL_STORY_FILE", tmp_path / "news_deal_stories.json")
    monkeypatch.setattr(ns, "datetime", Clock)
    monkeypatch.setattr(ns.time, "sleep", lambda s: None)
    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setenv("MOLTYCEL_GH_TOKEN", "test-token")
    ns.reset_watchlist()
    yield state
    ns.reset_watchlist()


def test_five_services_in_the_order_of_the_list(scout):
    results = scout["scan"]()
    digest = ns.format_telegram(results)
    assert "Liste nicht gelesen" not in digest  # 27.12.2026: "(HTTP 404)", and no section
    section = digest.split("🛒 <b>Services</b>\n", 1)[1]
    assert [i["link"] for i in ns.shown_items(results)["Services"]] == [
        f"https://parts{i}.example.com/" for i in range(5)]
    assert "Parts &amp; Bids 0</a>" in section
    assert "Betreiber: Example Parts Ltd · Land: UK · Preis: $49/mo" in section
    assert "Prüft Aufrufer heute: API-Schlüssel · Passt zu: @moltrust/x402 · Quelle: MCP Registry" in section


def test_a_shown_service_does_not_come_back(scout):
    for item in ns.shown_items(scout["scan"]())["Services"]:
        ns.save_cache(ns.load_cache() | {ns.url_key(item["link"])})
    assert "Services" not in scout["scan"]()


@pytest.mark.parametrize("text,reason", [
    (None, "Datei fehlt in der Server-Inbox"),
    ("no json", "JSONDecodeError"),
    ('{"treffer": 1}', "ValueError"),
    (answer([entry(0, link="javascript:alert(1)")]), "ValueError"),
    (answer([entry(0, preis="")]), "ValueError"),
])
def test_an_unread_list_is_named_and_shows_nothing(scout, text, reason):
    scout["text"] = text
    digest = ns.format_telegram(scout["scan"]())
    assert f"Dienste-Radar: Liste nicht gelesen ({reason})" in digest
    assert "<b>Services</b>" not in digest


def test_an_empty_list_is_no_error(scout):
    scout["text"] = answer([])
    assert "Dienste-Radar" not in ns.format_telegram(scout["scan"]())


@pytest.mark.parametrize("day,named", [(12, True), (13, False)])  # Tuesday, Wednesday
def test_a_missed_run_is_named_on_tuesdays_only(scout, day, named):
    scout["now"] = datetime(2027, 1, day, 17, 0, tzinfo=timezone.utc)
    digest = ns.format_telegram(scout["scan"]())
    assert ("Dienste-Radar: letzter Lauf vom 2026-12-28" in digest) is named
    assert "<b>Services</b>" not in digest


def test_the_digest_check_accepts_the_section_and_flags_a_broken_link(scout):
    digest = ns.format_telegram(scout["scan"]())
    _, items = check.last_digest(digest.split("\n"))
    assert len([s for s, _ in items if s == "Services"]) == 5
    assert check.off_filter(items) == []
    assert check.off_filter([("Services", {"title": "x", "source": "", "link": "ftp://x"})])[0][0] == "services"


@pytest.mark.parametrize("age,last", [
    ({"days": 0}, "0"), ({"days": 7, "hours": 12}, "0"),  # normal week, late start: silent
    ({"days": 9, "hours": 1}, "1"),
])
def test_the_inbox_check_is_silent_in_a_normal_week_and_counts_a_missed_run(scout, age, last):
    scout["scan"]()
    until = datetime(2026, 12, 28, 5, 0, tzinfo=timezone.utc)
    assert inbox_check.check(until + timedelta(**age))[-1] == last


@pytest.mark.parametrize("text", [None, "", "[]", answer([entry(0, preis="")])])
def test_the_inbox_check_never_counts_zero_for_an_unread_list(scout, text):
    scout["text"] = text
    scout["scan"]()
    assert inbox_check.check(MONDAY)[-1].startswith("UNREADABLE: ")
