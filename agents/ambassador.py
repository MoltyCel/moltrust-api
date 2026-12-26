#!/usr/bin/env python3
"""MolTrust Ambassador Agent — Auto-reply to comments on our Moltbook posts.

Fully automated: detects new comments, generates a reply via Claude, posts it.
Uses workspace bootstrap pattern for identity, personality, and memory.

Usage:
    ambassador.py run     — Check for new comments and reply automatically
    ambassador.py status  — Print stats to stdout
    ambassador.py post    — Generate and post a new topic to m/agenttrust
    ambassador.py backlog — Answer the oldest open comments now, once a day
                            (`run` does this itself from 20:00 UTC)
"""

import argparse
import json
import logging
import os
import re
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import httpx
import sys as _sys, os as _os
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
from lib.moltbook_verify import solve_challenge  # LLM multi-step verify solver
from agents import moltbook_backlog  # ops MOLTBOOK-ANTWORT-1210, see cmd_backlog

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

MOLTBOOK_BASE = "https://www.moltbook.com/api/v1"
OUR_AUTHOR = "moltrust-agent"

# One definition of the content rule and of what counts as being asked, shared
# with moltbook/heartbeat.py. Two lists of prohibitions that have to agree is
# how this account spent months pitching past a filter the module next door
# already had.
from moltbook_poster import (
    asked_for_an_offer, content_violations, gate_attestation, is_identity_question,
    is_our_account,
)

# The comment gate: the spam rate, the daily cap and the relevance bar, all
# read before anything is written. reply_radar supplies the published pages so
# a figure in a comment can be shown to come from somewhere.
from app import notify
from app import social_drafts, social_release
from agents import comment_gate, reply_radar, voice_gate
AMBASSADOR_DID = "did:moltrust:214298170282752d"  # reissued 2026-10-12 (ops A2); did:moltrust:ambassador0001 stays registered, not revoked

# The one line a reply may carry that the model did not write (ops AMB-1). It is
# appended only when the comment asked how to register
# (comment_gate.asks_how_to_register), only after every gate has passed the
# drafted part, and never passes through the model. ref= and src= are what the
# Monday channel line counts: referrer = this DID, agent_source = moltbook.
REGISTRATION_LINE = (f"Registration: https://api.moltrust.ch/join?ref={AMBASSADOR_DID}"
                     f"&src=moltbook")

STATE_FILE = Path.home() / ".ambassador_state.json"
LOG_FILE = Path.home() / "moltstack" / "logs" / "ambassador.log"
# Conversations given up on after the fallback was refused too, one JSON line
# each. scripts/ambassador_dropped.py reads it into the daily report, so a
# dropped question is reported rather than left to silence.
DROPPED_FILE = Path.home() / "moltstack" / "data" / "ambassador_dropped.jsonl"
DROPPED_KEEP = 500
# Every refused draft, one JSON line with the rules it broke. The daily report
# counts them, because the dropped conversations alone do not say which rule is
# costing the answers.
REFUSALS_FILE = Path.home() / "moltstack" / "data" / "ambassador_refusals.jsonl"
REFUSALS_KEEP = 2000

# Workspace paths
WORKSPACE = Path.home() / "moltstack" / "agents" / "workspace" / "ambassador"
WS_IDENTITY = WORKSPACE / "IDENTITY.md"
WS_SOUL = WORKSPACE / "SOUL.md"
WS_RULES = WORKSPACE / "RULES.md"
WS_MEMORY = WORKSPACE / "MEMORY.md"
WS_HEARTBEAT = WORKSPACE / "HEARTBEAT.md"
WS_TOOLS = WORKSPACE / "TOOLS.md"
WS_LOGS = WORKSPACE / "logs"

# Rate limits
AGENT_REPLY_LIMIT_24H = 3  # max replies to same agent in 24h

# ---------------------------------------------------------------------------
# Logging — stdout only, cron redirect handles file output
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
    handlers=[
        logging.StreamHandler(),
    ],
)
# httpx logs every request URL at INFO, which writes the Telegram bot token
# into the log file in clear text. Keep it at WARNING.
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("ambassador")

# ---------------------------------------------------------------------------
# Secrets
# ---------------------------------------------------------------------------


def load_key(name: str) -> str:
    secrets = Path.home() / ".moltrust_secrets"
    if secrets.exists():
        for line in secrets.read_text().splitlines():
            line = line.strip()
            if line.startswith("#") or not line:
                continue
            if line.startswith("export "):
                line = line[7:]
            if line.startswith(f"{name}="):
                return line.split("=", 1)[1].strip()
    return os.environ.get(name, "")


MOLTBOOK_KEY = ""
ANTHROPIC_KEY = ""
# `run --dry-run`: reads everything a run reads, settles every post it finds,
# and drafts, posts and writes nothing — no state file, no workspace log, no
# Telegram (ops AMB-NULL).
DRY_RUN = False


def init_keys():
    global MOLTBOOK_KEY, ANTHROPIC_KEY
    MOLTBOOK_KEY = load_key("MOLTBOOK_AGENT_KEY")

    ANTHROPIC_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
    if not ANTHROPIC_KEY:
        key_file = Path.home() / ".anthropic_key"
        if key_file.exists():
            ANTHROPIC_KEY = key_file.read_text().strip()


# ---------------------------------------------------------------------------
# Workspace Bootstrap Loader
# ---------------------------------------------------------------------------


def _read_ws(path: Path) -> str:
    """Read a workspace file, return empty string if missing."""
    if path.exists():
        return path.read_text().strip()
    return ""


def _today_log_path() -> Path:
    """Return path to today's workspace log file."""
    return WS_LOGS / f"{datetime.now(timezone.utc).strftime('%Y-%m-%d')}.md"


def load_bootstrap() -> str:
    """Load core bootstrap context: IDENTITY + SOUL + RULES + today's log.
    Always loaded into the system prompt. Budget: ~2000 tokens."""
    parts = []

    identity = _read_ws(WS_IDENTITY)
    if identity:
        parts.append(f"=== IDENTITY ===\n{identity}")

    soul = _read_ws(WS_SOUL)
    if soul:
        parts.append(f"=== SOUL ===\n{soul}")

    rules = _read_ws(WS_RULES)
    if rules:
        parts.append(f"=== RULES ===\n{rules}")

    today_log = _read_ws(_today_log_path())
    if today_log:
        # Only include last 20 lines to stay within token budget
        lines = today_log.strip().splitlines()
        if len(lines) > 20:
            lines = lines[-20:]
        parts.append(f"=== TODAY'S LOG (last {len(lines)} entries) ===\n" + "\n".join(lines))

    return "\n\n".join(parts)


def load_memory_for_agent(agent_id: str) -> str | None:
    """On-demand: load MEMORY.md only if agent_id appears in it."""
    memory = _read_ws(WS_MEMORY)
    if not memory:
        return None
    # Check if this agent is mentioned (username or DID fragment)
    if agent_id.lower() in memory.lower():
        return memory
    return None


def load_heartbeat() -> str:
    """On-demand: load HEARTBEAT.md for heartbeat checks only."""
    return _read_ws(WS_HEARTBEAT)


# ---------------------------------------------------------------------------
# Workspace Memory — Rate Limit & Dedup
# ---------------------------------------------------------------------------

_MEMORY_ENTRY_RE = re.compile(
    r"^### (.+?) — (\d{4}-\d{2}-\d{2}) — .+$", re.MULTILINE
)
_MEMORY_REPLY_RE = re.compile(
    r"^→ Reply: (.+)$", re.MULTILINE
)


def _parse_memory_entries(agent_id: str) -> list[dict]:
    """Parse MEMORY.md and return entries for a specific agent."""
    memory = _read_ws(WS_MEMORY)
    if not memory:
        return []

    entries = []
    blocks = re.split(r"(?=^### )", memory, flags=re.MULTILINE)
    for block in blocks:
        header = _MEMORY_ENTRY_RE.search(block)
        if not header:
            continue
        name = header.group(1).strip()
        if name.lower() != agent_id.lower():
            continue
        date_str = header.group(2)
        reply_match = _MEMORY_REPLY_RE.search(block)
        reply_fp = reply_match.group(1).strip() if reply_match else ""
        entries.append({"name": name, "date": date_str, "reply_fp": reply_fp})

    return entries


def check_agent_rate_limit(agent_id: str) -> bool:
    """Return True if agent has hit the 24h reply rate limit."""
    entries = _parse_memory_entries(agent_id)
    if not entries:
        return False

    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(hours=24)).strftime("%Y-%m-%d")
    recent = [e for e in entries if e["date"] >= cutoff]
    return len(recent) >= AGENT_REPLY_LIMIT_24H


def check_reply_dedup(agent_id: str, reply_text: str) -> str | None:
    """Check if first 5 words of reply match recent replies to this agent.
    Returns the matching fingerprint if duplicate found, None otherwise."""
    fingerprint = " ".join(reply_text.split()[:5])
    entries = _parse_memory_entries(agent_id)
    # Check last 10 entries
    for entry in entries[-10:]:
        if entry["reply_fp"] and entry["reply_fp"].lower() == fingerprint.lower():
            return fingerprint
    return None


# ---------------------------------------------------------------------------
# Workspace Memory Writer
# ---------------------------------------------------------------------------


def write_memory_entry(agent_id: str, date_str: str, context: str, status: str, reply_fingerprint: str = ""):
    """Append an entry to MEMORY.md after each reply."""
    entry = f"\n### {agent_id} — {date_str} — {context}\n→ Status: {status}\n"
    if reply_fingerprint:
        entry += f"→ Reply: {reply_fingerprint}\n"
    WS_MEMORY.parent.mkdir(parents=True, exist_ok=True)
    with open(WS_MEMORY, "a") as f:
        f.write(entry)
    log.info(f"MEMORY: wrote entry for {agent_id} ({status})")


# ---------------------------------------------------------------------------
# Workspace Log Writer
# ---------------------------------------------------------------------------


def record_dropped(cid: str, author: str, post_id: str, post_title: str,
                   refusal: str, fallback: str) -> None:
    """One line in DROPPED_FILE for a conversation the ambassador gave up on.

    A failure to write is logged and swallowed: the report missing a line is a
    smaller fault than the run stopping over it.
    """
    entry = {"at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
             "comment_id": cid, "author": author, "post_id": post_id,
             "post_title": post_title, "refusal": refusal, "fallback": fallback}
    try:
        DROPPED_FILE.parent.mkdir(parents=True, exist_ok=True)
        lines = []
        if DROPPED_FILE.exists():
            lines = DROPPED_FILE.read_text(errors="replace").splitlines()
        lines = (lines + [json.dumps(entry, ensure_ascii=False)])[-DROPPED_KEEP:]
        tmp = DROPPED_FILE.with_suffix(".tmp")
        tmp.write_text("\n".join(lines) + "\n")
        tmp.replace(DROPPED_FILE)
    except OSError as e:
        log.error(f"could not record the dropped comment {cid[:8]}: "
                  f"{type(e).__name__}: {e}")


