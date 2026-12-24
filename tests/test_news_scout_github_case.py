"""ops NEWS-SCOUT-GITHUB-QUELLE-1223, criterion 3: the gist by aeoess on
personal-agent-protocol#128 (updated 15.12.2026 16:26Z) belongs in the digest of
16.12.2026 17:00Z. Google News does not list it and gists have no feed, so the
scout missed it. The test runs the whole scan with the clock at that run.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from agents import news_scout as ns

GIST = "https://gist.github.com/aeoess/0cdb83b0ba1d9a46f6c196214cc59e8b"
RUN = datetime(2026, 12, 16, 17, 0, tzinfo=timezone.utc)
FIXTURE = Path(__file__).parent / "fixtures" / "news_scout_gists_aeoess_20261216.json"


class RunClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return RUN if tz is None else RUN.astimezone(tz)


def github_answer(url, **kw):
    """The recorded gists for aeoess, an empty list for every other source."""
    variables = kw["json"]["variables"]
    if variables.get("login") == "aeoess":
        return httpx.Response(200, json=json.loads(FIXTURE.read_text(encoding="utf-8")))
    empty = {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []}
    if "login" in variables:
        return httpx.Response(200, json={"data": {"user": {"login": variables["login"],
                                                           "gists": empty}}})
    name = f"{variables['owner']}/{variables['name']}"
    return httpx.Response(200, json={"data": {"repository": {
        "nameWithOwner": name, "isPrivate": False, "issues": empty, "discussions": empty}}})


@pytest.fixture
def run_of_16_december(tmp_path, monkeypatch):
    monkeypatch.setattr(ns, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ns, "CACHE_FILE", tmp_path / "news_sent_urls.json")
    monkeypatch.setattr(ns, "DEAL_STORY_FILE", tmp_path / "news_deal_stories.json")
    monkeypatch.setattr(ns, "datetime", RunClock)
    monkeypatch.setattr(ns.time, "sleep", lambda s: None)
    monkeypatch.setattr(httpx, "get",
                        lambda url, **kw: httpx.Response(200, text="<rss><channel/></rss>"))
    monkeypatch.setattr(httpx, "post", github_answer)
    monkeypatch.setenv("MOLTYCEL_GH_TOKEN", "test-token")
    ns.reset_watchlist()
    yield
    ns.reset_watchlist()


def test_the_gist_on_pap_128_is_in_the_digest(run_of_16_december):
    digest = ns.format_telegram(ns.scan_all())
    assert GIST in digest
    assert "Candidate transition cases for personal-agent-protocol#128" in digest
