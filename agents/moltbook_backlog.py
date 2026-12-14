"""The backlog of comments addressed to moltrust-agent that never got a reply.

Ops MOLTBOOK-ANTWORT-1210. On 13.12.2026 the public Moltbook API showed 913
comments addressed to this account without a visible reply, almost all of them
older than the fourteen days `ambassador.py run` reads. Lars decided on
10.12.2026 that they are answered, and on 14.12.2026 (moltrust-security #31,
comment 7691645759) that the Ambassador does it, inside its own daily limit
(path A). This module holds the parts of that which need no key and no model:

- which comments count as addressed to us and as answered, the same rule the
  survey in ~/Downloads/moltbook-antwort-1210 used,
- the list of open ones, oldest first, read from the public API,
- which drafts must not be sent without Lars (criterion 4: a commitment, a
  price, a date, an unpublished revision, a usage figure),
- the run file the Mac fetches: ~/moltbook-rueckstand/<date>/lauf.json.

The reply itself, its checks and the send stay in ambassador.py, in the one
reply path ("Ein Antwortpfad, nicht zwei", CLAUDE.md).
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

OUR_AUTHOR = "moltrust-agent"
MENTION = re.compile(r"@moltrust[-_]agent\b", re.I)

# One backlog run a day, late, so it takes only what the day's new comments
# left under comment_gate.DAILY_MAX. The 30-minute run decides; the first run
# at or after this hour with room left does the backlog.
BACKLOG_HOUR_UTC = 20

# The normal run reads fourteen days back (ambassador.THREAD_LOOKBACK_DAYS).
# Anything newer is its job; the backlog starts where its window ends, so the
# two never draft for the same comment.
MIN_AGE_DAYS = 14

# A comment the backlog could not answer after this many runs is left alone.
MAX_TRIES = 3

# Per run, so one day cannot spend a hundred model calls or hand Lars a wall of
# drafts. Measured on 14.12.2026: 295 of the 915 open comments touch a
# criterion-4 topic on their own text, so held drafts would otherwise fill a
# run before a single reply goes out.
MAX_DRAFTS_PER_RUN = 8
MAX_HELD_PER_RUN = 3

# Pages of 100. 395 own posts on 14.12.2026, so 400 pages of posts is a
# ceiling that stops a cursor loop, not a limit on the backlog.
PAGE_CAP = 400

OUT_DIR = Path(os.environ.get("MOLTBOOK_BACKLOG_DIR", Path.home() / "moltbook-rueckstand"))


# ── which comment is ours to answer ──

def author_of(comment: dict) -> str:
    return ((comment or {}).get("author") or {}).get("name") or ""


def addressed(comment: dict, parent: dict | None) -> str | None:
    """How a comment in one of our threads is addressed to us, or None.

    top-level: directly under our post. reply-to-us: under one of our comments.
    mention: names @moltrust-agent anywhere in the thread.
    """
    if author_of(comment) == OUR_AUTHOR or comment.get("is_deleted"):
        return None
    if parent is None:
        return "top-level"
    if author_of(parent) == OUR_AUTHOR:
        return "reply-to-us"
    if MENTION.search(comment.get("content") or ""):
        return "mention"
    return None


def answered(comment: dict) -> bool:
    """A direct reply from us sits under it. Deeper replies do not count."""
    return any(author_of(k) == OUR_AUTHOR for k in comment.get("replies") or [])


def open_in_thread(post: dict, tree: list[dict]) -> list[dict]:
    """Every comment in one thread that is addressed to us and has no reply.

    Each item carries the whole thread, flattened in reading order, for the
    thread context of the draft.
    """
    out: list[dict] = []
    flat: list[dict] = []

    def walk(nodes: list[dict], parent: dict | None) -> None:
        for c in nodes:
            flat.append(c)
            kind = addressed(c, parent)
            if kind and not answered(c):
                out.append({"post": post, "comment": c, "kind": kind,
                            "parent_id": parent.get("id") if parent else None,
                            "thread": flat})
            walk(c.get("replies") or [], c)

    walk(tree, None)
    return out


def _stamp(s: str | None) -> datetime | None:
    try:
        when = datetime.fromisoformat((s or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _paged(get_json: Callable[..., dict | None], path: str, key: str, **params) -> list[dict] | None:
    rows, cursor = [], None
    for _ in range(PAGE_CAP):
        q = dict(params)
        if cursor:
            q["cursor"] = cursor
        data = get_json(path, **q)
        if not isinstance(data, dict):
            return None
        rows += data.get(key) or []
        cursor = data.get("next_cursor")
        # /posts sends next_cursor only, /comments sends has_more too
        # (CLAUDE.md, "Zwei Paginierungsformen"). Stop when there is no cursor.
        if not cursor or data.get("has_more") is False:
            return rows
    return None


def collect(get_json: Callable[..., dict | None], now: datetime | None = None) -> dict:
    """The open backlog, oldest first, from the public listing.

    `get_json(path, **params)` is ambassador.moltbook_get bound to a client.
    Returns {"open": [...], "complete": bool}. A thread that cannot be read
    makes the result incomplete; the run still answers from what it has and
    says so in the run file.
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=MIN_AGE_DAYS)
    posts = _paged(get_json, "/posts", "posts", author=OUR_AUTHOR, sort="new", limit=100)
    if posts is None:
        return {"open": [], "complete": False, "threads": 0}
    found: list[dict] = []
    complete = True
    for p in posts:
        tree = _paged(get_json, f"/posts/{p['id']}/comments", "comments", sort="old", limit=100)
        if tree is None:
            complete = False
            continue
        for item in open_in_thread(p, tree):
            when = _stamp(item["comment"].get("created_at"))
            if when is not None and when < cutoff:
                found.append(item)
    found.sort(key=lambda i: i["comment"].get("created_at") or "")
    return {"open": found, "complete": complete, "threads": len(posts)}