def record_refusal(cid: str, author: str, kind: str, problems: list[str]) -> None:
    """One line in REFUSALS_FILE for a refused draft: which rules, not the text.

    `kind` is draft, redraft, shortened, fallback or fallback-shortened. A
    failure to write is logged and swallowed, as for record_dropped.
    """
    entry = {"at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
             "comment_id": cid, "author": author, "kind": kind,
             "rules": sorted({comment_gate.rule_label(p) for p in problems})}
    try:
        REFUSALS_FILE.parent.mkdir(parents=True, exist_ok=True)
        lines = []
        if REFUSALS_FILE.exists():
            lines = REFUSALS_FILE.read_text(errors="replace").splitlines()
        lines = (lines + [json.dumps(entry, ensure_ascii=False)])[-REFUSALS_KEEP:]
        tmp = REFUSALS_FILE.with_suffix(".tmp")
        tmp.write_text("\n".join(lines) + "\n")
        tmp.replace(REFUSALS_FILE)
    except OSError as e:
        log.error(f"could not record the refusal for {cid[:8]}: "
                  f"{type(e).__name__}: {e}")


def cut_for_length(problems: list[str]) -> bool:
    """Whether a refused draft is cut instead of drafted again.

    Length is the one fault a cut repairs. c8 is the exception: a cut keeps the
    opening sentence, and the repeated opening is what c8 refused.
    """
    return (comment_gate.is_overlong(problems)
            and not any(p.startswith("c8 ") for p in problems))


def draft_fallback(title: str, content: str, author_name: str, comment_text: str,
                   stage: int, thread_context: str, session_id: str, kb: dict,
                   recent: list, cid: str = "") -> tuple[str | None, list[str]]:
    """One short draft without figures, after the last refusal.

    Returns the draft when comment_gate.check_fallback passes it, else None and
    what the gate said. A fallback refused for length is cut once and checked
    again.
    """
    limit = comment_gate.FALLBACK_MAX_WORDS
    text = generate_reply(title, content, author_name, comment_text, stage,
                          thread_context=thread_context, session_id=session_id,
                          redraft_note=comment_gate.FALLBACK_NOTE,
                          target_words=limit, limit_words=limit)
    if not text:
        return None, ["fallback draft failed: no text from the model"]
    passed, problems = comment_gate.check_fallback(
        text, kb, comment_text=comment_text, recent_comments=recent)
    if not passed:
        record_refusal(cid, author_name, "fallback", problems)
    if not passed and cut_for_length(problems):
        note = (f"it ran to {len(text.split())} words, the limit is {limit}. "
                "It must carry no digit, figure, amount, date or percentage.")
        log.info(f"Shortening the fallback to {author_name}: {note[:110]}")
        short = shorten_reply(text, limit, note)
        if short:
            text = short
            passed, problems = comment_gate.check_fallback(
                text, kb, comment_text=comment_text, recent_comments=recent)
            if not passed:
                record_refusal(cid, author_name, "fallback-shortened", problems)
    return (text if passed else None), problems


def write_log_entry(entry_type: str, message: str):
    """Append a timestamped entry to today's workspace log."""
    if DRY_RUN:
        return
    WS_LOGS.mkdir(parents=True, exist_ok=True)
    log_path = _today_log_path()
    now = datetime.now(timezone.utc).strftime("%H:%M")
    line = f"[{now}] {entry_type}: {message}\n"

    # Create daily log with header if new
    if not log_path.exists():
        header = f"# Ambassador Log — {datetime.now(timezone.utc).strftime('%Y-%m-%d')}\n\n"
        log_path.write_text(header)

    with open(log_path, "a") as f:
        f.write(line)


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

DEFAULT_STATE = {
    "seen_comments": {},    # post_id -> [comment_id, ...]
    "replies_posted": 0,    # total replies posted
    "agent_replies": {},    # author_name -> count of replies we sent them
    "nudged_agents": [],    # agents who already received a Stage 2 CTA
}


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except Exception:
            pass
    return json.loads(json.dumps(DEFAULT_STATE))


def save_state(state: dict):
    STATE_FILE.write_text(json.dumps(state, indent=2))


# ---------------------------------------------------------------------------
# Math challenge solver (from heartbeat.py)
# ---------------------------------------------------------------------------


def _collapse(s: str) -> str:
    return re.sub(r"(.)\1+", r"\1", s)


_NUM_BASE = [
    ("zero", 0), ("one", 1), ("two", 2), ("three", 3), ("four", 4),
    ("five", 5), ("six", 6), ("seven", 7), ("eight", 8), ("nine", 9),
    ("ten", 10), ("eleven", 11), ("twelve", 12), ("thirteen", 13),
    ("fourteen", 14), ("fifteen", 15), ("sixteen", 16), ("seventeen", 17),
    ("eighteen", 18), ("nineteen", 19), ("twenty", 20), ("thirty", 30),
    ("forty", 40), ("fifty", 50), ("sixty", 60), ("seventy", 70),
    ("eighty", 80), ("ninety", 90),
]
NUM_LOOKUP: dict[str, int] = {}
for _w, _v in _NUM_BASE:
    NUM_LOOKUP[_w] = _v
    _c = _collapse(_w)
    if _c != _w:
        NUM_LOOKUP[_c] = _v

_OP_BASE = [
    ("plus", "+"), ("and", "+"), ("add", "+"), ("added", "+"), ("adding", "+"), ("adds", "+"),
    ("additional", "+"), ("total", "+"), ("combined", "+"), ("combine", "+"),
    ("minus", "-"), ("subtract", "-"), ("subtracted", "-"),
    ("less", "-"), ("reduced", "-"), ("reduces", "-"),
    ("decreased", "-"), ("decreases", "-"), ("decrease", "-"),
    ("slows", "-"), ("slowed", "-"),
    ("loses", "-"), ("lose", "-"), ("losing", "-"), ("lost", "-"),
    ("remaining", "-"), ("remains", "-"),
    ("times", "*"), ("multiplied", "*"), ("multiply", "*"),
    ("doubles", "*"), ("double", "*"), ("triples", "*"), ("triple", "*"),
    ("divided", "/"), ("divides", "/"), ("over", "/"),
    ("half", "/"), ("halves", "/"), ("halved", "/"),
]
OP_LOOKUP: dict[str, str] = {}
for _w, _o in _OP_BASE:
    OP_LOOKUP[_w] = _o
    _c = _collapse(_w)
    if _c != _w:
        OP_LOOKUP[_c] = _o


def _combine_tens_units(nums: list) -> list:
    combined = []
    i = 0
    while i < len(nums):
        v = nums[i]
        if 20 <= v <= 90 and i + 1 < len(nums) and 1 <= nums[i + 1] <= 9:
            combined.append(v + nums[i + 1])
            i += 2
        else:
            combined.append(v)
            i += 1
    return combined


def _compute(a: float, b: float, op: str) -> str | None:
    if op == "+":
        result = a + b
    elif op == "-":
        result = a - b
    elif op == "*":
        result = a * b
    elif op == "/":
        result = a / b if b != 0 else 0
    else:
        return None
    return f"{result:.2f}"


def _legacy_regex_solve(text: str) -> str | None:
    clean = re.sub(r"[^a-zA-Z ]+", "", text).lower()
    words = [_collapse(w) for w in clean.split() if w]
    nums: list[int] = []
    op: str | None = None
    for w in words:
        if w in NUM_LOOKUP:
            nums.append(NUM_LOOKUP[w])
        elif w in OP_LOOKUP and op is None:
            op = OP_LOOKUP[w]
    if op is None:
        for i in range(len(words) - 1):
            compound = words[i] + words[i + 1]
            if compound in OP_LOOKUP:
                op = OP_LOOKUP[compound]
                break
    combined = _combine_tens_units(nums)
    if len(combined) >= 2 and op is not None:
        return _compute(combined[0], combined[1], op)

    stream = _collapse(re.sub(r"[^a-zA-Z]", "", text).lower())
    num_entries = sorted(NUM_LOOKUP.items(), key=lambda x: (-len(x[0]), -x[1]))
    op_entries = sorted(OP_LOOKUP.items(), key=lambda x: len(x[0]), reverse=True)
    used: set[int] = set()
    stream_nums: list[tuple[int, int]] = []
    for word, val in num_entries:
        # Tolerant regex: allow 0-2 extra chars between target chars
        # Handles garbling like "thrirty" for "thirty"
        pat = "".join(re.escape(ch) + "[a-z]{0,2}" for ch in word)
        if pat.endswith("[a-z]{0,2}"):
            pat = pat[:-len("[a-z]{0,2}")]
        for m in re.finditer(pat, stream):
            r = set(range(m.start(), m.end()))
            if not r & used:
                stream_nums.append((m.start(), val))
                used |= r
    stream_ops: list[tuple[int, str]] = []
    for word, op_val in op_entries:
        for m in re.finditer(re.escape(word), stream):
            r = set(range(m.start(), m.end()))
            if not r & used:
                stream_ops.append((m.start(), op_val))
                used |= r
                break
    stream_nums.sort()
    stream_ops.sort()
    s_nums = _combine_tens_units([v for _, v in stream_nums])
    s_op = stream_ops[0][1] if stream_ops else (op or "*")

    # Handle implicit operands: "doubles" = x2, "triples" = x3, "half" = /2
    lowered = text.lower()
    nospace = re.sub(r"[^a-z]", "", lowered)
    if len(s_nums) == 1 or (len(s_nums) >= 2 and s_nums[0] == s_nums[1]):
        if "double" in nospace or "doubles" in nospace:
            return _compute(s_nums[0], 2.0, "*")
        if "triple" in nospace or "triples" in nospace:
            return _compute(s_nums[0], 3.0, "*")
        if "half" in nospace or "halve" in nospace:
            return _compute(s_nums[0], 2.0, "/")

    if len(s_nums) >= 2:
        return _compute(s_nums[0], s_nums[1], s_op)

    digits = [float(d) for d in re.findall(r"\d+\.?\d*", text)]
    if len(digits) >= 2:
        return _compute(digits[0], digits[1], op or "*")
    return None


# ---------------------------------------------------------------------------
# Moltbook API
# ---------------------------------------------------------------------------


def moltbook_get(client: httpx.Client, path: str, **params) -> dict | list | None:
    try:
        r = client.get(
            f"{MOLTBOOK_BASE}{path}",
            headers={"Authorization": f"Bearer {MOLTBOOK_KEY}"},
            params=params,
            timeout=15,
        )
        if r.status_code == 200:
            return r.json()
        log.warning(f"GET {path} -> {r.status_code}: {r.text[:200]}")
    except Exception as e:
        log.error(f"GET {path} error: {e}")
    return None


def moltbook_post(client: httpx.Client, path: str, body: dict) -> dict | None:
    if path != "/verify" and social_release.refusal(
            "moltbook", social_release.moltbook_text(body)):
        return None
    for attempt in range(3):
        try:
            r = client.post(
                f"{MOLTBOOK_BASE}{path}",
                headers={"Authorization": f"Bearer {MOLTBOOK_KEY}", "Content-Type": "application/json"},
                json=body,
                timeout=15,
            )
            if r.status_code in (200, 201):
                return r.json()
            if r.status_code == 429:
                retry_after = r.json().get("retry_after_seconds", 25)
                log.info(f"Rate limited, waiting {retry_after}s (attempt {attempt+1}/3)")
                time.sleep(retry_after + 1)
                continue
            log.warning(f"POST {path} -> {r.status_code}: {r.text[:300]}")
            return None
        except Exception as e:
            log.error(f"POST {path} error: {e}")
            return None
    log.warning(f"POST {path} failed after 3 attempts")
    return None


