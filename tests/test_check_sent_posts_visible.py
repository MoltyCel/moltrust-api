"""The guard over reported posts (ops TAGESPOST-QUALITAET-1227): it fires, and it stays quiet."""
from __future__ import annotations

import datetime

import pytest

from lib import moltbook_visible
from scripts import check_sent_posts_visible as guard

NOW = datetime.datetime(2026, 12, 31, 12, 0, tzinfo=datetime.timezone.utc)


def _draft(post_id, **more):
    return {"status": "sent", "sent_at": "2026-12-30T09:00:00+00:00", "target": {},
            "results": {"moltbook": [f"https://www.moltbook.com/post/{post_id}"]}, **more}


def _run(monkeypatch, drafts, states):
    monkeypatch.setattr(guard.social_drafts, "all_drafts", lambda: drafts)
    monkeypatch.setattr(guard.moltbook_visible, "state", lambda i: states[i])
    return guard.main(NOW)


def test_visible_and_deleted_posts_are_quiet(monkeypatch, capsys):
    assert _run(monkeypatch, [_draft("a"), _draft("b")],
                {"a": moltbook_visible.VISIBLE, "b": moltbook_visible.GONE}) == 0
    assert capsys.readouterr().out.strip() == "moltbook posts reported 2, hidden 0"


@pytest.mark.parametrize("found", ["failed", "pending", "spam"])
def test_a_hidden_post_is_a_finding(monkeypatch, capsys, found):
    assert _run(monkeypatch, [_draft("a")], {"a": found}) == 1
    assert "hidden 1" in capsys.readouterr().out


def test_an_unreadable_post_is_not_counted_as_visible(monkeypatch, capsys):
    assert _run(monkeypatch, [_draft("a")], {"a": moltbook_visible.UNREADABLE}) == 2
    assert "hidden 0" not in capsys.readouterr().out


def test_replies_old_posts_and_unsent_drafts_are_not_asked_about(monkeypatch, capsys):
    drafts = [_draft("reply", target={"post_id": "x"}),
              _draft("old", sent_at="2026-12-27T16:25:00+00:00"),
              _draft("open", status="open", sent_at=None)]
    assert _run(monkeypatch, drafts, {}) == 0
    assert "reported 0, hidden 0" in capsys.readouterr().out