def thread_link(post_id: str, comment_id: str) -> str:
    return f"https://www.moltbook.com/post/{post_id}#{comment_id}"


# ── criterion 4: what only Lars sends ──

# Read over the comment and the draft together. A draft that answers a price
# question without naming a price still answers a price question.
HOLD_RULES: tuple[tuple[str, re.Pattern], ...] = (
    ("Preis", re.compile(
        r"\b(price|pricing|priced|cost|costs|fee|fees|tariff|subscription|plan|tier|"
        r"how much|usdc|per (call|request|month|year)|paid|pay for|charge[sd]?|discount|"
        r"free tier|credits?)\b|[$€£]\s?\d", re.I)),
    ("Termin", re.compile(
        r"\b(when will|when do you|when does|when is|eta|roadmap|timeline|deadline|"
        r"release date|launch(es|ing)? (on|in|by)|next (week|month|quarter|year)|"
        r"by (q[1-4]|january|february|march|april|may|june|july|august|september|"
        r"october|november|december|end of)|q[1-4] 20\d\d|20(2[7-9]|3\d))\b", re.I)),
    ("Zusage", re.compile(
        r"\b(will you|would you|can you (add|build|support|integrate|list|partner)|"
        r"could you (add|build|support|integrate|list|partner)|we will|we'll|"
        r"i will|i'll|promise|guarantee|commit(ment)? to|partner(ship)?|collaborat\w*|"
        r"integrate with (us|our)|sign up for|pilot|onboard us|dm me|reach out)\b", re.I)),
    ("unveröffentlichte Fassung", re.compile(
        r"\b(unpublished|unreleased|upcoming (version|revision|release|draft)|"
        r"next (version|revision|draft)|not yet published|working draft|"
        r"internal draft|forthcoming (version|revision|draft))\b", re.I)),
    ("Zahl zur Nutzung", re.compile(
        r"\b(how many (agents|users|customers|calls|requests|dids|credentials|"
        r"registrations)|number of (agents|users|customers|calls|requests|dids)|"
        r"active (agents|users)|adoption|traction|user base|customers?|"
        r"monthly (calls|users)|daily (calls|users)|volume|revenue)\b", re.I)),
)