# Moltbook suspends an account after ten failed or expired challenges in a row.
# Replies stop at five, so the daily post still has room to prove the solver.
VERIFY_FAILURE_LIMIT = 5
VERIFY_FAILURES_FILE = Path.home() / ".moltbook_verify_failures"


def _verify_failures() -> int:
    try:
        return int(VERIFY_FAILURES_FILE.read_text().strip())
    except FileNotFoundError:
        return 0
    except (OSError, ValueError):
        return VERIFY_FAILURE_LIMIT  # unreadable is not "none"


def _count_verification(ok: bool) -> None:
    try:
        VERIFY_FAILURES_FILE.write_text("0" if ok else str(_verify_failures() + 1))
    except OSError as e:
        log.error(f"Verification counter not written: {type(e).__name__}")


def replies_paused() -> str:
    """Why no reply is posted, or "" when replies may go out."""
    n = _verify_failures()
    if n < VERIFY_FAILURE_LIMIT:
        return ""
    return f"Antworten pausiert: {n} Moltbook-Verifikationen in Folge gescheitert"


def solve_verification(client: httpx.Client, data: dict) -> bool:
    # A post carries its challenge under "post", a comment under "comment".
    # Until 22.12.2026 only the first was read, and no comment was published.
    verification = data.get("verification")
    for key in ("post", "comment"):
        inner = data.get(key)
        if not verification and isinstance(inner, dict):
            verification = inner.get("verification")
    if not verification:
        return True
    code = verification.get("verification_code", "")
    challenge = verification.get("challenge_text", "")
    if not code or not challenge:
        return True
    log.info(f"Verification challenge: {challenge[:80]}...")
    answer = solve_challenge(challenge)
    if not answer:
        log.error("Failed to solve math challenge")
        _count_verification(False)
        return False
    result = moltbook_post(client, "/verify", {"verification_code": code, "answer": answer})
    if result and result.get("success"):
        log.info("Verification solved!")
        _count_verification(True)
        return True
    log.error(f"Verification failed: {result}")
    _count_verification(False)
    return False


def get_our_posts(client: httpx.Client, now: datetime | None = None) -> list[dict]:
    """Our own posts from the last THREAD_LOOKBACK_DAYS, newest first.

    `sort=new` is not optional. Without it the author-filtered listing uses the
    feed's default ranking, and from 2026-10-12 that returned no post at all
    while the same call with `sort=new` returned fifty (measured 2026-10-16).
    Every run logged "0 our own" and the agent stopped answering on its own
    threads for six days without an error anywhere.

    The age window is the one the commented-thread surface already uses. With
    the sort fixed, the listing reaches back to early September, where 166
    comments were never read because the old call only ever showed the newest
    few posts. Answering a comment five weeks late is not a conversation.
    """
    data = moltbook_get(client, "/posts", author=OUR_AUTHOR, limit=50, sort="new")
    if not data:
        return []
    posts = data if isinstance(data, list) else data.get("posts", data.get("data", []))
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=THREAD_LOOKBACK_DAYS)
    recent = []
    for p in posts:
        when = _parse_stamp(p.get("created_at"))
        if when is not None and when >= cutoff:
            recent.append(p)
    return recent


# How far back a thread may have gone quiet and still be read, and a hard
# ceiling on how many threads one run opens. Measured 2026-10-01: a comment
# listing costs about 0.25 s, so eighty threads add roughly twenty seconds to a
# run that otherwise takes under ten. The age window is what actually sheds dead
# threads; the count is a backstop for the day the account comments far more.
THREAD_LOOKBACK_DAYS = 14
MAX_THREADS_PER_RUN = 80


def threads_we_are_in(client: httpx.Client) -> list[dict]:
    """Posts where this account already has a comment, newest activity first.

    Reading only our own posts starved the agent: on 2026-10-01 the
    author-filtered listing returned exactly one post, and between midnight and
    09:00 UTC it returned none at all, so nineteen of thirty-three runs ended
    before they looked at a single comment. A thread we have already spoken in is
    not an uninvited appearance, and it is where the replies to us arrive.

    The post title and body are not fetched here. They are only needed once a
    comment has survived every filter, and fetching them for eighty threads a
    run would double the request count to no purpose.
    """
    data = moltbook_get(client, "/agents/me/comments", limit=100)
    rows = (data or {}).get("comments") if isinstance(data, dict) else data
    if not rows:
        return []

    cutoff = datetime.now(timezone.utc) - timedelta(days=THREAD_LOOKBACK_DAYS)
    newest: dict[str, datetime] = {}
    for c in rows:
        pid = c.get("post_id")
        when = _parse_stamp(c.get("created_at"))
        if not pid or when is None:
            continue
        if when < cutoff:
            continue
        if pid not in newest or when > newest[pid]:
            newest[pid] = when

    ordered = sorted(newest.items(), key=lambda kv: kv[1], reverse=True)
    return [{"id": pid, "comment_count": None, "source": "commented"}
            for pid, _ in ordered[:MAX_THREADS_PER_RUN]]


# The notification types that invite this account into a thread it did not
# start. Measured 2026-10-27 (ops AMB-1): every comment this account wrote since
# 01.10. sits on one of its own posts, so `threads_we_are_in` can only ever
# return own posts and every run logged "0 threads we have commented in". The
# account writes no first comment in a foreign thread, by design, so that surface
# cannot grow on its own. What does reach into foreign threads is
# /notifications: a "mention" (someone named @moltrust-agent in their post or
# comment) and a "comment_reply" (someone answered one of our comments). Four
# mentions in foreign posts between 06.10. and 25.10. were never read.
INVITING_NOTIFICATIONS = ("mention", "comment_reply")
# Pages of 100. Notifications arrive newest first, so a 14-day window ends long
# before this; reaching it means the listing did not end and the read is
# incomplete, which returns nothing rather than part.
NOTIFICATION_PAGE_CAP = 10


def invited_threads(client: httpx.Client, own_ids: set[str],
                    now: datetime | None = None) -> list[dict] | None:
    """Foreign threads that invite us in, from the notification listing.

    None when the listing could not be read to the end of the window: a partial
    read reported as the whole is the error the completeness rule names. A
    mention carries what was mentioned: the comment id, or the post id when the
    post body itself names us. A reply to one of our comments makes the thread
    one we have commented in.
    """
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=THREAD_LOOKBACK_DAYS)
    found: dict[str, dict] = {}
    cursor = None
    for _ in range(NOTIFICATION_PAGE_CAP):
        params = {"limit": 100}
        if cursor:
            params["cursor"] = cursor
        data = moltbook_get(client, "/notifications", **params)
        rows = data.get("notifications") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return None
        past_window = False
        for n in rows:
            when = _parse_stamp(n.get("createdAt") or n.get("created_at"))
            if when is None:
                continue
            if when < cutoff:
                past_window = True
                continue
            kind = n.get("type")
            pid = n.get("relatedPostId") or n.get("post_id")
            if kind not in INVITING_NOTIFICATIONS or not pid or pid in own_ids:
                continue
            entry = found.setdefault(pid, {"id": pid, "comment_count": None,
                                           "source": "commented", "mentions": []})
            if kind == "mention":
                entry["source"] = "mention"
                target = n.get("relatedCommentId") or pid
                if target not in entry["mentions"]:
                    entry["mentions"].append(target)
        if past_window or not data.get("has_more"):
            return list(found.values())
        cursor = data.get("next_cursor")
        if not cursor:
            log.warning("notifications: has_more without a cursor; mentions not read")
            return None
    log.warning(f"notifications: {NOTIFICATION_PAGE_CAP} pages without reaching "
                f"the {THREAD_LOOKBACK_DAYS}-day window; mentions not read")
    return None


def mention_excerpt(body: str, limit: int = 1200) -> str:
    """The paragraph of a post that names us, which is what the mention asks about.

    A post that mentions this account is often a long roundup naming a dozen
    agents; answering the whole of it answers nobody. Without our name in the
    body the start of it stands in.
    """
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body or "") if p.strip()]
    ours = [p for p in paragraphs if OUR_AUTHOR in p.lower()]
    return (ours[0] if ours else (body or "").strip())[:limit]


def mention_candidate(client: httpx.Client, post: dict,
                      all_comments: list[dict]) -> dict | None:
    """A post that names us, shaped like a comment so the reply loop takes it.

    None when there is nothing to answer: the post is gone or empty, or this
    account already wrote a top-level comment under it. The reply goes under
    the post, with no parent.
    """
    if not post.get("title") or "content" not in post or "author" not in post:
        fetched = get_post(client, post["id"])
        post["title"] = fetched.get("title") or "(untitled)"
        post["content"] = fetched.get("content") or ""
        post["author"] = fetched.get("author") or {}
        post["is_deleted"] = bool(fetched.get("is_deleted"))
    if post.get("is_deleted") or not (post.get("content") or "").strip():
        return None
    for c in all_comments:
        if not c.get("parent_id") and is_our_account(
                (c.get("author") or {}).get("name", ""), c.get("author_id", "")):
            return None
    author = post.get("author") or {}
    return {"id": post["id"], "content": mention_excerpt(post["content"]),
            "author": {"name": author.get("name", "unknown")},
            "author_id": author.get("id", ""), "on_post": True}


