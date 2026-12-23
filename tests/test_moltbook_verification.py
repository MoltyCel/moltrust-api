"""The math challenge behind a comment (ops MOLTBOOK-ANTWORT-1210, 22.12.2026).

Moltbook hides content until its challenge is answered. For a post the
challenge arrives under "post", for a comment under "comment". Only the first
was read, so from June to December 2026 every post was verified and not one of
509 comments was.
"""
import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agents"))

import ambassador  # noqa: E402
import moltbook_backlog as mb  # noqa: E402

CHALLENGE = {"verification_code": "moltbook_verify_x", "challenge_text": "two plus three"}


def created(n=1):
    return {"success": True, "comment": {"id": f"r{n}", "verification_status": "pending",
                                         "verification": dict(CHALLENGE)}}


@pytest.fixture
def api(monkeypatch, tmp_path):
    class H:
        posted = []
        accept = True

    h = H()
    h.posted = []

    def post(client, path, body):
        h.posted.append((path, body))
        if path == "/verify":
            return {"success": True} if h.accept else None
        return created(len(h.posted))

    monkeypatch.setattr(ambassador, "moltbook_post", post)
    monkeypatch.setattr(ambassador, "solve_challenge", lambda text: "5.00")
    monkeypatch.setattr(ambassador, "VERIFY_FAILURES_FILE", tmp_path / "verify_failures",
                        raising=False)
    return h


def send(api):
    return ambassador.post_reply(None, "p1", "A plain sentence about key rotation.", "c1")


def test_the_challenge_of_a_comment_is_answered(api):
    result = send(api)
    assert [p for p, _ in api.posted] == ["/posts/p1/comments", "/verify"]
    assert api.posted[1][1] == {"verification_code": "moltbook_verify_x", "answer": "5.00"}
    assert result.get("verified") is not False


def test_a_refused_answer_is_said_in_the_result(api):
    api.accept = False
    assert send(api)["verified"] is False


def test_after_five_failures_in_a_row_nothing_more_is_posted(api):
    api.accept = False
    for _ in range(5):
        send(api)
    before = len(api.posted)
    assert send(api) is None
    assert len(api.posted) == before


def test_one_success_ends_the_row(api):
    api.accept = False
    for _ in range(4):
        send(api)
    api.accept = True
    send(api)
    api.accept = False
    for _ in range(4):
        send(api)
    assert send(api) is not None


# ── the guard reads Moltbook, not our own run file ──


def _run_file(base, day, sent_at):
    d = base / day
    d.mkdir(parents=True)
    (d / "lauf.json").write_text(json.dumps({"beantwortet": [
        {"post_id": "p1", "comment_id": "c1", "antwort_id": "r1", "gesendet": sent_at}]}))


def _thread(status):
    reply = {"id": "r1", "verification_status": status}
    return lambda path, **q: {"comments": [{"id": "c1", "replies": [reply]}], "has_more": False}


@pytest.mark.parametrize("status,unverified", [("pending", 1), ("failed", 1), ("verified", 0)])
def test_the_guard_counts_replies_moltbook_has_not_published(tmp_path, status, unverified):
    _run_file(tmp_path, "2026-12-23", "2026-12-23T20:06:00Z")
    assert mb.unpublished(mb.read_records(tmp_path), _thread(status)) == (unverified, 1)


def test_replies_from_before_the_fix_are_not_counted(tmp_path):
    _run_file(tmp_path, "2026-12-22", "2026-12-22T20:06:32Z")
    assert mb.unpublished(mb.read_records(tmp_path), _thread("pending")) == (0, 0)


def test_an_unreadable_thread_is_not_a_pass(tmp_path):
    _run_file(tmp_path, "2026-12-23", "2026-12-23T20:06:00Z")
    assert mb.unpublished(mb.read_records(tmp_path), lambda path, **q: None) is None
