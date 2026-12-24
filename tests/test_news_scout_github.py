"""ops NEWS-SCOUT-GITHUB-QUELLE-1223: GitHub gists, issues and discussions as a
News Scout source. Lists in a file, a limit on requests per run, no source that
fails in silence. The test case itself is in test_news_scout_github_case.py.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
import yaml

from agents import news_scout as ns
from agents import news_scout_github as github
from scripts import news_scout_digest_check as check

NOW = datetime(2026, 12, 23, 17, 0, tzinfo=timezone.utc)
SINCE = NOW - timedelta(hours=48)
PAP = "personal-agent-protocol/personal-agent-protocol"
GIST_ID = "0cdb83b0ba1d9a46f6c196214cc59e8b"


def stamp(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def conf(**over) -> dict:
    """The shipped topics with a short list of sources."""
    c = github.load_config()
    c.update({"authors": ["aeoess"], "repos": {PAP: True, "x402-foundation/x402": False},
              "ignore": {"moltycel"}, "max_requests": 40, "pages_per_source": 3,
              "min_comments": 10, "per_source": 2})
    c.update(over)
    return c


def gist(description="Cases for PAP #128", hours_ago=1.0, name=GIST_ID, files=("cases.json",)):
    return {"name": name, "description": description, "isPublic": True,
            "updatedAt": stamp(hours_ago), "files": [{"name": f} for f in files]}


def thread(number=1, title="Payment receipts", created=5.0, updated=1.0, author="someone",
           kind="User", comments=0):
    return {"number": number, "title": title, "createdAt": stamp(created),
            "updatedAt": stamp(updated), "comments": {"totalCount": comments},
            "author": {"__typename": kind, "login": author} if author else None}


def page(nodes, more=False):
    return {"pageInfo": {"hasNextPage": more, "endCursor": "c"}, "nodes": list(nodes)}


@pytest.fixture
def api(monkeypatch):
    """A GitHub that answers from two dicts and records every request."""
    class Api:
        gists: dict = {}
        issues: dict = {}
        discussions: dict = {}
        requests: list = []
        reply = None

        def fetch(self, c, token="test-token"):
            return github.fetch(c, token, SINCE, "test")

    a = Api()
    a.gists, a.issues, a.discussions, a.requests = {}, {}, {}, []

    def post(url, **kw):
        v = kw["json"]["variables"]
        a.requests.append((url, v, kw["headers"]))
        if a.reply is not None:
            answer = a.reply(v)
            if answer is not None:
                return answer
        if "login" in v:
            return httpx.Response(200, json={"data": {"user": {
                "login": v["login"], "gists": a.gists.get(v["login"], page([]))}}})
        repo = f"{v['owner']}/{v['name']}"
        data = {"nameWithOwner": repo, "isPrivate": False}
        if v["issues"]:
            data["issues"] = a.issues.get(repo, page([]))
        if v["discussions"]:
            data["discussions"] = a.discussions.get(repo, page([]))
        return httpx.Response(200, json={"data": {"repository": data}})

    monkeypatch.setattr(httpx, "post", post)
    return a


@pytest.fixture(autouse=True)
def clean():
    ns.reset_watchlist()
    ns.FETCH_ERRORS.clear()
    yield
    ns.reset_watchlist()
    ns.FETCH_ERRORS.clear()


# ── The list is a file ──────────────────────────────────────────────────────


def test_shipped_list_loads_and_fits_the_request_limit():
    c = github.load_config()
    assert "aeoess" in c["authors"] and PAP in c["repos"]
    # one request per source, and room for second pages
    assert len(c["authors"]) + len(c["repos"]) <= 0.75 * c["max_requests"]


def test_a_new_author_and_repo_need_only_a_line_in_the_file(tmp_path, monkeypatch, api):
    data = yaml.safe_load(github.CONFIG_FILE.read_text(encoding="utf-8"))
    data["authors"].append("new-author")
    data["repos"].append({"repo": "new-org/new-protocol", "all": True})
    path = tmp_path / "news_scout_github.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    monkeypatch.setattr(github, "CONFIG_FILE", path)
    api.gists["new-author"] = page([gist("Delegation vectors")])
    api.issues["new-org/new-protocol"] = page([thread(7, "Session handling")])
    monkeypatch.setenv("MOLTYCEL_GH_TOKEN", "test-token")
    monkeypatch.setattr(ns, "LOOKBACK_HOURS", 24 * 365 * 100)
    links = {i["link"] for i in ns.fetch_topic({"name": ns.GITHUB_TOPIC, "keywords": [], "feeds": []})}
    assert any(link.startswith(f"https://gist.github.com/new-author/{GIST_ID}") for link in links)
    assert "https://github.com/new-org/new-protocol/issues/7" in links


@pytest.mark.parametrize("change", [
    {"authors": []}, {"repos": None}, {"topics": [""]}, {"protocols": None},
    {"max_requests": 0}, {"max_requests": True}, {"per_source": "2"},
    {"authors": ["not a login"]}, {"repos": ["owner/name"]}, {"repos": [{"repo": "name"}]},
    {"repos": [{"repo": "owner/name", "all": "yes please"}]},
    {"ignore_authors": "MoltyCel"}, {"ignore_authors": [7]},
])
def test_a_malformed_list_stops_the_run(tmp_path, change):
    data = yaml.safe_load(github.CONFIG_FILE.read_text(encoding="utf-8"))
    data.update(change)
    path = tmp_path / "list.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(github.GithubConfigError):
        github.load_config(path)


def test_a_missing_list_stops_the_run(tmp_path):
    with pytest.raises(github.GithubConfigError):
        github.load_config(tmp_path / "absent.yaml")


# ── Limit on requests, failures ─────────────────────────────────────────────


def test_the_request_limit_holds_and_the_rest_is_reported(api):
    c = conf(authors=["a", "b", "c"], max_requests=2)
    _, errors = api.fetch(c)
    assert len(api.requests) == 2
    assert errors == ["github:c:budget", f"github:{PAP}:budget",
                      "github:x402-foundation/x402:budget"]


def test_second_pages_count_against_the_limit(api):
    api.gists["aeoess"] = page([gist()], more=True)
    _, errors = api.fetch(conf(max_requests=2, repos={PAP: True}))
    assert len(api.requests) == 2
    assert errors == ["github:aeoess:budget", f"github:{PAP}:budget"]


def test_more_pages_than_allowed_is_reported(api):
    api.issues[PAP] = page([thread()], more=True)
    items, errors = api.fetch(conf(repos={PAP: True}))
    assert len(api.requests) == 1 + 3
    assert errors == [f"github:{PAP}:pages"]
    assert items  # what was read stays


def test_no_second_page_once_the_window_is_passed(api):
    api.gists["aeoess"] = page([gist(), gist(hours_ago=100, name="ab")], more=True)
    items, errors = api.fetch(conf(repos={}))
    assert len(api.requests) == 1 and errors == [] and len(items) == 1


@pytest.mark.parametrize("code", [401, 403, 429])
def test_refused_token_or_rate_limit_ends_the_run_at_once(api, code):
    api.reply = lambda v: httpx.Response(code, json={})
    items, errors = api.fetch(conf())
    assert items == [] and len(api.requests) == 1
    assert len(errors) == 3 and all(e.endswith(f":{code}") for e in errors)


@pytest.mark.parametrize("answer,reason", [
    (httpx.Response(502, text="bad gateway"), "502"),
    (httpx.Response(200, text="<html>"), "json"),
    (httpx.Response(200, json={"data": {"user": None}, "errors": [{"type": "NOT_FOUND"}]}),
     "NOT_FOUND"),
    (httpx.Response(200, json={"data": {"user": None}}), "NOT_FOUND"),
    (httpx.Response(200, json={"data": {"user": {"login": "aeoess"}}}), "shape KeyError"),
])
def test_one_broken_source_does_not_hide_the_others(api, answer, reason):
    api.reply = lambda v: answer if "login" in v else None
    api.issues[PAP] = page([thread()])
    items, errors = api.fetch(conf())
    assert errors == [f"github:aeoess:{reason}"]
    assert [i["link"] for i in items] == [f"https://github.com/{PAP}/issues/1"]


def test_network_error_is_reported_without_details(api):
    def reply(v):
        raise httpx.ConnectError("secret-looking detail")
    api.reply = reply
    _, errors = api.fetch(conf(repos={}))
    assert errors == ["github:aeoess:ConnectError"]


def test_without_token_nothing_is_asked_and_every_source_is_reported(api):
    items, errors = api.fetch(conf(), token="")
    assert items == [] and api.requests == []
    assert len(errors) == 3 and all(e.endswith(":no token") for e in errors)


def test_a_private_or_renamed_repository_gives_no_items(api):
    for data, reason in (({"nameWithOwner": PAP, "isPrivate": True}, "private"),
                         ({"nameWithOwner": "x/y", "isPrivate": False}, "renamed to x/y")):
        body = {**data, "issues": page([thread()]), "discussions": page([])}
        api.reply = lambda v, b=body: httpx.Response(200, json={"data": {"repository": b}})
        items, errors = api.fetch(conf(authors=[], repos={PAP: True}))
        assert items == [] and errors == [f"github:{PAP}:{reason}"]


def test_unread_sources_stand_in_the_digest():
    assert "GitHub:" not in ns.format_telegram({})
    ns.FETCH_ERRORS.extend(["429", "github:aeoess:budget", f"github:{PAP}:budget"])
    assert "GitHub: 2 Quellen nicht vollständig gelesen (budget)" in ns.format_telegram({})


# ── What counts ─────────────────────────────────────────────────────────────


def test_a_gist_outside_the_window_or_without_a_topic_stays_out(api):
    api.gists["aeoess"] = page([gist(), gist("Holiday photos", name="ab"),
                                gist("Not about anything here", name="cd"),
                                gist(hours_ago=49, name="ef")])
    items, _ = api.fetch(conf(repos={}))
    assert [i["link"].rsplit("/", 1)[1].split("#")[0] for i in items] == [GIST_ID, "ab", "cd"]
    assert [ns.keep_item(i, ns.GITHUB_TOPIC) for i in items] == [True, False, False]


def test_a_gist_without_description_shows_its_first_file(api):
    api.gists["aeoess"] = page([gist(None, files=("x402-flow.md",))])
    items, _ = api.fetch(conf(repos={}))
    assert items[0]["title"] == "x402-flow.md"
    assert ns.keep_item(items[0], ns.GITHUB_TOPIC)


def test_a_new_version_of_a_gist_shows_again_and_the_same_version_does_not(api):
    def shown(hours_ago, sent):
        api.gists["aeoess"] = page([gist(hours_ago=hours_ago)])
        items, _ = api.fetch(conf(repos={}))
        kept, _ = ns.select_items({"name": ns.GITHUB_TOPIC}, items, cutoff=SINCE, sent=sent,
                                  seen_urls=set())
        return {ns.url_key(i["link"]) for i in kept}

    first = shown(20, set())
    assert len(first) == 1
    assert shown(20, first) == set()
    assert len(shown(2, first)) == 1


def test_threads_new_ones_and_busy_old_ones_no_bots_none_of_ours(api):
    api.issues[PAP] = page([
        thread(1, created=5),
        thread(2, created=500, comments=9),
        thread(3, created=500, comments=10),
        thread(4, author="dependabot", kind="Bot"),
        thread(5, author="MoltyCel"),
        thread(6, author=None),
        thread(7, created=500, updated=49, comments=90),
    ])
    api.discussions[PAP] = page([thread(8)])
    items, _ = api.fetch(conf(authors=[]))
    assert [i["link"].rsplit("/", 2)[1:] for i in items] == [
        ["issues", "1"], ["issues", "3"], ["issues", "6"], ["discussions", "8"]]


def test_the_protocol_name_alone_is_no_topic_in_its_own_repository():
    c = conf()
    link = "https://github.com/x402-foundation/x402/issues/9"
    assert not github.relevant("Showcase: x402 print shop", link, c)
    assert github.relevant("Signed delivery receipts for x402", link, c)
    # every thread of a repository marked `all`, none of an unlisted one
    assert github.relevant("Session handling", f"https://github.com/{PAP}/issues/9", c)
    assert not github.relevant("Payment receipts", "https://github.com/a/b/issues/9", c)
    assert not github.relevant("PAP cases", f"https://gist.github.com/other/{GIST_ID}", c)


@pytest.mark.parametrize("title,hit", [
    ("Agent did not respond to task", False),   # the verb, no identifier
    ("Resolve a DID in the agent card", True),
    ("Swatches for product option values", False),
    ("DPoP-bound tokens", True),
    ("Webhooks arrive with no signature check", True),  # negated, still the topic
])
def test_topics_of_a_mixed_repository(title, hit):
    link = "https://github.com/x402-foundation/x402/issues/9"
    assert github.relevant(title, link, conf()) is hit


def test_different_issues_with_similar_titles_stay_two_lines(api):
    api.issues[PAP] = page([
        thread(1, "Cart mandate signature verification fails in Python SDK"),
        thread(2, "Intent mandate signature verification missing in Kotlin SDK")])
    items, _ = api.fetch(conf(authors=[]))
    kept, dropped = ns.select_items({"name": ns.GITHUB_TOPIC}, items, cutoff=SINCE, sent=set(),
                                    seen_urls=set())
    assert len(kept) == 2 and dropped == 0


def test_a_travel_agent_sample_in_a_watched_repository_stays(api):
    api.issues[PAP] = page([thread(1, "Travel agent sample: intent mandate rejected")])
    items, _ = api.fetch(conf(authors=[]))
    assert ns.keep_item(items[0], ns.GITHUB_TOPIC)
    digest = ns.format_telegram({ns.GITHUB_TOPIC: items})
    assert check.off_filter(check.last_digest(digest.split("\n"))[1]) == []


def test_a_fresh_gist_comes_before_a_busy_old_thread_and_no_source_fills_the_section():
    c = conf()

    def item(source, author, new, comments, n):
        i = {"title": f"receipts {n}", "published": stamp(n), "gh_source": source,
             "gh_author": author, "gh_new": new, "gh_comments": comments}
        return {**i, "_score": github.score(i, c), "n": n}

    items = [item(PAP, "x", False, 300, 1), item("aeoess", "aeoess", True, 0, 2),
             item("aeoess", "aeoess", True, 0, 3), item("aeoess", "aeoess", True, 0, 4),
             item(PAP, "y", True, 0, 5)]
    assert [i["n"] for i in github.order(items, c)] == [2, 3, 5, 1, 4]


# ── Digest check ────────────────────────────────────────────────────────────


def test_the_digest_check_reads_the_section_like_the_scout(api):
    api.gists["aeoess"] = page([gist("Run record - 14 agree - mandate vectors " + "x" * 200)])
    api.issues[PAP] = page([thread(3, "Consider <b>Gusto</b> & others - as a design partner")])
    items, _ = api.fetch(conf())
    digest = ns.format_telegram({ns.GITHUB_TOPIC: items})
    day, shown = check.last_digest(digest.split("\n"))
    assert [section for section, _ in shown] == ["GitHub", "GitHub"]
    assert check.off_filter(shown) == []
    foreign = [("GitHub", {"title": "Anything", "source": "", "link": "https://github.com/a/b/issues/1"})]
    assert [kind for kind, _, _ in check.off_filter(foreign)] == ["github"]