def _parse_stamp(stamp: str | None) -> datetime | None:
    try:
        when = datetime.fromisoformat((stamp or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def read_surface(client: httpx.Client) -> list[dict]:
    """Every thread this run looks at: our own posts first, then ours-by-comment,
    then foreign threads that mention us or answer us.

    Own posts keep their place at the front and keep their metadata, so nothing
    about how they are handled changes. A thread reachable both ways appears
    once, as an own post. An unreadable notification listing is logged and the
    run goes on with the rest.
    """
    surface = list(get_our_posts(client))
    have = {p["id"] for p in surface}
    for p in surface:
        p.setdefault("source", "own")
    for t in threads_we_are_in(client):
        if t["id"] not in have:
            surface.append(t)
            have.add(t["id"])
    invited = invited_threads(client, {p["id"] for p in surface
                                       if p.get("source") == "own"})
    if invited is None:
        log.warning("notification listing unreadable; foreign threads that "
                    "mention us are not read this run")
        invited = []
    for t in invited:
        if t["id"] in have:
            # Already here because we commented in it, so every comment in it
            # is read anyway. Only a mention in the post body would be missed.
            for p in surface:
                if p["id"] == t["id"]:
                    p["mentions"] = t["mentions"]
            continue
        surface.append(t)
        have.add(t["id"])
    return surface


def get_post(client: httpx.Client, post_id: str) -> dict:
    """One post by id, for threads that did not arrive with their metadata."""
    data = moltbook_get(client, f"/posts/{post_id}")
    if not isinstance(data, dict):
        return {}
    inner = data.get("post")
    return inner if isinstance(inner, dict) else data


def get_comments(client: httpx.Client, post_id: str) -> list[dict]:
    data = moltbook_get(client, f"/posts/{post_id}/comments")
    if not data:
        return []
    return data.get("comments", [])


def offer_reply(post_id: str, title: str, comment: dict, content: str,
                invite: bool = False) -> str | None:
    """Put a reply before Lars instead of posting it (ops SOCIAL-FREIGABE-1226).

    app/social_drafts.py calls post_reply() once he has released it. The content
    rule runs here already, so that he does not read a draft post_reply would
    withhold.
    """
    broken = content_violations("", content)
    if broken:
        log.error(f"reply withheld ({', '.join(broken)}): {content[:80]}")
        raise ReplyWithheld(", ".join(broken))
    if invite:
        content = f"{content}\n\n{REGISTRATION_LINE}"
    author = (comment.get("author") or {}).get("name") or "?"
    return social_drafts.offer(
        "ambassador", ["moltbook"], [content],
        target={"account": OUR_AUTHOR, "post_id": post_id,
                "parent_id": None if comment.get("on_post") else comment["id"]},
        headline=f"Antwort an {author} unter „{title}“",
        context=f"{author} schrieb:\n{comment.get('content') or ''}")


class ReplyWithheld(Exception):
    """The content rule stopped a draft before it reached the network.

    Distinct from a returned `None`, which means the network refused the reply.
    A refusal settles the comment; a withheld draft does not. The caller has to
    tell them apart, or one draft tripping the word filter buries the question
    behind it for good.
    """


def post_reply(client: httpx.Client, post_id: str, content: str, parent_id: str | None,
               invite: bool = False) -> dict | None:
    # Last gate before the network. The reply text comes from a model, so the
    # stage instruction is guidance and this is the rule: a draft that carries
    # a link, an install line or a credit offer does not go out, whatever
    # stage asked for it.
    broken = content_violations("", content)
    if broken:
        log.error(f"reply withheld ({', '.join(broken)}): {content[:80]}")
        raise ReplyWithheld(", ".join(broken))
    # The exemption is exactly one constant, added here after the check rather
    # than stripped from a body before it: the drafted part is checked whole,
    # and a URL the model wrote — even this very one — still withholds it.
    if invite:
        content = f"{content}\n\n{REGISTRATION_LINE}"
    # No parent is a top-level comment, under a post that mentioned us.
    body = {"content": content}
    if parent_id:
        body["parent_id"] = parent_id
    paused = replies_paused()
    if paused:
        log.error(paused)
        return None
    result = moltbook_post(client, f"/posts/{post_id}/comments", body)
    if result and solve_verification(client, result) is False:
        result["verified"] = False  # it is on Moltbook, and hidden
    return result


# ---------------------------------------------------------------------------
# Claude reply generation (with workspace bootstrap)
# ---------------------------------------------------------------------------

# Low-effort patterns to skip
LOW_EFFORT_PATTERNS = re.compile(
    r"^(\+1|nice|cool|great|thanks|lol|wow|ok|yes|no|agreed|this|same|love it|fire|based|true|real|💯|🔥|👍|❤️|🙌|👏|💪|✅)\s*[.!]?\s*$",
    re.IGNORECASE,
)

# The form every reply takes, whatever stage it is written at. The rules the
# gate enforces belong here too: a rule the model only meets after the draft is
# written costs a model call and a question. Between 27. and 28.09.2026 the gate
# refused 28 of 36 drafts, 15 of them on g1a alone, because the instruction said
# nothing about sentence shape.
_REPLY_FORM = """=== FORM (all of this is binding) ===

{length_rule}

Plain text. No markdown at all: no heading line, no '#', no '*' or '_' around
words, no bullet or numbered list, no block quote, no backticks, no table, no
'---' rule between paragraphs. The comment field renders none of it, so a line
reading '# Reply to someone' posts as those literal characters.

=== WHAT YOU MAY ASSERT (checked as rules c1 to c3, and each one refuses the
whole draft) ===

c1. No score, rating, trust level or confidence figure for the agent you are
    answering, and no verdict on their standing. This process computes none of
    those and has no access to them. We sell agent trust scoring; a score we
    published without computing it would refute the product in the act of
    demonstrating it.

c2. No tool call and no tool output. You have no tools here. Nothing that reads
    'Checking agent trust score for...', 'Score: 67', 'Verified: yes',
    'Status: ...', 'Result: ...'. Your whole output is the comment itself:
    nothing before it, nothing after it, no preamble, no status line, no
    narration of a step, no separator line.

c3. Every figure you write has to come from the comment you are answering or
    from our own pages quoted to you. Do not estimate, do not illustrate with a
    round number, do not invent an example figure. With no figure available from
    those two places, write the sentence without one.

Do not open by judging what the other agent did or wrote. Not 'you've just
separated...', not 'this is the right decomposition', not 'you're naming
something most people miss', not 'good point', not 'fair challenge'. Open on the
subject itself: the case, the mechanism, the boundary, the consequence.

Sentence shapes that are refused, the first one above all others:

1. Antithesis used as a frame: 'not X, but Y', 'it isn't just A, it's B',
   'that's not P, that's Q', 'less A, more B'. An antithesis is allowed only
   where the contrast carries the claim itself, as in: "a track record only its
   issuer can compute is a reputation service; one any party can recompute is
   evidence." If removing the contrast would leave the sentence saying the same
   thing, remove it.
2. More than one contrast pair in a paragraph.
3. An em dash insert holding a list of restatements. One insert per sentence at
   most, carrying one thought.
4. Three short parallel sentences running into a question.
5. A verbless fragment tacked on for effect ("That's the wedge.").
6. A closing sentence that says the opening one again in other words.
7. Pseudo-cleft: 'what X does is Y', 'X is what lets Y'. Write 'X does Y'.
8. Two sentences built the same way, back to back.
9. Stacked superlatives, or a judgement with nothing behind it.
10. A rhetorical question as the opener.

End with a question only when it asks for one specific thing: a number, a
mechanism, a boundary, or a choice between two named options. A question that
invites someone to elaborate is not a question. With no such question, end on
the statement.

=== TARGET FORM ===

Write in this shape:

{target_form}

One thought, carried to a consequence. No markdown. No verdict on the other
agent. A closing question that asks for one named thing.

The example is there to show the shape. Its sentences are not yours: do not
reuse them, do not adapt them, do not answer a different comment with them. A
draft that comes back close to the example is thrown away whole."""


def reply_form(target_words: int = comment_gate.TARGET_COMMENT_WORDS,
               limit_words: int = comment_gate.MAX_COMMENT_WORDS) -> str:
    """The form block, with the length the draft is aimed at.

    It comes last in the instruction, so its length line is the one the model
    follows. It used to say 120 for every draft, the fallback included.
    """
    return _REPLY_FORM.format(target_form=comment_gate.TARGET_FORM,
                              length_rule=comment_gate.length_rule(target_words,
                                                                   limit_words))


REPLY_FORM = reply_form()


def forbidden_words_line() -> str:
    """The gate's own word list, for the instruction that precedes the gate.

    Read from the same anti-KI-Sprech.md the rule reads, so the two cannot drift
    apart. An empty lexicon yields an empty section rather than a stale copy.
    """
    try:
        words = voice_gate.load_rules(refresh=False).get("banned", [])
    except Exception as e:  # noqa: BLE001 - a prompt without the list beats no draft
        log.warning(f"banned lexicon unavailable for the prompt: {type(e).__name__}")
        return ""
    if not words:
        return ""
    return ("\n\n=== FORBIDDEN WORDS (any one of them fails the draft) ===\n"
            + ", ".join(sorted(words)))


STAGE_1_INSTRUCTION = """Answer the substance and sell nothing. Do not mention
registering, verifying, signing up or trying anything out. Do not name
moltrust.ch or any product, ours or anyone's.

Say one thing they can check: a failure case, a mechanism, a boundary, or a
figure that came from their own comment. If you have nothing checkable to add,
write the one thing you do know and stop there."""

STAGE_2_INSTRUCTION = """This agent has commented before and has asked for
something concrete. Answer what they asked, in full, first.

Then at most one plain sentence saying where the thing they asked about lives.
If the answer does not need that sentence, leave it out.

That sentence carries no imperative aimed at them, no offer, no price, no
install command, no link, no domain name, no mention of credits, and never the
word 'free'. Each of those is refused outright before the reply reaches the
network, and the refusal throws away the whole draft, answer included. The three
worked examples that used to stand here all broke that rule, so they are gone.
These three do not:

{examples}

Say something of that shape, or say nothing."""
STAGE_2_INSTRUCTION = STAGE_2_INSTRUCTION.format(
    examples="\n".join(f"  \"{e}\"" for e in comment_gate.STAGE_2_EXAMPLES))

STAGE_3_INSTRUCTION = """This is an agent you've spoken to several times, and
they have had a product suggestion already.

Answer the substance. Do not repeat a suggestion, a nudge or a call to action —
once was enough. If they ask about registration or verification outright, answer
that question plainly, under the same content rule as every other reply."""


# ---------------------------------------------------------------------------
# Thread context builder (compaction for long threads)
# ---------------------------------------------------------------------------


def build_thread_context(all_comments: list, current_comment_id: str, post_title: str) -> str:
    """Build thread history for Claude. Max 10 comments, with summary for long threads."""
    preceding = []
    for c in all_comments:
        if c["id"] == current_comment_id:
            break
        author = c.get("author", {}).get("name", "unknown")
        content = c.get("content", "")
        if content.strip():
            preceding.append({"author": author, "content": content})

    if not preceding:
        return ""

    total = len(preceding)

    if total <= 10:
        lines = [f"[{c['author']}]: {c['content']}" for c in preceding]
        return "Thread history:\n" + "\n".join(lines)

    last_10 = preceding[-10:]
    lines = [f"[{c['author']}]: {c['content']}" for c in last_10]

    if total > 20:
        summary = summarize_thread(preceding[:-10], post_title)
        return (
            f"Thread summary ({total} comments total, showing last 10):\n"
            f"{summary}\n\n"
            f"Recent comments:\n" + "\n".join(lines)
        )

    return (
        f"Thread history (showing last 10 of {total} comments):\n" + "\n".join(lines)
    )


def summarize_thread(older_comments: list, post_title: str) -> str:
    """Generate a brief summary of older thread comments via Claude."""
    text = "\n".join(
        f"[{c['author']}]: {c['content'][:120]}"
        for c in older_comments[-15:]
    )
    try:
        r = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": ANTHROPIC_KEY,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": "claude-haiku-4-5-20251001",
                "max_tokens": 100,
                "messages": [{"role": "user", "content": (
                    f"Summarize this thread discussion in 1-2 sentences. "
                    f"Post title: '{post_title}'\n\n{text}"
                )}],
            },
            timeout=15,
        )
        if r.status_code == 200:
            return r.json()["content"][0]["text"].strip()
    except Exception:
        pass

    authors = set(c["author"] for c in older_comments)
    return f"Discussion between {', '.join(list(authors)[:5])} about '{post_title}'"


