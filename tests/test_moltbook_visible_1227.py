"""„gepostet“ only for a post anybody can see (ops TAGESPOST-QUALITAET-1227).

On 27.12.2026 a released post failed Moltbook's challenge. Moltbook had already
given it an id and showed it to nobody, and Lars read „ist gepostet“. Here the
release goes the whole way through app/social_drafts.py and both writers; only
the network is replaced.
"""
from __future__ import annotations

import datetime
import logging
import os
import sys

import pytest
import requests

from app import notify, social_drafts as sd

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.join(REPO, "agents") not in sys.path:
    sys.path.insert(0, os.path.join(REPO, "agents"))

LARS = 4711
NOW = datetime.datetime(2026, 12, 29, 9, 0, tzinfo=datetime.timezone.utc)
ACCOUNTS = ("moltrust-agent", "moltguard_v1")


class Reply:
    def __init__(self, status, payload):
        self.status_code, self._payload, self.text = status, payload, str(payload)

    def json(self):
        return self._payload


def _release(monkeypatch, tmp_path, account, solved, shown):
    """Offer, release and send one post. `shown` is what GET /posts/p1 answers."""
    # agents/moltguard.py opens its log when imported, in the live tree.
    monkeypatch.setattr(logging, "FileHandler", lambda *a, **k: logging.NullHandler())
    import moltbook_poster as mp
    import moltguard

    said = []
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(notify, "chat_id_for", lambda channel: str(LARS))
    monkeypatch.setattr(notify, "send_telegram_message",
                        lambda text, *, art, **k: said.append(text) or 1)
    monkeypatch.setattr("time.sleep", lambda s: None)

    created = {"success": True, "post": {
        "id": "p1", "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "verification": {"verification_code": "c", "challenge_text": "two plus two"}}}
    verdict = {"success": True} if solved else {"success": False, "message": "wrong answer"}

    def post(url, **k):
        return Reply(200, verdict) if url.endswith("/verify") else Reply(201, created)

    def get(url, **k):
        assert url.endswith("/posts/p1"), url
        return Reply(*shown)

    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setattr(mp, "MOLTBOOK_KEY", "k")
    monkeypatch.setattr(mp, "solve_challenge", lambda text: "4.00")
    monkeypatch.setattr(mp, "mark_active", lambda did: None)
    monkeypatch.setattr(moltguard, "init_keys", lambda: None)
    monkeypatch.setattr(moltguard, "STATE_FILE", tmp_path / "moltguard_state.json")
    monkeypatch.setattr(moltguard, "solve_challenge", lambda text: "4.00")
    monkeypatch.setattr(moltguard, "moltbook_post_req",
                        lambda client, path, body: verdict if path == "/verify" else created)

    draft = sd.offer("moltguard", ["moltbook"], ["A text."], title="A title", headline="h",
                     target={"account": account, "submolt": "security"}, now=NOW)
    sd.take_answer({"update_id": 1, "message": {
        "message_id": 9, "text": f"BEITRAG-{draft} FREI",
        "from": {"id": LARS}, "chat": {"id": LARS}}}, NOW)
    status = sd.publish(sd.load(draft), NOW)
    return status, said[-1]


def _shown(status, **more):
    return 200, {"success": True, "post": {"id": "p1", "verification_status": status,
                                           "is_deleted": False, "is_spam": False, **more}}


@pytest.mark.parametrize("account", ACCOUNTS)
@pytest.mark.parametrize("solved, shown", [
    (False, _shown("failed")),
    (True, _shown("failed")),           # our answer was taken, Moltbook still hides it
    (True, _shown("pending")),
    (True, _shown("verified", is_spam=True)),
    (True, (404, {"success": False})),
    (True, (503, {})),                  # not readable is not visible
    (True, (200, {"success": True, "post": {"id": "p1"}})),
])
def test_a_post_nobody_sees_is_not_reported_as_posted(monkeypatch, tmp_path, account, solved, shown):
    status, message = _release(monkeypatch, tmp_path, account, solved, shown)
    assert status == sd.FAILED
    assert "ist gepostet" not in message
    assert "https://www.moltbook.com/post/p1" in message, "Lars needs the post to look at"


@pytest.mark.parametrize("account", ACCOUNTS)
def test_a_visible_post_is_reported_with_its_link(monkeypatch, tmp_path, account):
    status, message = _release(monkeypatch, tmp_path, account, True, _shown("verified"))
    assert status == sd.SENT
    assert "ist gepostet: https://www.moltbook.com/post/p1" in message
