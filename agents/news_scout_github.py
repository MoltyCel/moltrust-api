"""GitHub as a source of the News Scout: gists of watched authors, issues and
discussions of watched repositories (ops NEWS-SCOUT-GITHUB-QUELLE-1223).

Google News does not list gists or threads, and gists have no feed: the cases
by aeoess for personal-agent-protocol#128 (15.12.2026) never reached a digest.

The lists are in config/news_scout_github.yaml. Everything is read through
GitHub's GraphQL API, because the REST API has no documented endpoint for
discussions and returns pull requests among the issues. Fields used, from
https://docs.github.com/en/graphql/reference (read 24.12.2026): User.gists,
Repository.issues with filterBy.since, Repository.discussions.

One request reads one source. A source that could not be read, or not in full,
is returned as an error next to the items, never as an empty list alone.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

import httpx

API = "https://api.github.com/graphql"
CONFIG_FILE = Path(__file__).resolve().parent.parent / "config" / "news_scout_github.yaml"
PAGE_SIZE = 50
NUMBERS = ("max_requests", "pages_per_source", "min_comments", "per_source")
# The digest shows 120 characters of a title. Titles are cut here, so the topic
# filter and scripts/news_scout_digest_check.py read the same text.
TITLE_LENGTH = 120

_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
_REPO = re.compile(r"[A-Za-z0-9-]+/[\w.-]+")
_THREAD_LINK = re.compile(r"^https://github\.com/([\w.-]+/[\w.-]+)/(?:issues|discussions)/\d+$")
_GIST_LINK = re.compile(r"^https://gist\.github\.com/([\w-]+)/[0-9a-f]+(?:#[\w-]+)?$")

_GISTS = """query($login: String!, $first: Int!, $after: String) {
  user(login: $login) { login
    gists(first: $first, after: $after, privacy: PUBLIC,
          orderBy: {field: UPDATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes { name description isPublic updatedAt files(limit: 20) { name } } } } }"""

_NODE = """pageInfo { hasNextPage endCursor }
      nodes { number title createdAt updatedAt author { __typename login }
              comments { totalCount } }"""
_THREADS = """query($owner: String!, $name: String!, $since: DateTime!, $first: Int!,
      $issuesAfter: String, $discussionsAfter: String,
      $issues: Boolean!, $discussions: Boolean!) {
  repository(owner: $owner, name: $name) { nameWithOwner isPrivate
    issues(first: $first, after: $issuesAfter, filterBy: {since: $since},
           orderBy: {field: UPDATED_AT, direction: DESC}) @include(if: $issues) {
      %s }
    discussions(first: $first, after: $discussionsAfter,
                orderBy: {field: UPDATED_AT, direction: DESC}) @include(if: $discussions) {
      %s } } }""" % (_NODE, _NODE)


class GithubConfigError(RuntimeError):
    """config/news_scout_github.yaml is missing or malformed."""


class SourceError(Exception):
    """One source could not be read, or not in full. The run goes on."""


class Stop(Exception):
    """No further request in this run: budget used, token refused, rate limit."""


# ── Config ──────────────────────────────────────────────────────────────────


def load_config(path: Path | None = None) -> dict:
    import yaml

    path = Path(path or CONFIG_FILE)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as e:
        raise GithubConfigError(f"GitHub list unreadable: {path}: {e}") from e
    if not isinstance(data, dict):
        raise GithubConfigError(f"GitHub list is not a mapping: {path}")
    for key in NUMBERS:
        value = data.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise GithubConfigError(f"{key} must be a whole number from 1: {path}")
    for key in ("authors", "repos", "protocols", "topics"):
        if not isinstance(data.get(key), list) or not data[key]:
            raise GithubConfigError(f"GitHub list without {key!r}: {path}")
    ignore = data.get("ignore_authors") or []
    if not isinstance(ignore, list):
        raise GithubConfigError(f"ignore_authors is not a list: {path}")
    for login in data["authors"] + ignore:
        if not isinstance(login, str) or not _LOGIN.fullmatch(login):
            raise GithubConfigError(f"no GitHub login: {login!r}")
    for entry in data["repos"]:
        if not isinstance(entry, dict) or not _REPO.fullmatch(str(entry.get("repo", ""))) \
                or not isinstance(entry.get("all", False), bool):
            raise GithubConfigError(f"no repository entry (repo: owner/name, all: true): {entry!r}")
    return {
        **{key: data[key] for key in NUMBERS},
        "authors": list(data["authors"]),
        "repos": {e["repo"]: e.get("all", False) for e in data["repos"]},
        "ignore": {login.lower() for login in ignore},
        "protocols": _phrases(data["protocols"]),
        "topics": _phrases(data["topics"]),
    }


def _phrases(entries: list) -> re.Pattern:
    """Whole words, where "-" and "_" end a word: "x402-flow.md" names x402. An
    entry in capitals matches as written, the others in either case."""
    phrases = [str(e or "").strip() for e in entries]
    if not all(phrases):
        raise GithubConfigError("empty entry under protocols or topics")
    escaped = sorted((re.escape(p) if p.isupper() else f"(?i:{re.escape(p)})" for p in phrases),
                     key=len, reverse=True)
    return re.compile(rf"(?<![^\W_])(?:{'|'.join(escaped)})(?![^\W_])")


# ── Relevance ───────────────────────────────────────────────────────────────


def relevant(title: str, link: str, conf: dict) -> bool:
    """True for a gist of a watched author that names a protocol or topic, and
    for a thread of a watched repository that names a topic, or any thread if
    the entry says `all`. Reads title and link only, so the digest check can
    repeat it. A negated phrase counts: a thread "no signature check on
    webhooks" is about signatures."""
    m = _GIST_LINK.match(link)
    if m:
        return (m.group(1).lower() in {a.lower() for a in conf["authors"]}
                and bool(conf["protocols"].search(title) or conf["topics"].search(title)))
    m = _THREAD_LINK.match(link)
    if not m:
        return False
    repos = {r.lower(): everything for r, everything in conf["repos"].items()}
    everything = repos.get(m.group(1).lower())
    if everything is None:
        return False
    return everything or bool(conf["topics"].search(title))


def score(item: dict, conf: dict) -> int:
    """Order within the section. A gist updated in the window is a new text; an
    old thread with many comments is mostly known, so comments count little."""
    value = 5
    if item.get("gh_author", "").lower() in {a.lower() for a in conf["authors"]}:
        value += 4
    if item.get("gh_new"):
        value += 3
    return value + min(item.get("gh_comments", 0), 20) // 10


def order(items: list[dict], conf: dict) -> list[dict]:
    """By score, newest first among equals, and at most `per_source` lines of
    one author or repository before the other sources had their turn."""
    ranked = sorted(items, key=lambda i: (i["_score"], i["published"]), reverse=True)
    first, rest = [], []
    taken: dict[str, int] = {}
    for item in ranked:
        source = item["gh_source"]
        taken[source] = taken.get(source, 0) + 1
        (first if taken[source] <= conf["per_source"] else rest).append(item)
    return first + rest


# ── Reading ─────────────────────────────────────────────────────────────────


class _Client:
    """Sends the queries and counts them. Raises Stop at max_requests."""

    def __init__(self, token: str, max_requests: int, user_agent: str):
        self.max_requests = max_requests
        self.used = 0
        self._headers = {"Authorization": f"Bearer {token}", "User-Agent": user_agent}

    def query(self, query: str, variables: dict) -> dict:
        if self.used >= self.max_requests:
            raise Stop("budget")
        self.used += 1
        try:
            resp = httpx.post(API, json={"query": query, "variables": variables},
                              headers=self._headers, timeout=20.0)
        except httpx.HTTPError as e:
            raise SourceError(type(e).__name__) from e
        if resp.status_code in (401, 403, 429):
            # bad token or rate limit: the next source gets the same answer
            raise Stop(str(resp.status_code))
        if resp.status_code != 200:
            raise SourceError(str(resp.status_code))
        try:
            body = resp.json()
        except ValueError as e:
            raise SourceError("json") from e
        errors = body.get("errors") if isinstance(body, dict) else [{}]
        if errors:
            # GraphQL answers 200 with errors, some of them next to partial data
            kind = str(errors[0].get("type") or "graphql")
            if kind == "RATE_LIMITED":
                raise Stop(kind)
            raise SourceError(kind)
        return body.get("data") or {}


def _time(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _title(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", text or "")
    return re.sub(r"\s+", " ", text).strip()[:TITLE_LENGTH].strip()


def _more(connection: dict, since: datetime) -> bool:
    """True if the next page can still hold entries updated since `since`."""
    nodes = connection["nodes"]
    return bool(connection["pageInfo"]["hasNextPage"] and nodes
                and _time(nodes[-1]["updatedAt"]) >= since)


def _read_gists(client: _Client, login: str, since: datetime, conf: dict, out: list[dict]) -> None:
    after = None
    for _ in range(conf["pages_per_source"]):
        user = client.query(_GISTS, {"login": login, "first": PAGE_SIZE, "after": after}).get("user")
        if not user:
            raise SourceError("NOT_FOUND")
        gists = user["gists"]
        for g in gists["nodes"]:
            if _time(g["updatedAt"]) < since or not g["isPublic"]:
                continue
            files = [f["name"] for f in g["files"] or []]
            title = _title(g["description"]) or (files[0] if files else g["name"])
            out.append({
                # The time of the update is part of the link: a new version is
                # news, and the cache of sent links would hide it otherwise. A
                # thread shows once.
                "title": title, "link": f"https://gist.github.com/{login}/{g['name']}"
                                        f"#updated-{re.sub('[-:]', '', g['updatedAt'])}",
                "published": g["updatedAt"], "source": "GitHub",
                "summary": f"Gist von {login}: {', '.join(files)}",
                "gh_source": login, "gh_author": login, "gh_comments": 0, "gh_new": True,
            })
        if not _more(gists, since):
            return
        after = gists["pageInfo"]["endCursor"]
    raise SourceError("pages")


def _read_threads(client: _Client, repo: str, since: datetime, conf: dict, out: list[dict]) -> None:
    owner, name = repo.split("/", 1)
    after = {"issues": None, "discussions": None}
    want = {"issues": True, "discussions": True}
    for _ in range(conf["pages_per_source"]):
        data = client.query(_THREADS, {
            "owner": owner, "name": name, "since": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "first": PAGE_SIZE, "issuesAfter": after["issues"],
            "discussionsAfter": after["discussions"], **want}).get("repository")
        if not data:
            raise SourceError("NOT_FOUND")
        if data["isPrivate"]:
            # the token reads our private repositories; none belongs in a digest
            raise SourceError("private")
        if data["nameWithOwner"].lower() != repo.lower():
            raise SourceError(f"renamed to {data['nameWithOwner']}")
        for kind, label in (("issues", "Issue"), ("discussions", "Diskussion")):
            if not want[kind]:
                continue
            for n in data[kind]["nodes"]:
                item = _thread(n, repo, kind, label, since, conf)
                if item:
                    out.append(item)
            want[kind] = _more(data[kind], since)
            after[kind] = data[kind]["pageInfo"]["endCursor"]
        if not any(want.values()):
            return
    raise SourceError("pages")


def _thread(n: dict, repo: str, kind: str, label: str, since: datetime, conf: dict) -> dict | None:
    author = n["author"] or {}  # null for a deleted account
    login = author.get("login", "ghost")
    comments = n["comments"]["totalCount"]
    new = _time(n["createdAt"]) >= since
    if _time(n["updatedAt"]) < since or author.get("__typename") == "Bot" \
            or login.lower() in conf["ignore"]:
        return None
    if not new and comments < conf["min_comments"]:
        return None
    word = "Kommentar" if comments == 1 else "Kommentare"
    return {
        "title": _title(n["title"]) or f"{repo}#{n['number']}",
        "link": f"https://github.com/{repo}/{kind}/{n['number']}",
        "published": n["updatedAt"], "source": "GitHub",
        "summary": f"{label} {repo.split('/', 1)[1]}#{n['number']} von {login}, {comments} {word}",
        "gh_source": repo, "gh_author": login, "gh_comments": comments, "gh_new": new,
    }


def fetch(conf: dict, token: str, since: datetime, user_agent: str) -> tuple[list[dict], list[str]]:
    """(items, errors) of every watched source. Each entry in errors is one
    source that was not read in full: "github:<source>:<reason>"."""
    sources = [(login, _read_gists) for login in conf["authors"]]
    sources += [(repo, _read_threads) for repo in conf["repos"]]
    if not token:
        return [], [f"github:{name}:no token" for name, _ in sources]
    client = _Client(token, conf["max_requests"], user_agent)
    items: list[dict] = []
    errors: list[str] = []
    stopped = None
    for name, read in sources:
        if stopped:
            errors.append(f"github:{name}:{stopped}")
            continue
        try:
            read(client, name, since, conf, items)
        except SourceError as e:
            errors.append(f"github:{name}:{e}")
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            # an answer in another shape than the query asks for
            errors.append(f"github:{name}:shape {type(e).__name__}")
        except Stop as e:
            stopped = str(e)
            errors.append(f"github:{name}:{e}")
    print(f"  GitHub: {len(sources)} sources, {client.used} requests "
          f"(limit {client.max_requests}), {len(errors)} not read in full")
    for e in errors:
        print(f"  {e}")
    return items, errors