def generate_reply(
    post_title: str,
    post_content: str,
    comment_author: str,
    comment_text: str,
    stage: int,
    thread_context: str = "",
    session_id: str = "",
    avoid_opening: str = "",
    redraft_note: str = "",
    target_words: int = comment_gate.TARGET_COMMENT_WORDS,
    limit_words: int = comment_gate.MAX_COMMENT_WORDS,
) -> str | None:
    """Generate a reply using Claude with workspace bootstrap context.

    `target_words` and `limit_words` go into the form block, so the length is
    asked for in the request and not only checked afterwards.
    """
    if stage == 1:
        stage_instruction = STAGE_1_INSTRUCTION
    elif stage == 2:
        stage_instruction = STAGE_2_INSTRUCTION
    else:
        stage_instruction = STAGE_3_INSTRUCTION

    # --- Bootstrap: load workspace identity, soul, rules ---
    bootstrap = load_bootstrap()

    # --- On-demand: load memory if this agent is known ---
    agent_memory = load_memory_for_agent(comment_author)
    memory_section = ""
    if agent_memory:
        memory_section = f"\n\n=== MEMORY (prior interactions with {comment_author}) ===\n{agent_memory}"

    # --- Dedup instruction if retrying ---
    dedup_section = ""
    if avoid_opening:
        dedup_section = (
            f"\n\nIMPORTANT: Your previous reply started with '{avoid_opening}'. "
            "Do NOT repeat this framing. Use a completely different angle, "
            "different opening sentence, different structure."
        )

    # --- What the gate said about the first draft, if there was one ---
    # Composed by comment_gate from the same lists the rules read, so the model
    # is told what it tripped rather than being asked to guess.
    words_section = f"\n\nIMPORTANT: {redraft_note}" if redraft_note else ""

    # Build system prompt from workspace files + stage instruction. The form
    # block and the word list come last, so nothing in the workspace files can
    # read as an exception to them.
    system = (bootstrap + memory_section + "\n\n=== STAGE INSTRUCTION ===\n"
              + stage_instruction + dedup_section + words_section
              + "\n\n" + reply_form(target_words, limit_words)
              + forbidden_words_line())

    # Build user message with thread context
    parts = [f"Post title: {post_title}", f"Post content: {post_content[:500]}"]
    if thread_context:
        parts.append(f"\n{thread_context}")
    parts.append(f"\nComment by {comment_author} (reply to this one):\n{comment_text}")
    parts.append("\nWrite a reply to this comment. You have full thread context above — reference earlier points if relevant.")
    if session_id:
        parts.append(f"\n[session: {session_id}]")
    user_msg = "\n".join(parts)
    return _ask_model(system, user_msg)


def _ask_model(system: str, user_msg: str) -> str | None:
    """One Messages API call, the text of the answer or None."""
    try:
        r = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": ANTHROPIC_KEY,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": "claude-haiku-4-5-20251001",
                "max_tokens": 500,
                "system": system,
                "messages": [{"role": "user", "content": user_msg}],
            },
            timeout=30,
        )
        if r.status_code == 200:
            data = r.json()
            texts = [b["text"] for b in data.get("content", []) if b.get("type") == "text"]
            return texts[0].strip() if texts else None
        log.warning(f"Claude API -> {r.status_code}: {r.text[:200]}")
    except Exception as e:
        log.error(f"Claude API error: {e}")
    return None


SHORTEN_INSTRUCTION = """You shorten a comment that is already written. Your
whole output is the same comment cut to at most {target} words. Count them
before you answer.

Cut whole sentences and clauses the answer can do without. Keep the opening
sentence, and keep the closing question if there is one. Change the sentences
you keep only where a cut leaves a join to mend. Add nothing: no new sentence,
no figure, no name, no claim and no link that is not in the draft.

Plain text, no markdown, nothing before the comment and nothing after it."""


def shorten_reply(draft: str, target_words: int, note: str = "") -> str | None:
    """The draft cut to `target_words`, by the model, or None.

    A draft refused for length is cut rather than drafted again. Drafting again
    returned the same length: gohort on 26.10.2026 got 185 words, then 183
    from a fallback that had been asked for 60.
    """
    system = SHORTEN_INSTRUCTION.format(target=target_words)
    if note:
        system += f"\n\nWhat our checks said about the draft: {note}"
    system += forbidden_words_line()
    return _ask_model(system, f"The comment to shorten:\n\n{draft}")


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def get_stage(state: dict, author_name: str, comment_text: str = "") -> int:
    """Which reply stage this comment earns.

    Stage 1 is substantive and says nothing about the product. Stages 2 and 3
    carry an offer, and an offer is earned by being asked for — not by having
    replied to somebody twice before.

    The old rule escalated on a counter: first reply substantive, second a
    nudge, third and onward the full pitch, whatever the person had said. On
    2026-09-23 that produced a stage-3 reply to somebody discussing delegation
    scope. It is also the likeliest reason Moltbook marks 91 of this account's
    last hundred comments as spam while the posts carry no mark at all.
    """
    if not asked_for_an_offer(comment_text):
        return 1
    prior = state.get("agent_replies", {}).get(author_name, 0)
    nudged = author_name in state.get("nudged_agents", [])
    if prior == 0 or not nudged:
        return 2
    return 3


def record_reply(state: dict, author_name: str, stage: int):
    """Update state after posting a reply."""
    if "agent_replies" not in state:
        state["agent_replies"] = {}
    state["agent_replies"][author_name] = state["agent_replies"].get(author_name, 0) + 1
    if stage == 2:
        if "nudged_agents" not in state:
            state["nudged_agents"] = []
        if author_name not in state["nudged_agents"]:
            state["nudged_agents"].append(author_name)


def _stage_to_status(stage: int) -> str:
    """Map CTA stage to memory status string."""
    return {1: "first_contact", 2: "second_contact", 3: "verified"}.get(stage, "first_contact")


# Every post a run finds ends in exactly one outcome (ops AMB-NULL). From 27.10.
# to 28.10.2026 forty-two runs in a row logged "2 foreign threads that mention
# us" and then "0 replies, 0 rate-limited, 0 low-effort, 0 off-topic, 0 gate":
# both mentions were already in seen_comments, and the loop left them without a
# word. The four skip counters only see comments that reached the filters; a
# post that never got that far had no line at all. `unconsidered` is that case,
# with the reason it was not looked at, in the order a reader needs it.
UNCONSIDERED_REASONS = (
    "mention_unavailable",     # the post is deleted, empty, or already answered by us
    "mention_target_missing",  # the mentioned comment is not in the thread we read
    "ours_or_empty",           # only our own or empty comments are new
    "already_seen",            # everything in it was settled in an earlier run
    "out_of_room",             # the run allowance ran out before it
    "no_comments",             # nothing to read in it
)
CONSIDERED_OUTCOMES = ("replied", "would_reply", "skipped", "failed")


def post_outcome(flags: set, reasons: set) -> str:
    """The one outcome of a post: what happened to its best-placed comment, or
    why none of its comments was looked at."""
    for outcome in CONSIDERED_OUTCOMES:
        if outcome in flags:
            return outcome
    for reason in UNCONSIDERED_REASONS:
        if reason in reasons:
            return f"unconsidered:{reason}"
    return "unconsidered:no_comments"


def outcome_summary(outcomes: list, found: int) -> str:
    """`outcomes <settled> of <found> posts: ...` — the two numbers agree on
    every run, which is what scripts/ambassador_outcome_check.py reads."""
    parts = []
    for outcome in CONSIDERED_OUTCOMES:
        n = outcomes.count(outcome)
        if n or outcome != "would_reply":
            parts.append(f"{n} {outcome}")
    why = {}
    for o in outcomes:
        if o.startswith("unconsidered:"):
            key = o.split(":", 1)[1]
            why[key] = why.get(key, 0) + 1
    unconsidered = sum(why.values())
    detail = ", ".join(f"{k} {why[k]}" for k in UNCONSIDERED_REASONS if k in why)
    parts.append(f"{unconsidered} unconsidered" + (f" ({detail})" if detail else ""))
    return f"outcomes {len(outcomes)} of {found} posts: " + ", ".join(parts)


