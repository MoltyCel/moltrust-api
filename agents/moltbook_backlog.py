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
import math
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

# A comment is left alone after this many attempts. An attempt is a draft that
# passed every check (scan, content rule, sources) and was then held, withheld
# by post_reply or refused by Moltbook. A draft our own checks refused is not
# an attempt: from 14. to 19.12.2026 all 48 drafts failed our checks, none
# reached Moltbook, and three failed runs dropped 16 comments for good
# (ops MOLTBOOK-ANTWORT-1210, 20.12.2026).
MAX_TRIES = 3

# How long a backlog reply is asked to be. The gate allows 150 words
# (comment_gate.MAX_COMMENT_WORDS); at least 21 of the 48 drafts of 14.-19.12.
# ran to 151-215, so the request asks for less than the gate allows.
TARGET_WORDS = 110

# After the first draft and an optional cut for length, at most this many new
# drafts per comment and run.
MAX_REDRAFTS = 2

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
    """The backlog part of the Ambassador state.

    `attempts` counts attempts in the sense of MAX_TRIES. `drafted` counts the
    runs a comment was drafted in, whatever came of it, and only orders the
    queue. Until 20.12.2026 a single `tries` counter did both and counted every
    draft; its values move to `drafted` once, so the comments it gave up on
    come back into the queue.
    """
    b = state.setdefault("backlog", {})
    b.setdefault("held", {})
    b.setdefault("excluded", {})
    b.setdefault("attempts", {})
    drafted = b.setdefault("drafted", {})
    for cid, n in (b.pop("tries", None) or {}).items():
        drafted[cid] = max(int(drafted.get(cid, 0)), int(n))
    return b


def due(state: dict, now: datetime | None = None, force: bool = False) -> bool:
    now = now or datetime.now(timezone.utc)
    if bstate(state).get("ran_on") == now.strftime("%Y-%m-%d"):
        return False
    return force or now.hour >= BACKLOG_HOUR_UTC


def settled(state: dict, cid: str) -> bool:
    """Held for Lars, excluded by the relevance filter, or attempted too often."""
    b = bstate(state)
    return (cid in b["held"] or cid in b["excluded"]
            or int(b["attempts"].get(cid, 0)) >= MAX_TRIES)


def note_try(state: dict, cid: str) -> None:
    """One attempt: a draft passed every check and was held or not taken."""
    t = bstate(state)["attempts"]
    t[cid] = int(t.get(cid, 0)) + 1


def note_drafted(state: dict, cid: str) -> None:
    t = bstate(state)["drafted"]
    t[cid] = int(t.get(cid, 0)) + 1


def queue(state: dict, items: list[dict]) -> list[dict]:
    """The open items in drafting order: least drafted first, then oldest.

    Drafts that fail our checks no longer use up a comment, so without this the
    same eight oldest comments would take every run's drafts for ever.
    """
    drafted = bstate(state)["drafted"]
    return sorted(items, key=lambda i: int(drafted.get(i["comment"]["id"], 0)))


def length_only(problems: list[str]) -> bool:
    """Whether the gate refused a draft for its length and nothing else.

    Such a draft is cut first. A cut cannot repair any other finding, and it
    keeps the opening sentence, so a repeated opening (c8) is not cut either.
    """
    return bool(problems) and all(p.startswith("c4 ") for p in problems)


def unsupported_note(sentences: list[str]) -> str:
    """The redraft note after the source check found sentences no page states."""
    quoted = " | ".join(s.strip()[:160] for s in sentences[:4])
    return ("these sentences are not stated on any of the published pages: "
            f"{quoted}. Leave them out. Keep only what a page states, or ask the "
            "commenter one question instead. Do not judge their argument.")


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
the sentence asserts. Only a sentence that asks a question needs no page.
Every other sentence needs one, also a sentence that agrees with, judges or
sums up the comment's argument.

Answer with JSON only, no prose, in this form:
{"sources": ["<url>", ...], "unsupported": ["<sentence>", ...]}