def hold_reason(comment_text: str, draft: str) -> str | None:
    """The criterion-4 category a draft touches, or None."""
    text = f"{comment_text or ''}\n{draft or ''}"
    hits = [name for name, rx in HOLD_RULES if rx.search(text)]
    return ", ".join(hits) if hits else None


# ── state between runs ──

def bstate(state: dict) -> dict:
    b = state.setdefault("backlog", {})
    b.setdefault("held", {})
    b.setdefault("tries", {})
    b.setdefault("excluded", {})
    return b


def due(state: dict, now: datetime | None = None, force: bool = False) -> bool:
    now = now or datetime.now(timezone.utc)
    if bstate(state).get("ran_on") == now.strftime("%Y-%m-%d"):
        return False
    return force or now.hour >= BACKLOG_HOUR_UTC


def settled(state: dict, cid: str) -> bool:
    """Held for Lars, excluded by the relevance filter, or tried too often."""
    b = bstate(state)
    return (cid in b["held"] or cid in b["excluded"]
            or int(b["tries"].get(cid, 0)) >= MAX_TRIES)


def note_try(state: dict, cid: str) -> None:
    t = bstate(state)["tries"]
    t[cid] = int(t.get(cid, 0)) + 1


def mark_ran(state: dict, now: datetime | None = None) -> None:
    bstate(state)["ran_on"] = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d")


# ── the run file ──

def new_record(now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    return {"gestartet": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "beendet": None,
            "offen": None, "vollstaendig": None, "faeden": None, "hinweis": "",
            "beantwortet": [], "zurueckgehalten": [], "ausgeschlossen": 0,
            "nicht_gesendet": []}


def write_record(record: dict, now: datetime | None = None, out_dir: Path | None = None) -> Path:
    """Write <out_dir>/<date>/lauf.json, atomically. The Mac reads only whole files."""
    now = now or datetime.now(timezone.utc)
    record["beendet"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    day = (out_dir or OUT_DIR) / now.strftime("%Y-%m-%d")
    day.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=day, prefix=".lauf.", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(record, f, ensure_ascii=False, indent=1)
    target = day / "lauf.json"
    os.replace(tmp, target)
    return target


# ── criterion 3: every statement on a published page ──

CITE_INSTRUCTION = """You check a short reply against the published pages
quoted below. For every sentence of the reply, find the page that states what
the sentence asserts. A sentence that asks a question or only restates the
comment it answers needs no page.

Answer with JSON only, no prose, in this form:
{"sources": ["<url>", ...], "unsupported": ["<sentence>", ...]}

"sources" lists each page URL you used, exactly as given. "unsupported" lists
every asserting sentence that none of the pages states. Use no knowledge of
your own."""


def parse_citation(answer: str | None, kb: dict[str, str]) -> tuple[list[str], list[str]] | None:
    """(sources, unsupported) from the model's answer, or None if unusable.

    A URL the pages do not contain is dropped: a source has to be one we fetched.
    """
    if not answer:
        return None
    m = re.search(r"\{.*\}", answer, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    srcs = [u for u in data.get("sources") or [] if isinstance(u, str) and u in kb]
    unsup = [s for s in data.get("unsupported") or [] if isinstance(s, str) and s.strip()]
    return list(dict.fromkeys(srcs)), unsup


def scan_line(passed: bool, problems: list[str]) -> str:
    """The line criterion 5 asks for, from the gate that ran over the text."""
    head = ("Sprachscan (agents/voice_gate.py nach docs/pre-send-scan.md, "
            "comment_gate.check_reply c0-c9)")
    if passed:
        return f"{head}: ohne Fund"
    return f"{head}: {len(problems)} Fund(e): " + "; ".join(p[:80] for p in problems[:4])