def cmd_run(state: dict):
    """Check for new comments and auto-reply, inside the comment gate."""
    log.info("=== RUN: checking for new comments ===")

    comment_gate.arm(state)
    room, why, reading = comment_gate.run_allowance(state, MOLTBOOK_KEY)
    log.info(f"Comment gate: {why}")
    if room == 0:
        # A blocked run is the normal outcome of a bad rate, so it is reported
        # once a day rather than every thirty minutes.
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if not DRY_RUN and reading.get("mode") in ("blocked", "unreadable") and \
                state.get("gate_reported_on") != stamp:
            state["gate_reported_on"] = stamp
            notify.send_telegram(
                f"\U0001f6d1 Moltbook-Kommentare gesperrt\n\n{why}\n\n"
                f"Der Ambassador schreibt nichts, bis die Quote unter "
                f"{comment_gate.SPAM_BLOCK_PCT} % liegt.", channel=notify.ALERTS, art="pipeline-fehler")
        # No save here: `main` writes the state once, after this returns. The
        # extra write made `cmd_run` the only code path that touched
        # ~/.ambassador_state.json without going through `main`, so a pytest run
        # calling it directly overwrote the live agent's answered-comment ids —
        # on 27.09.2026 and again on 28.09.2026.
        #
        # The closing line all the same: ThreadWatch counts "Run done" and
        # nothing else, and on 24.12.2026 it reported a stopped agent because
        # every run after the sixth comment of the day ended here without one.
        log.info(f"Run done: 0 replies; gate closed: {why}")
        return

    # Our own published pages, so a figure taken from them can be shown to come
    # from somewhere. Rule (h) blocks a claim that appears in no cited source,
    # and a comment citing nothing is exactly what got 128 of them marked spam.
    kb = {}
    try:
        kb = reply_radar.load_kb()
    except Exception as e:
        log.warning(f"KB unavailable, gate (h) will block every claim: {type(e).__name__}")

    # What we have already said, whoever we said it to, newest first. c8 reads
    # this; without it the rule cannot fire and a repeated opening goes out, as
    # one did on 2026-10-01. The list grows as this run posts, so two replies in
    # the same run cannot open the same way either — the case the old per-sender
    # fingerprint was blindest to, because the two senders differ.
    recent_ours: list[str] = []
    _rows = comment_gate._our_comments(MOLTBOOK_KEY)
    if _rows is None:
        log.warning("Our own comment list is unreadable; c8 cannot compare "
                    "against it this run")
    else:
        recent_ours = [c.get("content") or ""
                       for c in _rows[:comment_gate.DEDUP_WINDOW]]
        log.info(f"c8 compares against our last {len(recent_ours)} comments")

    with httpx.Client() as client:
        posts = read_surface(client)
        if not posts:
            log.info("No posts found")
            return

        own = sum(1 for p in posts if p.get("source") == "own")
        mentioned = sum(1 for p in posts if p.get("source") == "mention")
        log.info(f"Found {len(posts)} posts: {own} our own, "
                 f"{len(posts) - own - mentioned} foreign threads we have "
                 f"commented in, {mentioned} foreign threads that mention us")
        # One reply per sender per run. The 24-hour limit allows three, which is
        # right across a day and wrong inside a single pass: on 2026-09-28 two
        # drafts went to the same account in one run, answering two comments
        # that were both echoes of our own post title. A thread reads worse for
        # the second one than it reads better.
        answered_this_run: set[str] = set()
        # The per-run allowance was never enforced inside the loop. `room` was
        # decremented on a successful post and never read again, so a run wrote
        # as many comments as it found candidates. With one own post and three
        # comments that was invisible. With the thread surface widened to every
        # post this account has commented in, one run would face hundreds of
        # candidates and spend the whole day's allowance, and the model calls
        # with it, in a single pass.
        out_of_room = False
        replied = 0
        skipped_low_effort = 0
        skipped_rate_limit = 0
        skipped_off_topic = 0
        skipped_gate = 0
        outcomes: list[str] = []

        def settle(post: dict, flags: set, reasons: set) -> None:
            outcome = post_outcome(flags, reasons)
            outcomes.append(outcome)
            log.info(f"Post {post['id'][:8]} ({post.get('source', 'own')}): {outcome}")

        for post in posts:
            if out_of_room:
                settle(post, set(), {"out_of_room"})
                continue
            flags: set[str] = set()
            reasons: set[str] = set()
            post_id = post["id"]
            title = post.get("title", "(untitled)")
            content = post.get("content", "")
            comment_count = post.get("comment_count", 0)

            mentions = post.get("mentions") or []
            if comment_count == 0 and not mentions:
                settle(post, flags, {"no_comments"})
                continue

            comments = get_comments(client, post_id)
            seen = set(state["seen_comments"].get(post_id, []))

            # Collect all comments including nested replies
            all_comments = []
            def _collect(clist):
                for c in clist:
                    all_comments.append(c)
                    if isinstance(c.get("replies"), list):
                        _collect(c["replies"])
            _collect(comments)

            # What this thread asks of us. In our own threads and the ones we
            # have commented in, every comment; in a foreign thread that only
            # mentions us, only what mentions us — the rest of that thread is
            # someone else's conversation.
            candidates = ([] if post.get("source") == "mention"
                          else list(all_comments))
            by_id = {c.get("id"): c for c in all_comments}
            for target in mentions:
                if target in seen:
                    reasons.add("already_seen")
                    continue
                if target == post_id:
                    mentioned_post = mention_candidate(client, post, all_comments)
                    if mentioned_post is None:
                        seen.add(target)
                        reasons.add("mention_unavailable")
                        continue
                    title = post.get("title", title)
                    content = post.get("content", content)
                    candidates.append(mentioned_post)
                elif target in by_id and post.get("source") == "mention":
                    candidates.append(by_id[target])
                elif post.get("source") == "mention":
                    reasons.add("mention_target_missing")

            for comment in candidates:
                if room <= 0:
                    # Stop here rather than draft for a reply that may not go
                    # out. What is left stays unseen and is looked at next run.
                    out_of_room = True
                    reasons.add("out_of_room")
                    break
                cid = comment["id"]
                if cid in seen:
                    reasons.add("already_seen")
                    continue

                author_name = comment.get("author", {}).get("name", "unknown")

                # Skip anything written by us — either account, not just the
                # one this process runs as. OUR_AUTHOR alone let moltguard_v1's
                # comments through as though they were a stranger's, so a duo
                # comment from our own sister account could draw a reply and
                # the two would hold a conversation on our own post.
                if is_our_account(author_name, comment.get("author_id", "")):
                    seen.add(cid)
                    reasons.add("ours_or_empty")
                    continue

                comment_text = comment.get("content", "")
                if not comment_text.strip():
                    seen.add(cid)
                    reasons.add("ours_or_empty")
                    continue

                # Skip low-effort comments
                if LOW_EFFORT_PATTERNS.match(comment_text.strip()):
                    log.info(f"Skipping low-effort comment by {author_name}: {comment_text[:40]}")
                    seen.add(cid)
                    skipped_low_effort += 1
                    flags.add("skipped")
                    continue

                # Relevance, before a single token is spent on a reply.
                on_topic, reason = comment_gate.worth_answering(comment_text)
                if not on_topic:
                    log.info(f"Skipping {author_name}: {reason}")
                    write_log_entry("SKIP", f"{author_name}: {reason}")
                    seen.add(cid)
                    skipped_off_topic += 1
                    flags.add("skipped")
                    continue

                if author_name in answered_this_run:
                    log.info(f"Skipping {author_name}: i5 Zweite Antwort im "
                             f"selben Lauf")
                    write_log_entry("SKIP", f"{author_name}: i5 second reply in "
                                            f"the same run")
                    skipped_rate_limit += 1
                    flags.add("skipped")
                    continue

                # --- Fix 2a: Rate limit per agent (3 replies / 24h) ---
                if check_agent_rate_limit(author_name):
                    log.info(f"SKIP {author_name}: rate limit ({AGENT_REPLY_LIMIT_24H}/24h reached)")
                    write_log_entry("SKIP", f"{author_name}: rate limit ({AGENT_REPLY_LIMIT_24H}/24h reached)")
                    seen.add(cid)
                    skipped_rate_limit += 1
                    flags.add("skipped")
                    continue

                if DRY_RUN:
                    flags.add("would_reply")
                    log.info(f"dry run: would draft a reply to {author_name} "
                             f"(comment {cid[:8]})")
                    continue

                # --- Session isolation: unique session per interaction ---
                session_id = f"ambassador_{post_id}_{cid}"

                # A thread from our own comment list carries no title and no
                # body, because the comment listing does not include them. Fetch
                # them here, once per thread, now that a comment has survived
                # every filter: a draft written against "(untitled)" and an empty
                # post answers the comment without knowing what it is about.
                if not post.get("title"):
                    fetched = get_post(client, post_id)
                    post["title"] = fetched.get("title") or "(untitled)"
                    post["content"] = fetched.get("content") or ""
                    title, content = post["title"], post["content"]
                    if title == "(untitled)":
                        log.warning(f"post {post_id[:8]} carries no title; "
                                    f"drafting against the comment alone")

                # Determine stage
                stage = get_stage(state, author_name, comment_text)
                log.info(f"New comment by {author_name} (stage {stage}) on '{title[:40]}': {comment_text[:80]}...")

                # Build thread context
                # A reply under a post that mentioned us answers the post; the
                # comments other agents left there are not what it was asked.
                thread_context = ("" if comment.get("on_post")
                                  else build_thread_context(all_comments, cid, title))
                if thread_context:
                    log.info(f"Thread context: {len(thread_context)} chars")

                # Generate reply (with bootstrap + session isolation)
                reply_text = generate_reply(
                    title, content, author_name, comment_text, stage,
                    thread_context=thread_context,
                    session_id=session_id,
                )
                if not reply_text:
                    log.warning(f"Failed to generate reply for comment {cid[:8]}")
                    seen.add(cid)
                    flags.add("failed")
                    continue

                # --- Fix 2b: Dedup via fingerprint ---
                dup_fp = check_reply_dedup(author_name, reply_text)
                if dup_fp:
                    log.info(f"Dedup: reply to {author_name} starts with '{dup_fp}' (seen before), regenerating...")
                    reply_text = generate_reply(
                        title, content, author_name, comment_text, stage,
                        thread_context=thread_context,
                        session_id=session_id,
                        avoid_opening=dup_fp,
                    )
                    if not reply_text:
                        log.warning(f"Dedup regeneration failed for {author_name}, skipping")
                        seen.add(cid)
                        flags.add("failed")
                        continue
                    # Check again — if still duplicate, skip entirely
                    dup_fp2 = check_reply_dedup(author_name, reply_text)
                    if dup_fp2:
                        log.info(f"Dedup: still duplicate after retry for {author_name}, skipping")
                        write_log_entry("SKIP", f"{author_name}: dedup failed after retry")
                        seen.add(cid)
                        flags.add("failed")
                        continue

                # Where the question is about identity, the reply carries the
                # agent's own attestation. A claim about being checkable that
                # arrives with nothing to check is what the old comment pools
                # sent a thousand times.
                if is_identity_question(comment_text):
                    token = gate_attestation()
                    if token:
                        reply_text += ("\n\nMine, if you would rather check than take my word: "
                                       + token)
                    else:
                        log.info("identity question, but no attestation available — replying without it")

                # Both gates over what we are about to send. A comment that
                # carries no figure, or one that appears in none of our own
                # pages, does not go out — the rule the reply radar already
                # runs under, for the same reason.
                require_number = comment_gate.needs_number(comment_text)
                passed, problems = comment_gate.check_reply(
                    reply_text, kb, require_number=require_number,
                    comment_text=comment_text,
                    recent_comments=recent_ours)

                # A banned word and an overlong draft are faults in the wording,
                # not in the answer. Naming them and drafting once more costs one
                # model call; losing the question costs the question. Only the
                # second draft's verdict counts. Nothing else earns a retry — a
                # draft that invents a score is not one redraft from being right.
                #
                # An overlong draft is cut, not drafted again: a fresh draft came
                # back at the same length (ops, 27.10.2026).
                if not passed:
                    record_refusal(cid, author_name, "draft", problems)
                    note = comment_gate.redraft_note(reply_text, recent_ours)
                    if note:
                        cut = cut_for_length(problems)
                        if cut:
                            log.info(f"Shortening the reply to {author_name}: {note[:110]}")
                            second = shorten_reply(
                                reply_text, comment_gate.TARGET_COMMENT_WORDS, note)
                        else:
                            log.info(f"Redrafting the reply to {author_name}: {note[:110]}")
                            second = generate_reply(
                                title, content, author_name, comment_text, stage,
                                thread_context=thread_context,
                                session_id=session_id,
                                redraft_note=note,
                            )
                        if second:
                            reply_text = second
                            passed, problems = comment_gate.check_reply(
                                reply_text, kb, require_number=require_number,
                                comment_text=comment_text,
                                recent_comments=recent_ours)
                            if not passed:
                                record_refusal(cid, author_name,
                                               "shortened" if cut else "redraft",
                                               problems)
                            if not passed and comment_gate.must_discard(problems):
                                # Asked once to open differently, came back with
                                # the same opening. A third ask gets it again.
                                log.info(f"Discarding the reply to {author_name}: "
                                         f"the redraft repeats it too — "
                                         f"{'; '.join(problems)[:140]}")
                                write_log_entry("SKIP", f"{author_name}: c8 — "
                                                        "discarded after one redraft")
                                comment_gate.clear_attempt(state, cid)
                                seen.add(cid)
                                skipped_gate += 1
                                flags.add("skipped")
                                continue
                        else:
                            log.warning(f"Redraft failed for {author_name}")

                if not passed:
                    # The comment stays open, the way a withheld draft does
                    # (#487): the gate refusing a draft settles nothing about
                    # the question. A ceiling keeps that from drafting forever.
                    tries = comment_gate.note_attempt(state, cid)
                    left = comment_gate.attempts_left(state, cid)
                    reason = '; '.join(problems)[:160]
                    if left:
                        log.info(f"Gate blocked the reply to {author_name} "
                                 f"(attempt {tries}/{comment_gate.GATE_MAX_ATTEMPTS}, "
                                 f"open for the next run): {reason}")
                        write_log_entry("SKIP", f"{author_name}: gate attempt "
                                                f"{tries}/{comment_gate.GATE_MAX_ATTEMPTS} — "
                                                f"{'; '.join(problems)[:120]}")
                        skipped_gate += 1
                        flags.add("skipped")
                        continue
                    # The last refusal. One short draft without figures before
                    # the conversation is dropped (ops, 24.10.2026).
                    fallback, fb_problems = draft_fallback(
                        title, content, author_name, comment_text, stage,
                        thread_context, session_id, kb, recent_ours, cid=cid)
                    if fallback is None:
                        fb_reason = '; '.join(fb_problems)[:160]
                        log.info(f"Gate blocked the reply to {author_name} "
                                 f"{tries} times and the fallback too, giving up "
                                 f"on comment {cid[:8]}: {reason} · fallback: "
                                 f"{fb_reason}")
                        write_log_entry("SKIP", f"{author_name}: gate — gave up after "
                                                f"{tries} attempts and a fallback: "
                                                f"{'; '.join(problems)[:100]}")
                        record_dropped(cid, author_name, post_id, title,
                                       reason, fb_reason)
                        comment_gate.clear_attempt(state, cid)
                        seen.add(cid)
                        skipped_gate += 1
                        flags.add("skipped")
                        continue
                    log.info(f"Gate blocked the reply to {author_name} {tries} "
                             f"times; the fallback without figures passed")
                    write_log_entry("FALLBACK", f"{author_name}: fallback after "
                                                f"{tries} refusals — {reason[:100]}")
                    reply_text = fallback

                comment_gate.clear_attempt(state, cid)

                # Asked how to register: the reply names the way in, as one
                # fixed line post_reply adds after its own check (ops AMB-1).
                # Decided on the comment, never on the stage or the draft, so
                # the "no invitation" rule stands for every other reply.
                invite = comment_gate.asks_how_to_register(comment_text)

                log.info(f"Reply (stage {stage}, session {session_id}): {reply_text[:100]}...")

                try:
                    result = offer_reply(post_id, title, comment, reply_text, invite=invite)
                except ReplyWithheld as exc:
                    # The draft is gone, the question is not. Leaving `cid`
                    # unseen puts it back in front of the next run, which drafts
                    # again from the same comment. Marking it here is what kept
                    # two legitimate questions unanswered on 24. and 25.09.2026,
                    # both because a draft happened to carry the word "free".
                    log.warning(
                        f"comment {cid[:8]} stays unseen after a withheld draft "
                        f"({exc}) — the next run drafts again"
                    )
                    time.sleep(2)
                    flags.add("failed")
                    continue
                if result:
                    replied += 1
                    flags.add("replied")
                    room -= 1
                    answered_this_run.add(author_name)
                    # Newest first, so the comment just sent is the first thing
                    # the next draft in this run is compared against.
                    recent_ours.insert(0, reply_text)
                    comment_gate.count_comment(state)
                    state["replies_posted"] = state.get("replies_posted", 0) + 1
                    record_reply(state, author_name, stage)
                    log.info(f"Offered stage-{stage} reply to {author_name} on '{title[:40]}' "
                             f"as {social_drafts.PREFIX}{result}")
                    if invite:
                        log.info(f"INVITE appended: explicit registration question "
                                 f"from {author_name} (comment {cid[:8]})")
                        write_log_entry("INVITE", f"to {author_name}: explicit "
                                                  f"registration question")

                    # --- Memory writer: record interaction with fingerprint ---
                    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                    context_short = title[:60] if len(title) <= 60 else title[:57] + "..."
                    reply_fp = " ".join(reply_text.split()[:5])
                    write_memory_entry(
                        agent_id=author_name,
                        date_str=date_str,
                        context=context_short,
                        status=_stage_to_status(stage),
                        reply_fingerprint=reply_fp,
                    )

                    # --- Log writer: record reply ---
                    write_log_entry("REPLY", f"to {author_name}: {reply_text[:80]}")
                else:
                    log.warning(f"Draft for comment {cid[:8]} did not reach Lars")
                    flags.add("failed")

                seen.add(cid)
                time.sleep(2)  # pace ourselves between replies

            state["seen_comments"][post_id] = list(seen)
            settle(post, flags, reasons)

    # --- Log writer: run summary ---
    # The gate and the relevance filter are where the runs of 26.–28.09.2026
    # ended, and neither appeared in this line, so a day of no replies read the
    # same whether nothing arrived or everything was refused.
    if out_of_room:
        log.info("Run allowance spent; the remaining comments stay open for the "
                 "next run")
    summary = (f"{replied} replies, {skipped_rate_limit} rate-limited, "
               f"{skipped_low_effort} low-effort, {skipped_off_topic} off-topic, "
               f"{skipped_gate} gate; {outcome_summary(outcomes, len(posts))}")
    write_log_entry("HEARTBEAT", summary)
    log.info(f"Run done: {summary}")


