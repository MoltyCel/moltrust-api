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

- what a reply may state: a paragraph of a published page, word for word,
  followed by one question (criterion 3).

The model call, the checks and the send stay in ambassador.py, in the one
reply path ("Ein Antwortpfad, nicht zwei", CLAUDE.md).
"""
from __future__ import annotations

import html
import json
import math
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

OUR_AUTHOR = "moltrust-agent"

# Off since 23.12.2026 (decision Lars). The two replies the backlog sent on
# 22.12. quoted a paragraph of our pages and did not answer the comment. The
# normal run on current comments is not affected. While this is False, `due`
# is False, also with force, and no run file is written.
ENABLED = False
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

# After the first answer of the model, at most this many new ones per comment
# and run.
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
    if not ENABLED:
        return False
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


# ── criterion 3: a statement is a paragraph of a published page ──
#
# Until 22.12.2026 the model wrote the reply and a second call looked for the
# page behind every sentence. The runs of 20. and 21.12. sent none of their
# sixteen drafts: the drafter argued with the comment, which no page does, named
# our products and ran long. Now the model writes no statement. It picks one
# paragraph of a published page, or none, and writes one question. The
# statement is the paragraph word for word, so its source is known, and a
# question needs no page (strict reading, ops issue comment 7887185466).

PARAGRAPH_WORDS = (14, 70)
MAX_CANDIDATES = 6
QUESTION_WORDS = 30

# What the run file names as source of a reply that states nothing.
NO_STATEMENT = "keine Aussage, nur Rückfrage"

_NOT_CONTENT = re.compile(r"(?is)<(script|style|nav|footer|header|pre|table)\b[^>]*>.*?</\1>")
_PARAGRAPH = re.compile(r"(?is)<(p|li)\b[^>]*>(.*?)</\1>")

# A paragraph that opens on a reference to something before it, or points at
# something on its own page, cannot stand alone under a comment. Nor can one a
# post wrote in the first person about its author.
_OPENS_ON_REFERENCE = re.compile(
    r"^(this|that|these|those|it|its|they|their|there|such|same|both|but|and|so|or|also|"
    r"neither|none|either|then|not|use (it|them|both)|under the|chapter|what every|"
    r"a likely answer|call that)\b", re.I)
_POINTS_AT_PAGE = re.compile(
    r"\b(above|below|here|today|yesterday|click|paste|pick yours|see the|"
    r"this (page|post|section|list|version|column|example|table))\b|[↗→]", re.I)
_FIRST_PERSON = re.compile(r"\bI\b")
# Route and file references of the developer pages, and the captions of their
# pickers: nothing one says to a person in a thread.
_REFERENCE_DOC = re.compile(r"\b(GET|POST|PUT|DELETE)\b|(?<![\w.])/[a-z_.{]|\b[Pp]ick\b")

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


def page_paragraphs(pages: dict[str, str]) -> list[tuple[str, str]]:
    """(url, text) of every <p> and <li> in the raw pages, as a reader sees it.

    A paragraph that stands on more than one page is the site frame and is left
    out, as are navigation, header, footer, code blocks and tables.
    """
    on: dict[str, set[str]] = {}
    rows: list[tuple[str, str]] = []
    for url, raw in pages.items():
        for _, inner in _PARAGRAPH.findall(_NOT_CONTENT.sub(" ", raw or "")):
            text = " ".join(html.unescape(re.sub(r"(?s)<[^>]+>", " ", inner)).split())
            text = re.sub(r" ([.,;:?!)])", r"\1", text).replace("( ", "(")
            on.setdefault(text, set()).add(url)
            rows.append((url, text))
    return [(u, t) for u, t in dict.fromkeys(rows) if len(on[t]) == 1]


def quotable(paragraphs: list[tuple[str, str]],
             passes: Callable[[str], bool]) -> list[tuple[str, str]]:
    """The paragraphs a reply may quote.

    `passes` is the gate a reply has to clear. A paragraph on a price, a date
    or another criterion-4 topic is left out, so that quoting never turns a
    reply into one Lars has to send.
    """
    low, high = PARAGRAPH_WORDS
    return [(url, text) for url, text in paragraphs
            if low <= len(text.split()) <= high
            and text.endswith((".", '."', ".”"))
            and not _OPENS_ON_REFERENCE.match(text)
            and not _POINTS_AT_PAGE.search(text)
            and not _FIRST_PERSON.search(text)
            and not _REFERENCE_DOC.search(text)
            and not hold_reason("", text)
            and passes(text)]


def candidates(paragraphs: list[tuple[str, str]], query: str,
               k: int = MAX_CANDIDATES) -> list[tuple[str, str]]:
    """The paragraphs sharing the most words with `query`, rare words weighing more.

    A paragraph sharing no word is never offered.
    """
    toks = [_tokens(text) for _, text in paragraphs]
    df: dict[str, int] = {}
    for ts in toks:
        for t in ts:
            df[t] = df.get(t, 0) + 1
    want = _tokens(query)
    n = len(paragraphs) or 1
    scored = []
    for i, ts in enumerate(toks):
        score = sum(math.log(1 + n / df[t]) for t in ts & want)
        if score > 0:
            scored.append((-score, i))
    return [paragraphs[i] for _, i in sorted(scored)[:k]]


COMPOSE_INSTRUCTION = """You prepare a reply to a comment on Moltbook. You get
the comment and numbered paragraphs from published pages. You write no statement
of your own. Do two things.

