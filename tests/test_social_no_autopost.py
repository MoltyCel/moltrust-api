"""No program posts to a social channel by itself (ops SOCIAL-FREIGABE-1226).

Decision Lars, 26.12.2026: "kein automatisches Posten ohne meine Zustimmung".
Each test takes a writer as its cron line or service calls it and counts the
requests that would publish something. It was red on the
code before 26.12.2026, where a new feed entry went to Bluesky by itself.
"""
from __future__ import annotations

import asyncio
import datetime
import email.utils
import logging
import os
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (REPO, os.path.join(REPO, "agents")):
    if p not in sys.path:
        sys.path.insert(0, p)

NOW = datetime.datetime.now(datetime.timezone.utc)


class Answer:
    """Every request succeeds, so a writer that asks nobody gets through."""

    status_code = 201
    text = "{}"
    content = b"{}"
    headers = {"X-RestLi-Id": "urn:li:share:1"}

    def json(self):
        return {"data": {"id": "1"}, "uri": "at://did/app.bsky.feed.post/1", "cid": "c",
                "accessJwt": "t", "did": "did:plc:x", "handle": "moltrust.ch",
                "post": {"id": "p1"}, "comment": {"id": "c1"}, "success": True}


@pytest.fixture
def sent(monkeypatch):
    """The URLs of all POST and PUT requests, whichever library sends them."""
    import httpx
    import requests
    calls: list[str] = []

    def post(url, *a, **k):
        calls.append(str(url))
        ok = Answer()
        ok.status_code = 200 if "bsky" in str(url) else 201
        return ok

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(httpx, "put", post)
    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests, "put", post)
    monkeypatch.delenv("X_POSTING_PAUSED", raising=False)
    monkeypatch.setenv("MOLTRUST_SECRETS_FILE", os.devnull)
    for name in ("X_CONSUMER_KEY", "X_CONSUMER_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET",
                 "BLUESKY_APP_PASSWORD", "DEVTO_API_KEY"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("BLUESKY_HANDLE", "moltrust.ch")
    return calls


class Client:
    def __init__(self, calls):
        self.calls = calls

    def post(self, url, **k):
        self.calls.append(str(url))
        return Answer()


class AsyncClient(Client):
    async def post(self, url, **k):
        self.calls.append(str(url))
        return Answer()


# ── a new feed entry alone ──

ITEM = {"guid": "https://moltrust.ch/blog/new.html", "title": "A new post",
        "link": "https://moltrust.ch/blog/new.html", "description": "d",
        "category": "Analysis", "pub_date": email.utils.format_datetime(NOW)}
THREAD = ["Hook with 12 agents.", "Two.", "Three.", "Four https://moltrust.ch/blog/new.html"]


@pytest.fixture
def syndicate(monkeypatch, tmp_path, sent):
    from agents import syndicate as sy, x_meter, x_post
    monkeypatch.setattr(sy, "STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setattr(sy, "COUNTER_FILE", str(tmp_path / "counter.json"))
    monkeypatch.setattr(sy, "HEARTBEAT_FILE", str(tmp_path / "hb.json"))
    monkeypatch.setattr(sy, "EVERGREEN_HEARTBEAT_FILE", str(tmp_path / "ehb.json"))
    monkeypatch.setattr(sy, "REGISTER_FILE", str(tmp_path / "reg.json"))
    monkeypatch.setattr(sy, "LINKEDIN_DRAFTS", str(tmp_path / "li.jsonl"))
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(sy, "LOG_DIR", str(tmp_path))
    monkeypatch.setattr(sy, "_RUN_POSTS", 0)
    monkeypatch.setattr(x_meter, "LEDGER", str(tmp_path / "meter.jsonl"))
    monkeypatch.setattr(x_meter, "CREDITS_FLAG", str(tmp_path / "credits.json"))
    monkeypatch.setattr(x_post, "LEDGER", str(tmp_path / "x.jsonl"))
    monkeypatch.setattr(sy, "fetch_feed", lambda: [dict(ITEM)])
    monkeypatch.setattr(sy, "fetch_article_text", lambda url, limit=6000: "12 agents")
    monkeypatch.setattr(sy, "draft", lambda item: {"thread": list(THREAD), "linkedin": ""})
    monkeypatch.setattr(sy, "draft_teaser",
                        lambda item: {"parts": [THREAD[0], THREAD[3]], "linkedin": ""})
    monkeypatch.setattr(sy, "check_teaser", lambda parts, item: (True, "PASS"))
    monkeypatch.setattr(sy.voice_gate, "scan", lambda *a, **k: {"ok": True, "violations": []})
    monkeypatch.setattr(sy.voice_gate, "format_report", lambda scan: "PASS")
    drafts: list[str] = []
    monkeypatch.setattr(sy, "send_telegram", lambda m, **k: True)
    monkeypatch.setattr(sy.notify, "send_telegram_message",
                        lambda m, **k: drafts.append(m) or len(drafts))
    # Armed exactly as the cron line does it.
    monkeypatch.setenv("SYNDICATE_ARMED", "1")
    sy.save_state({"seen": [], "items": {}})
    return sy, drafts


def test_a_new_feed_entry_alone_posts_nothing(syndicate, sent):
    sy, drafts = syndicate
    assert sy.run() == 0
    assert sent == []
    assert len(drafts) == 1 and THREAD[0] in drafts[0]


def test_evergreen_alone_posts_nothing(syndicate, sent):
    sy, drafts = syndicate
    assert sy.run_evergreen() == 0
    assert sent == []
    assert len(drafts) == 1 and THREAD[0] in drafts[0]


# ── every writer, called the way its program calls it ──

def _x(sent):
    from agents import x_post
    return x_post.post("text", kind="digest")


def _x_thread(sent):
    from agents import x_post
    return x_post.post_thread(["a", "b"], kind="digest")


def _bluesky(sent):
    from agents import syndicate
    return syndicate.bluesky_mirror(["a", "b"])


def _herald_v3(sent):
    from agents import herald_v3
    return herald_v3.post_tweet("text")


def _ambassador_reply(sent):
    import ambassador
    return ambassador.moltbook_post(Client(sent), "/posts/p/comments", {"content": "text"})


def _ambassador_post(sent):
    import ambassador
    return ambassador.moltbook_post(Client(sent), "/posts", {"title": "t", "content": "c"})


def _moltguard(sent):
    import moltguard
    return moltguard.moltbook_post_req(Client(sent), "/posts", {"title": "t", "content": "c"})


def _auditor(sent):
    import auditor
    return auditor.moltbook_post(Client(sent), "/posts", {"title": "t", "content": "c"})


def _trustscout(sent):
    import trustscout
    trustscout.MOLTBOOK_KEY = "k"
    return trustscout.create_post("security", "t", "c")


def _heartbeat(sent):
    sys.path.insert(0, os.path.join(REPO, "moltbook"))
    import heartbeat
    return asyncio.run(heartbeat.moltbook_post(AsyncClient(sent), "/posts/p/comments", "k",
                                               {"content": "text"}))


@pytest.mark.parametrize("write", [
    _x, _x_thread, _bluesky, _herald_v3, _ambassador_reply, _ambassador_post, _moltguard,
    _auditor, _trustscout, _heartbeat], ids=lambda f: f.__name__.strip("_"))
def test_the_writer_sends_nothing_by_itself(write, sent, monkeypatch, tmp_path):
    from agents import herald_v3, x_meter, x_post
    monkeypatch.setattr(x_meter, "LEDGER", str(tmp_path / "meter.jsonl"))
    monkeypatch.setattr(x_meter, "CREDITS_FLAG", str(tmp_path / "credits.json"))
    monkeypatch.setattr(x_post, "LEDGER", str(tmp_path / "x.jsonl"))
    # agents/moltguard.py opens its log when imported, in the live tree.
    monkeypatch.setattr(logging, "FileHandler", lambda *a, **k: logging.NullHandler())
    monkeypatch.setattr(herald_v3, "get_x_auth", lambda: object())
    assert not write(sent)
    assert sent == []


def test_the_poster_sends_nothing_by_itself(sent, monkeypatch, tmp_path):
    import moltbook_poster as mp
    monkeypatch.setattr(mp, "MOLTBOOK_KEY", "k")
    monkeypatch.setattr(mp, "mark_active", lambda did: None)
    assert mp.create_post("agents", "t", "c") is None
    assert sent == []


def test_an_upvote_and_the_arithmetic_answer_still_go_out(sent):
    """Silence probe: what publishes no text is not held back."""
    import ambassador
    sys.path.insert(0, os.path.join(REPO, "moltbook"))
    import heartbeat
    assert asyncio.run(heartbeat.moltbook_post(AsyncClient(sent), "/posts/p/upvote", "k", {}))
    assert ambassador.moltbook_post(Client(sent), "/verify", {"answer": "1"})
    assert [u.rsplit("/", 1)[-1] for u in sent] == ["upvote", "verify"]