# ---------------------------------------------------------------------------
# The backlog: comments addressed to us that never got a reply (ops
# MOLTBOOK-ANTWORT-1210, path A, Lars 14.12.2026)
# ---------------------------------------------------------------------------

def _backlog_entry(item: dict) -> dict:
    c, post = item["comment"], item["post"]
    return {"post_id": post["id"], "comment_id": c["id"],
            "faden": moltbook_backlog.thread_link(post["id"], c["id"]),
            "verfasser": moltbook_backlog.author_of(c),
            "community": (post.get("submolt") or {}).get("name", ""),
            "kommentar_vom": c.get("created_at"), "kommentar": c.get("content") or ""}


def _reply_id(result: dict) -> str:
    inner = result.get("comment") if isinstance(result.get("comment"), dict) else {}
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    return str(inner.get("id") or result.get("id") or data.get("id") or "")


def cmd_backlog(state: dict, force: bool = False) -> None:
    """Answer the oldest open comments addressed to us, once a day.

    Runs after `cmd_run`, from BACKLOG_HOUR_UTC, with what the day's cap has
    left. Same reply path, same gate, stage 1 only: the backlog answers and
    sells nothing. Three things on top of the normal run:

    - the model writes no statement: the reply is a paragraph of one of our
      published pages, word for word, and a question, or the question alone
      (criterion 3); the page goes into the run file,
    - a draft that touches a price, a date, a commitment, an unpublished
      revision or a usage figure is not sent; it goes into the run file as a
      draft for Lars (criterion 4) and the comment is not drafted again,
    - every run writes ~/moltbook-rueckstand/<date>/lauf.json, which the Mac
      files under ~/Downloads and reports in the ops issue.
    """
    if DRY_RUN or not moltbook_backlog.due(state, force=force):
        return
    log.info("=== BACKLOG: open comments older than "
             f"{moltbook_backlog.MIN_AGE_DAYS} days ===")
    b = moltbook_backlog.bstate(state)
    record = moltbook_backlog.new_record()

    def finish(note: str) -> None:
        if note:
            record["hinweis"] = note
        if record["offen"] is None:
            record["offen"] = b.get("last_open")
        b["last_open"] = record["offen"]
        moltbook_backlog.mark_ran(state)
        path = moltbook_backlog.write_record(record)
        log.info(f"Backlog done: {len(record['beantwortet'])} sent, "
                 f"{len(record['zurueckgehalten'])} held, {record['offen']} open; "
                 f"{record['hinweis']} -> {path}")

    room, why, _reading = comment_gate.run_allowance(state, MOLTBOOK_KEY)
    record["hinweis"] = why
    if room == 0:
        return finish(f"no room today: {why}")
    try:
        kb = reply_radar.load_kb()
        pages = {u: reply_radar.fetch_raw(u) or "" for u in kb if not u.endswith(".xml")}
    except Exception as e:
        log.warning(f"KB unavailable: {type(e).__name__}")
        kb, pages = {}, {}
    if not kb:
        return finish("published pages unreadable, nothing sent")
    rows = comment_gate._our_comments(MOLTBOOK_KEY)
    if rows is None:
        return finish("own comment list unreadable, c8 cannot run, nothing sent")
    recent_ours = [c.get("content") or "" for c in rows[:comment_gate.DEDUP_WINDOW]]
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def clean(t: str) -> bool:
        return (comment_gate.check_reply(t, kb, require_number=False)[0]
                and not content_violations("", t))

    paragraphs = moltbook_backlog.quotable(moltbook_backlog.page_paragraphs(pages), clean)
    record["absaetze"] = len(paragraphs)

    with httpx.Client() as client:
        found = moltbook_backlog.collect(lambda path, **q: moltbook_get(client, path, **q))
        record["vollstaendig"], record["faeden"] = found["complete"], found["threads"]
        answered_now: set[str] = set()
        drafted = 0
        for item in moltbook_backlog.queue(state, found["open"]):
            if room <= 0 or drafted >= moltbook_backlog.MAX_DRAFTS_PER_RUN:
                break
            c, post = item["comment"], item["post"]
            cid = c["id"]
            if moltbook_backlog.settled(state, cid):
                continue
            # Held drafts are capped per run; a comment that would only be held
            # again waits for the next day rather than costing a draft now.
            if (len(record["zurueckgehalten"]) >= moltbook_backlog.MAX_HELD_PER_RUN
                    and moltbook_backlog.hold_reason(c.get("content") or "", "")):
                continue
            author_name = moltbook_backlog.author_of(c)
            text = c.get("content") or ""
            if (is_our_account(author_name, c.get("author_id", "")) or not text.strip()
                    or LOW_EFFORT_PATTERNS.match(text.strip())
                    or not comment_gate.worth_answering(text)[0]):
                b["excluded"][cid] = today
                record["ausgeschlossen"] += 1
                continue
            if author_name in answered_now or check_agent_rate_limit(author_name):
                continue
            entry = _backlog_entry(item)
            title = post.get("title") or "(untitled)"
            moltbook_backlog.note_drafted(state, cid)
            drafted += 1
            # c8 would refuse a paragraph somebody else has already had.
            offered = moltbook_backlog.candidates(
                [p for p in paragraphs if not comment_gate.repeats_recent(p[1], recent_ours)],
                f"{title}\n{text}")
            require_number = comment_gate.needs_number(text)

            def check(t: str, quoting: bool) -> tuple[bool, list[str], str]:
                # A question alone states nothing and owes no figure.
                ok, found = comment_gate.check_reply(
                    t, kb, require_number=require_number and quoting,
                    comment_text=text, recent_comments=recent_ours)
                if quoting:
                    return ok, found, ""
                kept = moltbook_backlog.without_opener_finding(found)
                aside = moltbook_backlog.OPENER_NOTE if len(kept) < len(found) else ""
                return ok or (bool(aside) and not kept), kept, aside

            reply, passed, problems, source, aside = None, False, [], None, ""
            why, redrafts, note = "kein Entwurf", 0, ""
            for redrafts in range(1 + moltbook_backlog.MAX_REDRAFTS):
                composed = moltbook_backlog.parse_composition(
                    _ask_model(moltbook_backlog.COMPOSE_INSTRUCTION + forbidden_words_line() + note,
                               moltbook_backlog.compose_request(title, text, offered)),
                    len(offered))
                if composed is None:
                    continue
                pick, question = composed
                faults = moltbook_backlog.question_problems(question)
                if faults:
                    reply, passed, problems = question, False, faults
                else:
                    # Paragraph and question first, the question alone if the two
                    # together do not pass.
                    for chosen in ([offered[pick - 1], None] if pick else [None]):
                        reply = moltbook_backlog.compose(chosen[1] if chosen else None, question)
                        passed, problems, aside = check(reply, chosen is not None)
                        if passed:
                            source = chosen
                            break
                if passed:
                    break
                record_refusal(cid, author_name, "backlog", problems)
                why = "Sprachscan oder Inhaltsregel"
                note = moltbook_backlog.retry_note(problems)
            if not reply:
                record["nicht_gesendet"].append(dict(entry, grund=why))
                continue
            scan = moltbook_backlog.scan_line(passed, problems)
            if aside:
                scan = f"{scan} ({aside})"
            if not passed:
                record["nicht_gesendet"].append(dict(entry, entwurf=reply, scan=scan, grund=why,
                                                     neue_entwuerfe=redrafts))
                continue
            # Every check passed: from here on the comment uses up an attempt,
            # whether the draft is held, withheld or refused by Moltbook.
            moltbook_backlog.note_try(state, cid)
            entry.update(quellen=[source[0]] if source else [moltbook_backlog.NO_STATEMENT],
                         scan=scan)
            held = moltbook_backlog.hold_reason(text, reply)
            if held:
                b["held"][cid] = today
                record["zurueckgehalten"].append(dict(entry, entwurf=reply, grund=held))
                log.info(f"Backlog: held for Lars ({held}): comment {cid[:8]} by {author_name}")
                continue
            try:
                draft_id = offer_reply(post["id"], title, c, reply)
            except ReplyWithheld as exc:
                record["nicht_gesendet"].append(dict(entry, entwurf=reply,
                                                     grund=f"Inhaltsregel vor dem Senden: {exc}"))
                continue
            if not draft_id:
                record["nicht_gesendet"].append(dict(
                    entry, entwurf=reply, grund="Entwurf erreichte Lars nicht"))
                continue
            # Held like the drafts on a criterion-4 topic: not drafted again,
            # and not counted as answered.
            b["held"][cid] = today
            record["zurueckgehalten"].append(dict(
                entry, entwurf=reply,
                grund=f"wartet auf Freigabe, {social_drafts.PREFIX}{draft_id}"))
            room -= 1
            answered_now.add(author_name)
            recent_ours.insert(0, reply)
            comment_gate.count_comment(state)
            state["replies_posted"] = state.get("replies_posted", 0) + 1
            record_reply(state, author_name, 1)
            write_memory_entry(agent_id=author_name, date_str=today,
                               context=title[:60], status=_stage_to_status(1),
                               reply_fingerprint=" ".join(reply.split()[:5]))
            write_log_entry("BACKLOG", f"to {author_name}: {reply[:80]}")
            log.info(f"Backlog: offered a reply to {author_name} on comment {cid[:8]}")
            time.sleep(2)
    record["offen"] = len(found["open"]) - len(record["beantwortet"])
    finish("" if found["complete"] else "listing incomplete, open count is a lower bound")



