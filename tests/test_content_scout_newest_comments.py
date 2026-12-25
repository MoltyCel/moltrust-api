"""The scout reads the newest comments of a thread, and a cut keeps them.

Until 2026-12-24 `pull_discovery` asked `/issues/{n}/comments` for
`sort=created&direction=desc`. GitHub does not know these parameters on that
endpoint and answers in ascending order, so a lead on a long thread rested on its
first five comments. The cuts to 12000 and 8000 characters then took the end of
the text, which is where the newest comment stands.

`_github` answers like the real endpoint: ascending, paged, Link header, unknown
parameters ignored. Every test reads the prompt, because that is what the model
sees.
"""
import httpx
import pytest

from workers.content_scout import prompts, pull

URL = "https://github.com/example/repo/issues/7"
API = "https://api.github.com/repos/example/repo/issues/7"


def _github(monkeypatch, bodies, issue_body="the issue text", count=None, status=200):
    comments = [{"id": i, "created_at": f"2026-10-{i:02d}T00:00:00Z",
                 "user": {"login": f"user{i}"}, "body": b}
                for i, b in enumerate(bodies, 1)]

    def answer(request):
        if str(request.url) == API:
            return httpx.Response(200, json={
                "title": "a thread", "body": issue_body,
                "comments": len(comments) if count is None else count})
        assert request.url.path == "/repos/example/repo/issues/7/comments"
        if status != 200:
            return httpx.Response(status, json={"message": "no"})
        size = int(request.url.params.get("per_page", 30))
        page = int(request.url.params.get("page", 1))
        headers = {}
        if page * size < len(comments):
            headers["Link"] = f'<{API}/comments?per_page={size}&page={page + 1}>; rel="next"'
        return httpx.Response(200, json=comments[(page - 1) * size:page * size],
                              headers=headers)

    client = httpx.Client
    monkeypatch.setattr(pull.httpx, "Client", lambda **kw: client(
        transport=httpx.MockTransport(answer), **kw))


def _prompt():
    content = pull.pull_discovery(URL, "unused")
    return prompts.point_user("discovery", URL, "a thread", content, "example/repo#7")


def _shown(prompt, n):
    return [i for i in range(1, n + 1) if f"comment-{i:02d}." in prompt]


@pytest.mark.parametrize("n", [1, 4, 5, 6, 9, 10, 11, 31])
def test_the_prompt_carries_the_newest_five_comments(monkeypatch, n):
    _github(monkeypatch, [f"comment-{i:02d}." for i in range(1, n + 1)])
    prompt = _prompt()
    assert _shown(prompt, n) == list(range(1, n + 1))[-5:]
    places = [prompt.index(f"comment-{i:02d}.") for i in _shown(prompt, n)]
    assert places == sorted(places)


def test_a_comment_written_after_the_count_was_read_is_included(monkeypatch):
    _github(monkeypatch, [f"comment-{i:02d}." for i in range(1, 12)], count=10)
    assert _shown(_prompt(), 11) == [7, 8, 9, 10, 11]


def test_a_thread_without_comments_is_its_issue(monkeypatch):
    _github(monkeypatch, [])
    prompt = _prompt()
    assert "the issue text" in prompt
    assert "comment" not in prompt


def test_a_cut_drops_the_older_comments_first(monkeypatch):
    _github(monkeypatch, [f"comment-{i:02d}." + "x" * 2500 + f"end-{i:02d}"
                          for i in range(1, 9)])
    prompt = _prompt()
    assert "comment-08." in prompt and "end-08" in prompt
    assert "comment-07." in prompt and "end-07" in prompt
    assert "comment-04." not in prompt
    assert "the issue text" in prompt


def test_a_long_issue_does_not_push_the_newest_comment_out(monkeypatch):
    _github(monkeypatch, [f"comment-{i:02d}." for i in range(1, 8)],
            issue_body="opening words " + "x" * 60000)
    prompt = _prompt()
    assert "opening words" in prompt
    assert _shown(prompt, 7) == [3, 4, 5, 6, 7]


def test_a_long_newest_comment_keeps_its_beginning_and_the_issue(monkeypatch):
    _github(monkeypatch, ["comment-01.", "comment-02." + "x" * 60000])
    prompt = _prompt()
    assert "the issue text" in prompt
    assert "comment-02." in prompt


def test_a_long_older_comment_is_cut_into_the_room_that_is_left(monkeypatch):
    _github(monkeypatch, ["comment-01." + "x" * 60000, "comment-02."])
    prompt = _prompt()
    assert _shown(prompt, 2) == [1, 2]
    assert prompt.rstrip().endswith("comment-02.")


def test_comments_that_could_not_be_read_are_named(monkeypatch):
    _github(monkeypatch, ["comment-01."], status=502)
    prompt = _prompt()
    assert "the issue text" in prompt
    assert "comments could not be read" in prompt