1. "pick": the number of the one paragraph that speaks to the main point of the
   comment. A paragraph that only shares a word with the comment does not speak
   to it. If none does, answer null.
2. "question": one question to the author about the main point of their comment,
   at most 25 words, starting with How, What, Which, Where, When, Who, Does, Do,
   Is, Are, Can or Would. One sentence. No statement before it, no premise, no
   praise, no product or company name, no dash, no semicolon.

Answer with JSON only, no prose: {"pick": 2, "question": "..."}"""


def compose_request(title: str, comment_text: str, offered: list[tuple[str, str]]) -> str:
    numbered = "\n\n".join(f"{i}. {text}" for i, (_, text) in enumerate(offered, 1))
    return (f"Post title: {title}\n\nComment:\n{comment_text}\n\n"
            f"Paragraphs:\n{numbered or '(none, answer null)'}")


def parse_composition(answer: str | None, offered: int) -> tuple[int | None, str] | None:
    """(pick, question) from the model's answer, or None if unusable.

    A pick that is not one of the offered numbers counts as no pick.
    """
    m = re.search(r"\{.*\}", answer or "", re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    question = data.get("question")
    if not isinstance(question, str) or not question.strip():
        return None
    pick = data.get("pick")
    if type(pick) is not int or not 1 <= pick <= offered:
        pick = None
    return pick, " ".join(question.split())


_QUESTION_START = re.compile(
    r"^(how|what|which|where|when|who|whose|does|do|did|is|are|can|could|would|will|"
    r"has|have)\b", re.I)


def question_problems(question: str) -> list[str]:
    """Why this is not one plain question. A statement would have no page."""
    q = (question or "").strip()
    problems = []
    if not q.endswith("?") or q.count("?") != 1:
        problems.append("Frage: genau ein Fragezeichen am Ende")
    if re.search(r"[.!;:]\s|[—–]| - ", q):
        problems.append("Frage: mehr als ein Satz oder ein Einschub")
    if not _QUESTION_START.match(q):
        problems.append("Frage: beginnt nicht mit einem Fragewort")
    if len(q.split()) > QUESTION_WORDS:
        problems.append(f"Frage: über {QUESTION_WORDS} Wörter")
    return problems


# The scan's rule against a rhetorical question as opener reads any text that
# starts on a question. A reply that is one question and nothing else answers
# nothing of its own, so there is no rhetorical opener in it. Only that finding
# is set aside, only for a reply question_problems found nothing on, and the
# scan line says so.
OPENER_RULE = "g1x_rhetorical_opener"
OPENER_NOTE = (f"{OPENER_RULE} nicht angewandt: die Antwort ist eine einzelne "
               "Rückfrage, kein Aufmacher")


def without_opener_finding(problems: list[str]) -> list[str]:
    return [p for p in problems if not p.startswith(OPENER_RULE)]


def compose(paragraph: str | None, question: str) -> str:
    return f"{paragraph}\n\n{question}" if paragraph else question


def retry_note(problems: list[str]) -> str:
    """What the next call is told about the refused answer."""
    found = list(dict.fromkeys(p.strip()[:140] for p in problems if p.strip()))
    return ("\n\nOur checks refused your last answer for: "
            + " | ".join(found[:4] or ["?"]) + ". Answer again without these faults.")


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


# Replies sent before the challenge of a comment was answered stay hidden; their
# codes expired after five minutes. The guard starts with the first run after.
VERIFIED_SINCE = "2026-12-23T00:00:00Z"


def _status_in(tree: list[dict], comment_id: str) -> str | None:
    for c in tree:
        if c.get("id") == comment_id:
            return c.get("verification_status") or ""
        found = _status_in(c.get("replies") or [], comment_id)
        if found is not None:
            return found
    return None


def unpublished(records: list[dict],
                get_json: Callable[..., dict | None]) -> tuple[int, int] | None:
    """(replies Moltbook has not published, replies asked about), or None if unreadable.

    Asks Moltbook's own listing. The run file says what we believe we sent,
    and believed it for six months while nothing was published.
    """
    sent = [e for rec in records for e in rec.get("beantwortet") or []
            if (e.get("gesendet") or "") >= VERIFIED_SINCE]
    trees: dict[str, list[dict]] = {}
    bad = 0
    for e in sent:
        post_id = e.get("post_id")
        if post_id not in trees:
            rows = _paged(get_json, f"/posts/{post_id}/comments", "comments",
                          sort="new", limit=100)
            if rows is None:
                return None
            trees[post_id] = rows
        bad += _status_in(trees[post_id], e.get("antwort_id")) != "verified"
    return bad, len(sent)


def _public_get(path: str, **params) -> dict | None:
    """The public listing, no key: what anyone else is served."""
    import httpx  # only this command needs it
    try:
        r = httpx.get(f"https://www.moltbook.com/api/v1{path}", params=params,
                      headers={"User-Agent": "moltrust-backlog-check"}, timeout=30)
        return r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


def main(argv: list[str] | None = None) -> int:
    """`--check-stall`: prints moltbook-backlog-stalled=<n> runs=<m>.
    `--check-published`: prints moltbook-replies-unpublished=<n> checked=<m>.

    Stuck at STALL_RUNS or more, or when the newest run that counted its
    quotable paragraphs found none. Exit 1 when stuck, exit 2 with UNREADABLE when a run file
    cannot be read or there is none, so a backlog that stopped writing never
    reads as a pass.
    """
    import argparse
    ap = argparse.ArgumentParser()
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--check-stall", action="store_true")
    what.add_argument("--check-published", action="store_true")
    ap.add_argument("--dir", type=Path, default=None)
    args = ap.parse_args(argv)
    recs = read_records(args.dir)
    if not recs:
        print("UNREADABLE: no readable backlog run file")
        return 2
    if args.check_published:
        got = unpublished(recs, _public_get)
        if got is None:
            print("UNREADABLE: a thread could not be read from Moltbook")
            return 2
        print(f"moltbook-replies-unpublished={got[0]} checked={got[1]} "
              f"ok={int(got[0] == 0)}")
        return int(got[0] != 0)
    n = stalled(recs)
    counted = [r["absaetze"] for r in recs if r.get("absaetze") is not None]
    quotes = counted[-1] if counted else None
    stuck = int(n >= STALL_RUNS or quotes == 0)
    print(f"moltbook-backlog-stalled={n} runs={len(recs)} stuck={stuck} "
          f"absaetze={'-' if quotes is None else quotes}")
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