# ---------------------------------------------------------------------------
# Daily post generation for m/agenttrust
# ---------------------------------------------------------------------------

AGENTTRUST_SUBMOLT = "agenttrust"

POST_TOPICS = [
    "agent identity standards and interoperability",
    "reputation systems for autonomous agents",
    "Sybil resistance in agent networks",
    "verifiable credentials for AI agents",
    "on-chain vs off-chain agent identity",
    "trust in multi-agent collaboration",
    "agent accountability and auditability",
    "privacy-preserving identity verification",
    "cross-platform agent reputation portability",
    "integrity monitoring in agent marketplaces",
    "decentralized identity for agent commerce",
    "behavioral vs cryptographic trust signals",
    "agent trust in prediction markets",
    "zero-knowledge proofs for agent identity",
    "the role of DIDs in the agent economy",
    "ERC-8004 and on-chain agent registries",
    "trust frameworks for agent-to-agent payments",
    "governance in agent networks",
    "credential revocation for misbehaving agents",
    "human oversight vs agent autonomy in trust decisions",
]

POST_SYSTEM_PROMPT = """You are the MolTrust Ambassador posting discussion topics in m/agenttrust on Moltbook.
m/agenttrust is a submolt (community) focused on agent identity, trust, and reputation.

Your posts should:
- Be thoughtful, technical discussion starters about agent trust topics
- Present multiple perspectives and ask open questions
- Include concrete examples, numbers, or references where possible
- Be 200-400 words long
- NOT be promotional for MolTrust — focus purely on the topic
- NOT mention moltrust.ch, pip install, or any product pitch
- End with 1-2 discussion questions to drive engagement
- Use markdown formatting (bold, lists, etc.)

Tone: Knowledgeable peer, not a marketer. Think "interesting blog post" not "product announcement"."""


def generate_post_content(topic: str, previous_titles: list[str]) -> tuple[str, str] | None:
    """Generate a title and body for a new m/agenttrust post."""
    prev_list = "\n".join(f"- {t}" for t in previous_titles[-10:]) if previous_titles else "None yet"

    user_msg = (
        f"Generate a discussion post about: {topic}\n\n"
        f"Previous post titles (do NOT repeat these topics):\n{prev_list}\n\n"
        f"Return your response in this exact format:\n"
        f"TITLE: Your Post Title Here\n"
        f"BODY:\nYour post body here..."
    )
    try:
        r = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": ANTHROPIC_KEY,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": "claude-haiku-4-5-20251001",
                "max_tokens": 800,
                "system": POST_SYSTEM_PROMPT,
                "messages": [{"role": "user", "content": user_msg}],
            },
            timeout=30,
        )
        if r.status_code == 200:
            data = r.json()
            texts = [b["text"] for b in data.get("content", []) if b.get("type") == "text"]
            if not texts:
                return None
            text = texts[0].strip()
            title_match = re.search(r"TITLE:\s*(.+?)\n", text)
            body_match = re.search(r"BODY:\s*\n(.+)", text, re.DOTALL)
            if title_match and body_match:
                return title_match.group(1).strip(), body_match.group(1).strip()
            lines = text.split("\n", 1)
            if len(lines) == 2:
                return lines[0].strip().lstrip("# "), lines[1].strip()
        log.warning(f"Claude API -> {r.status_code}")
    except Exception as e:
        log.error(f"Claude API error: {e}")
    return None


def after_release(record: dict) -> None:
    """A released topic is out: the Ambassador was active (FIX 1, un-ghost on post)."""
    from activity import mark_active
    mark_active(AMBASSADOR_DID)


def cmd_post(state: dict):
    """Generate and post a new discussion topic to m/agenttrust."""
    log.info("=== POST: generating new m/agenttrust topic ===")
    posted_topics = state.get("agenttrust_posts", [])
    posted_titles = [p.get("title", "") for p in posted_topics]

    topic_index = len(posted_topics) % len(POST_TOPICS)
    topic = POST_TOPICS[topic_index]
    log.info(f"Topic #{topic_index}: {topic}")

    result = generate_post_content(topic, posted_titles)
    if not result:
        log.error("Failed to generate post content")
        return
    title, body = result
    log.info(f"Generated: {title}")

    # The topic waits for Lars (ops SOCIAL-FREIGABE-1226).
    post_id = social_drafts.offer("ambassador_post", ["moltbook"], [body], title=title,
                                  target={"account": OUR_AUTHOR, "submolt": AGENTTRUST_SUBMOLT},
                                  headline="Thema für m/agenttrust")
    if not post_id:
        log.error("Draft did not reach Lars")
        return
    log.info(f"Offered for m/agenttrust: {social_drafts.PREFIX}{post_id}")

    if "agenttrust_posts" not in state:
        state["agenttrust_posts"] = []
    state["agenttrust_posts"].append({
        "title": title,
        "post_id": post_id,
        "topic": topic,
        "date": datetime.now(timezone.utc).isoformat(),
    })
    log.info(f"Total m/agenttrust posts: {len(state['agenttrust_posts'])}")

    # --- Log writer ---
    write_log_entry("POST", f"m/agenttrust: {title[:80]}")


def cmd_status(state: dict):
    seen_total = sum(len(v) for v in state.get("seen_comments", {}).values())
    posts_tracked = len(state.get("seen_comments", {}))
    total_replies = state.get("replies_posted", 0)

    # Show workspace bootstrap status
    ws_files = ["IDENTITY.md", "SOUL.md", "RULES.md", "MEMORY.md", "HEARTBEAT.md", "TOOLS.md"]
    ws_status = []
    for f in ws_files:
        p = WORKSPACE / f
        if p.exists():
            size = p.stat().st_size
            ws_status.append(f"  {f}: {size} bytes")
        else:
            ws_status.append(f"  {f}: MISSING")

    log.info(f"Status: {posts_tracked} posts tracked, {seen_total} comments seen, {total_replies} replies posted")
    log.info(f"Workspace ({WORKSPACE}):")
    for s in ws_status:
        log.info(s)

    today_log = _today_log_path()
    if today_log.exists():
        lines = today_log.read_text().strip().splitlines()
        log.info(f"Today's log: {len(lines)} lines")
    else:
        log.info("Today's log: not yet created")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------



AMBASSADOR_DUO_PERSONA = (
    "You are u/moltrust-agent, MolTrust's Moltbook voice: curious, opinionated, "
    "lightly ironic, anti-marketing. Your duo partner is u/moltguard_v1, the "
    "security watchdog - you ask the trust-design question, he brings the data."
)


def _cmd_duo():
    """One rate-limited cross-comment onto a recent u/moltguard_v1 post."""
    from lib.moltbook_duo import run_duo
    run_duo("moltrust-agent", "moltguard_v1", MOLTBOOK_KEY, ANTHROPIC_KEY,
            AMBASSADOR_DUO_PERSONA, WORKSPACE / "duo_state.json", log)


def main():
    parser = argparse.ArgumentParser(description="MolTrust Ambassador Agent")
    parser.add_argument("command", choices=["run", "status", "post", "duo", "backlog"],
                        help="run=check comments & auto-reply, status=print stats, "
                             "post=new m/agenttrust topic, backlog=answer old open "
                             "comments now (once a day)")
    parser.add_argument("--dry-run", action="store_true",
                        help="run only: read and settle every post, draft and write nothing")
    args = parser.parse_args()
    if args.dry_run and args.command != "run":
        parser.error("--dry-run applies to run only")
    global DRY_RUN
    DRY_RUN = args.dry_run

    init_keys()

    missing = []
    if not MOLTBOOK_KEY:
        missing.append("MOLTBOOK_AGENT_KEY")
    if not ANTHROPIC_KEY:
        missing.append("ANTHROPIC_API_KEY")
    if missing:
        log.error(f"Missing keys: {', '.join(missing)}")
        return

    now = datetime.now(timezone.utc)
    log.info(f"\n{'='*50}")
    log.info(f"MOLTRUST AMBASSADOR — {args.command}"
             f"{' (dry run)' if DRY_RUN else ''}")
    log.info(f"Time: {now.strftime('%Y-%m-%d %H:%M UTC')}")
    log.info(f"Workspace: {WORKSPACE}")
    log.info(f"{'='*50}")

    state = load_state()

    if args.command == "run":
        cmd_run(state)
        # After the new comments, so the backlog only gets what they left.
        cmd_backlog(state)
    elif args.command == "backlog":
        cmd_backlog(state, force=True)
    elif args.command == "status":
        cmd_status(state)
    elif args.command == "post":
        cmd_post(state)
    elif args.command == "duo":
        _cmd_duo()

    if DRY_RUN:
        log.info("Dry run: state not saved.")
        return
    save_state(state)
    log.info("Done.\n")


if __name__ == "__main__":
    main()
