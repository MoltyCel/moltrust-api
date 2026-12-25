"""c-scout-reads-newest-comments: trigger and silence (ops DEFEKT-SCOUT-KOMMENTARE-1223)."""
import httpx
import pytest

from scripts import check_scout_newest_comments as c
from workers.content_scout import prompts, pull

THREAD = "example/repo#7"


def _comments(n, chars=1900):
    return [{"id": i, "created_at": f"2026-10-{i:02d}T00:00:00Z", "user": {"login": "u"},
             "body": f"comment-{i:02d}." + "x" * chars} for i in range(1, n + 1)]


def _prompt(content):
    return lambda thread: prompts.point_user("discovery", "", "", content, thread)


def _joined(comments):
    return "# title\n\n" + "i" * 2100 + "".join("\n---\n" + k["body"] for k in comments)


def test_trigger_the_oldest_five():
    ks = _comments(6)
    found = c.findings(THREAD, lambda t: ks, _prompt(_joined(ks[:5])))
    assert len(found) == 1
    assert "2026-10-06" in found[0]


def test_trigger_the_right_five_with_the_end_cut_off():
    ks = _comments(6)
    assert len(_joined(ks[-5:])) > prompts.POINT_CONTENT_CHARS
    assert len(c.findings(THREAD, lambda t: ks, _prompt(_joined(ks[-5:])))) == 1


def test_silence_on_what_the_scout_builds():
    ks = _comments(6)
    content = pull._fit("# title\n\n" + "i" * 2100, ks[-5:], 6, prompts.POINT_CONTENT_CHARS)
    assert c.findings(THREAD, lambda t: ks, _prompt(content)) == []


@pytest.mark.parametrize("comments, content", [
    (_comments(5), "anything"),
    ([], "anything"),
    (_comments(5) + [{"id": 6, "body": " "}], "anything"),
    (_comments(6), "x (comments could not be read: ReadTimeout)"),
])
def test_what_cannot_be_measured_is_not_a_zero(comments, content):
    with pytest.raises(c.Unlesbar):
        c.findings(THREAD, lambda t: comments, _prompt(content))


def test_main_says_unreadable_without_a_token(monkeypatch, capsys):
    monkeypatch.setattr(c.gh, "token", lambda: "")
    assert c.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")


def test_main_says_unreadable_when_github_does_not_answer(monkeypatch, capsys):
    def down(*a, **k):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(c.gh, "token", lambda: "unused")
    monkeypatch.setattr(c.httpx, "get", down)
    assert c.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")