"sources" lists each page URL you used, exactly as given. "unsupported" lists
every asserting sentence that none of the pages states. Use no knowledge of
your own."""


# What the drafter and the source check are shown of the pages. Until
# 21.12.2026 both saw reply_radar.kb_digest: the first 1200 characters of each
# page. Measured live that day, the eight pages hold 135 091 characters, and
# their first 1200 are the site banner and the navigation, on every page. The
# check could only confirm what the menu says; all eight drafts of 20.12.2026
# failed. So both now get the passages of the whole pages that share the most
# rare words with the comment (drafter) or with comment and reply (check).
PASSAGE_CHARS = 600
MAX_PASSAGES = 8

_TOKEN = re.compile(r"[a-z][a-z0-9-]{2,}")
_STOP = frozenset(
    "the and for are but not you your with this that what which who whom when where "
    "why how all any can has have had was were will would could should does did from "
    "into onto than then them they their there these those its it's our ours out over "
    "under about after before more most less very just only also such each other some "
    "one two being been here because while still even much many may might must shall "
    "his her him she he we us is a an of to in on at by or as be do so if no yes".split())


def _tokens(text: str) -> set[str]:
    return {t for t in _TOKEN.findall((text or "").lower()) if t not in _STOP}


def _chunks(text: str) -> list[str]:
    """The page text in passages of about PASSAGE_CHARS, cut at sentence ends."""
    out, cur = [], ""
    for s in re.split(r"(?<=[.!?])\s+", " ".join((text or "").split())):
        if cur and len(cur) + len(s) + 1 > PASSAGE_CHARS:
            out.append(cur)
            cur = ""
        cur = f"{cur} {s}".strip()
    if cur:
        out.append(cur)
    return out


# Six words in a row that stand on three or more pages are the site frame
# (banner, navigation, footer), not content. Measured 21.12.2026: without this,
# 7 of 200 passages selected for a broad query still carried the menu.
SHINGLE_WORDS = 6
SHINGLE_PAGES = 3


def strip_frame(kb: dict[str, str]) -> dict[str, str]:
    """Each page without the words its six-word runs share with two other pages."""
    words = {u: (t or "").split() for u, t in kb.items()}
    pages_of: dict[tuple, set[str]] = {}
    for u, ws in words.items():
        for i in range(len(ws) - SHINGLE_WORDS + 1):
            pages_of.setdefault(tuple(ws[i:i + SHINGLE_WORDS]), set()).add(u)
    frame = {g for g, us in pages_of.items() if len(us) >= SHINGLE_PAGES}
    out = {}
    for u, ws in words.items():
        drop = [False] * len(ws)
        for i in range(len(ws) - SHINGLE_WORDS + 1):
            if tuple(ws[i:i + SHINGLE_WORDS]) in frame:
                for j in range(i, i + SHINGLE_WORDS):
                    drop[j] = True
        out[u] = " ".join(w for w, d in zip(ws, drop) if not d)
    return out


def relevant_passages(kb: dict[str, str], query: str,
                      k: int = MAX_PASSAGES) -> list[tuple[str, str]]:
    """(url, passage) pairs from the whole pages, most relevant to `query` first.

    The site frame is taken out first (strip_frame), and a passage that still
    stands word for word on more than one page is left out. The rest is scored
    by the words it shares with the query, rare words weighing more. A passage
    sharing no word is never shown, so an empty result means the pages say
    nothing on it.
    """
    seen: dict[str, set[str]] = {}
    rows: list[tuple[str, str]] = []
    for url, text in strip_frame(kb).items():
        for ch in _chunks(text):
            seen.setdefault(ch, set()).add(url)
            rows.append((url, ch))
    rows = [(u, ch) for u, ch in dict.fromkeys(rows) if len(seen[ch]) == 1]
    toks = [_tokens(ch) for _, ch in rows]
    df: dict[str, int] = {}
    for ts in toks:
        for t in ts:
            df[t] = df.get(t, 0) + 1
    want = _tokens(query)
    n = len(rows) or 1
    scored = []
    for i, ((u, ch), ts) in enumerate(zip(rows, toks)):
        score = sum(math.log(1 + n / df[t]) for t in ts & want)
        if score > 0:
            scored.append((score, i, u, ch))
    scored.sort(key=lambda r: (-r[0], r[1]))
    return [(u, ch) for _, _, u, ch in scored[:k]]


def passages_digest(passages: list[tuple[str, str]]) -> str:
    """The passages in the form the drafter and the check read: URL, then text."""
    if not passages:
        return "(none of the published pages has a passage on this)"
    return "\n\n".join(f"--- {u}\n{ch}" for u, ch in passages)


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


# ── the guard: a backlog that drafts and never gets anything through ──

# Runs in a row with drafts and room, and not one reply sent or held. Three, so
# one bad evening stays quiet and the six evenings of 14.-19.12.2026 would have
# been reported on the 16th.
STALL_RUNS = 3


def stalled(records: list[dict]) -> int:
    """How many of the newest runs, in a row, drafted with room and got nothing through.

    `records` are lauf.json contents, oldest first. A run counts when it
    drafted (something in nicht_gesendet) and sent nothing and held nothing.
    A run without room or without a draft breaks the streak: it was quiet for
    a reason it states, not stuck.
    """
    streak = 0
    for rec in reversed(records):
        tried = bool(rec.get("nicht_gesendet"))
        through = bool(rec.get("beantwortet")) or bool(rec.get("zurueckgehalten"))
        if tried and not through:
            streak += 1
        else:
            break
    return streak


def read_records(out_dir: Path | None = None, days: int = 7) -> list[dict] | None:
    """The run files of the last `days` dates, oldest first, or None if one is unreadable."""
    base = out_dir or OUT_DIR
    recs = []
    for day in sorted(p for p in base.glob("20??-??-??") if p.is_dir())[-days:]:
        f = day / "lauf.json"
        if not f.exists():
            continue
        try:
            recs.append(json.loads(f.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            return None
    return recs


def main(argv: list[str] | None = None) -> int:
    """`--check-stall`: prints moltbook-backlog-stalled=<n> runs=<m>.

    Exit 1 at STALL_RUNS or more, exit 2 with UNREADABLE when a run file
    cannot be read or there is none, so a backlog that stopped writing never
    reads as a pass.
    """
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--check-stall", action="store_true", required=True)
    ap.add_argument("--dir", type=Path, default=None)
    args = ap.parse_args(argv)
    recs = read_records(args.dir)
    if not recs:
        print("UNREADABLE: no readable backlog run file")
        return 2
    n = stalled(recs)
    stuck = int(n >= STALL_RUNS)
    print(f"moltbook-backlog-stalled={n} runs={len(recs)} stuck={stuck}")
    return stuck


def scan_line(passed: bool, problems: list[str]) -> str:
    """The line criterion 5 asks for, from the gate that ran over the text."""
    head = ("Sprachscan (agents/voice_gate.py nach docs/pre-send-scan.md, "
            "comment_gate.check_reply c0-c9)")
    if passed:
        return f"{head}: ohne Fund"
    return f"{head}: {len(problems)} Fund(e): " + "; ".join(p[:80] for p in problems[:4])


if __name__ == "__main__":
    raise SystemExit(main())
