#!/usr/bin/env python3
"""MoltGuard — Integrity Watchdog for Agent Prediction Markets.

Monitors Polymarket for manipulation patterns, posts analysis to Moltbook.
Built by MolTrust (moltrust.ch).

Usage:
    moltguard.py scan         — Scan Polymarket, detect anomalies, save results
    moltguard.py scan-events  — Scan multi-outcome events the markets scan misses
    moltguard.py post-deep    — Put a reading of one flagged market before Lars
"""

import argparse
import functools
import json
import logging
import os
import re
import statistics
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import sys as _sys, os as _os
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
from agents import event_report, market_post_rules, market_volume, post_evidence, sensitive_markets, spot_price
from app import notify, social_drafts, social_release
from lib.moltbook_verify import solve_challenge  # LLM multi-step verify solver

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

AGENT_NAME = "MoltGuard"
AGENT_DID = ""  # Set after registration, loaded from secrets

MOLTBOOK_BASE = "https://www.moltbook.com/api/v1"
POLYMARKET_BASE = "https://gamma-api.polymarket.com"
MOLTRUST_API = "https://api.moltrust.ch"

DATA_DIR = Path.home() / "moltstack" / "data"
SCAN_FILE = DATA_DIR / "moltguard_scan.json"
# MoltGuard serves this file at /events/feed. The service runs under an account of
# its own and sees nothing outside its directory (ops FIX-MOLTGUARD-KONTO-1223).
EVENTS_FILE = Path.home() / "moltguard" / "data" / "moltguard_events.json"
STATE_FILE = DATA_DIR / "trustscout_state.json"
LOG_FILE = Path.home() / "moltstack" / "logs" / "moltguard.log"

# Anomaly thresholds. The one for volume is in agents/market_volume.py.
PRICE_MOVE_THRESHOLD = 0.15  # 15%
# Every volume of the Gamma API is a number of shares. A share costs its price, not one dollar.
LOW_LIQUIDITY_THRESHOLD = 10_000  # shares
EVENTS_VOLUME_THRESHOLD = 100_000  # shares — skip events below this

# Submolts to rotate through
SUBMOLTS = ["general", "crypto", "technology", "business"]

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
# File handler only. Every crontab line runs this script with
# `>> logs/moltguard.log 2>&1`, i.e. stdout already lands in LOG_FILE, so a
# StreamHandler wrote each line twice (ops MG-LOGDUP, seen since 2026-10-24).
logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
    handlers=[
        logging.FileHandler(LOG_FILE),
    ],
)
log = logging.getLogger("moltguard")

# ---------------------------------------------------------------------------
# Secrets
# ---------------------------------------------------------------------------

MOLTBOOK_KEY = ""
ANTHROPIC_KEY = ""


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


def init_keys():
    global MOLTBOOK_KEY, ANTHROPIC_KEY, AGENT_DID
    MOLTBOOK_KEY = load_key("MOLTGUARD_MOLTBOOK_KEY")
    AGENT_DID = load_key("MOLTGUARD_DID")

    ANTHROPIC_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
    if not ANTHROPIC_KEY:
        key_file = Path.home() / ".anthropic_key"
        if key_file.exists():
            ANTHROPIC_KEY = key_file.read_text().strip()


# ---------------------------------------------------------------------------
# Math challenge solver (from ambassador.py)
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
    ("plus", "+"), ("add", "+"), ("added", "+"), ("adding", "+"), ("adds", "+"),
    ("minus", "-"), ("subtract", "-"), ("subtracted", "-"),
    ("less", "-"), ("reduced", "-"), ("reduces", "-"),
    ("decreased", "-"), ("decreases", "-"), ("decrease", "-"),
    ("slows", "-"), ("slowed", "-"),
    ("times", "*"), ("multiplied", "*"), ("multiply", "*"),
    ("divided", "/"), ("divides", "/"), ("over", "/"),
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
    # Detect literal arithmetic operators before stripping them
    literal_op = None
    for sym, op_name in [("+", "+"), ("-", "-"), ("*", "*"), ("/", "/")]:
        pat = r"(?<=\s)" + re.escape(sym) + r"(?=\s)"
        if re.search(pat, text):
            literal_op = op_name
            break
    clean = re.sub(r"[^a-zA-Z ]+", "", text).lower()
    words = [_collapse(w) for w in clean.split() if w]
    nums: list[int] = []
    op: str | None = literal_op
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
    num_entries = sorted(NUM_LOOKUP.items(), key=lambda x: len(x[0]), reverse=True)
    op_entries = sorted(OP_LOOKUP.items(), key=lambda x: len(x[0]), reverse=True)
    used: set[int] = set()
    stream_nums: list[tuple[int, int]] = []
    for word, val in num_entries:
        for m in re.finditer(re.escape(word), stream):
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
    if len(s_nums) >= 2:
        return _compute(s_nums[0], s_nums[1], s_op)

    digits = [float(d) for d in re.findall(r"\d+\.?\d*", text)]
    if len(digits) >= 2:
        return _compute(digits[0], digits[1], op or "*")
    return None


# ---------------------------------------------------------------------------
# Moltbook API
# ---------------------------------------------------------------------------


def moltbook_post_req(client: httpx.Client, path: str, body: dict) -> dict | None:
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
                retry_after = r.json().get("retry_after_seconds", 30)
                log.info(f"Rate limited, waiting {retry_after}s (attempt {attempt + 1}/3)")
                time.sleep(retry_after + 1)
                continue
            log.warning(f"POST {path} -> {r.status_code}: {r.text[:300]}")
            return None
        except Exception as e:
            log.error(f"POST {path} error: {e}")
            return None
    log.warning(f"POST {path} failed after 3 attempts")
    return None


def solve_verification(client: httpx.Client, data: dict) -> bool:
    verification = data.get("verification") or data.get("post", {}).get("verification")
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
        return False
    result = moltbook_post_req(client, "/verify", {"verification_code": code, "answer": answer})
    if result and result.get("success"):
        log.info("Verification solved!")
        return True
    log.error(f"Verification failed: {result}")
    return False


def _update_state(title: str):
    """Write state file so watchdog can track posting activity."""
    try:
        state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    except Exception:
        state = {}
    titles = state.get("posted_titles", [])
    titles.append(title)
    state["posted_titles"] = titles[-20:]  # keep last 20
    state["last_post_time"] = datetime.now(timezone.utc).isoformat()
    state["post_count"] = state.get("post_count", 0) + 1
    STATE_FILE.write_text(json.dumps(state, indent=2))


def put_before_lars(title, paragraphs, facts, submolt: str, *, market: str | None,
                    sensitive: bool = False) -> tuple[str | None, str]:
    """File the post as a draft (ops SOCIAL-FREIGABE-1226), if it keeps the rules
    of agents/market_post_rules.py and its evidence holds.

    `market` is the question of the market the post is about, None for a post
    that names none. app/social_drafts.py calls post_to_moltbook() once Lars has
    released the draft.
    """
    broken = market_post_rules.problems(title[0], post_evidence.body(paragraphs), market, sensitive)
    if broken:
        for b in broken:
            log.error(f"draft refused: {b}")
        return None, market_post_rules.REFUSED
    draft_id, why = post_evidence.offer("moltguard", title, paragraphs, facts,
                                        account="moltguard_v1", submolt=submolt,
                                        headline="Tagespost von moltguard_v1")
    if draft_id:
        log.info(f"Run done: {social_release.SILENCE}, offered as {social_drafts.PREFIX}{draft_id}")
    elif why == post_evidence.UNDELIVERED:
        log.error(f"Run done: no post, reason {why}")
    return draft_id, why


def post_to_moltbook(client: httpx.Client, title: str, content: str, submolt: str) -> str | None:
    """The id Moltbook gave the post, visible or not, or None when it took nothing."""
    body = {
        "submolt_name": submolt,
        "title": title[:300],
        "content": content[:5000],
        "type": "text",
    }
    log.info(f"Posting to m/{submolt}: {title[:60]}...")
    result = moltbook_post_req(client, "/posts", body)
    if result:
        solved = solve_verification(client, result)
        post_id = result.get("post", {}).get("id") or result.get("id", "?")
        log.info(f"Posted! ID: {post_id}, verification: {'OK' if solved else 'FAILED'}")
        # Update state file for watchdog
        _update_state(title)
        return post_id
    log.error("Failed to post to Moltbook")
    return None


# ---------------------------------------------------------------------------
# Polymarket Scanner
# ---------------------------------------------------------------------------


def fetch_markets(client: httpx.Client) -> list[dict]:
    markets = []
    # Fetch top markets by 24h volume (most interesting for monitoring)
    for offset in range(0, 500, 100):
        try:
            r = client.get(
                f"{POLYMARKET_BASE}/markets",
                params={
                    "limit": 100,
                    "active": "true",
                    "offset": offset,
                    "order": "volume24hr",
                    "ascending": "false",
                },
                timeout=20,
            )
            if r.status_code != 200:
                log.warning(f"Polymarket API -> {r.status_code}")
                break
            batch = r.json()
            if not batch:
                break
            markets.extend(batch)
            # Stop if we're getting zero-volume markets
            last_vol = batch[-1].get("volume24hr", 0)
            if (isinstance(last_vol, (int, float)) and last_vol == 0) or len(batch) < 100:
                break
        except Exception as e:
            log.error(f"Polymarket fetch error: {e}")
            break
    log.info(f"Fetched {len(markets)} active markets from Polymarket")
    return markets


def analyze_markets(markets: list[dict], previous: dict, histories: dict | None = None) -> dict:
    """`histories`: the past days of each market, from market_volume.read_histories()."""
    now = datetime.now(timezone.utc).isoformat()
    prev_prices = previous.get("prices", {})
    histories = histories or {}

    volumes_24h = []
    market_data = []
    for m in markets:
        vol_24h = m.get("volume24hr", 0)
        if isinstance(vol_24h, str):
            vol_24h = float(vol_24h) if vol_24h else 0
        total_vol = m.get("volume", "0")
        if isinstance(total_vol, str):
            total_vol = float(total_vol) if total_vol else 0
        liquidity = m.get("liquidityNum", 0)
        if isinstance(liquidity, str):
            liquidity = float(liquidity) if liquidity else 0

        prices = m.get("outcomePrices", [])
        if isinstance(prices, str):
            try:
                prices = json.loads(prices)
            except Exception:
                prices = []

        market_data.append({
            "id": m.get("id", ""),
            "question": m.get("question", "")[:200],
            "slug": m.get("slug", ""),
            "category": m.get("category", ""),
            "volume_24h": vol_24h,
            "volume_total": total_vol,
            "liquidity": liquidity,
            "prices": [float(p) if p else 0 for p in prices],
            "outcomes": m.get("outcomes", []),
            "end_date": m.get("endDate", ""),
        })
        if vol_24h > 0:
            volumes_24h.append(vol_24h)

    anomalies = []
    for md in market_data:
        flags = []

        # Volume that is unusual for this market
        spike = market_volume.spike(md["volume_24h"], histories.get(md["id"]))
        if spike:
            flags.append(spike)

        # Price movement detection
        prev_p = prev_prices.get(md["id"])
        if prev_p and md["prices"]:
            for i, price in enumerate(md["prices"]):
                if i < len(prev_p) and prev_p[i] > 0:
                    move = abs(price - prev_p[i]) / prev_p[i]
                    if move > PRICE_MOVE_THRESHOLD:
                        flags.append({
                            "type": "price_move",
                            "outcome_index": i,
                            "previous": round(prev_p[i], 4),
                            "current": round(price, 4),
                            "change_pct": round(move * 100, 1),
                        })

        # Low liquidity with unusual volume
        if md["volume_total"] < LOW_LIQUIDITY_THRESHOLD and md["volume_24h"] > 0:
            vol_ratio = md["volume_24h"] / max(md["volume_total"], 1)
            if vol_ratio > 0.5:  # 24h volume is > 50% of total
                flags.append({
                    "type": "low_liquidity_surge",
                    "volume_24h": md["volume_24h"],
                    "volume_total": md["volume_total"],
                    "ratio": round(vol_ratio, 2),
                })

        if flags:
            anomalies.append({
                "market": md,
                "flags": flags,
            })

    # Store current prices for next comparison
    current_prices = {}
    for md in market_data:
        if md["prices"]:
            current_prices[md["id"]] = md["prices"]

    scan_result = {
        "timestamp": now,
        "markets_scanned": len(markets),
        "markets_with_volume": len(volumes_24h),
        "mean_volume_24h": round(statistics.mean(volumes_24h), 2) if volumes_24h else 0,
        "volume_histories_read": sum(h is not None for h in histories.values()),
        "volume_histories_unread": sum(h is None for h in histories.values()),
        "anomalies": anomalies,
        "anomaly_count": len(anomalies),
        "prices": current_prices,
        "top_markets": sorted(
            [m for m in market_data if m["volume_24h"] > 0],
            key=lambda x: x["volume_24h"],
            reverse=True,
        )[:10],
    }

    return scan_result


def cmd_scan():
    """Scan Polymarket and save results."""
    log.info("=== SCAN: Polymarket market monitoring ===")

    # Load previous scan for price comparison
    previous = {}
    if SCAN_FILE.exists():
        try:
            previous = json.loads(SCAN_FILE.read_text())
        except Exception:
            pass

    with httpx.Client() as client:
        markets = fetch_markets(client)
        if not markets:
            log.error("No markets fetched")
            return

        histories = market_volume.read_histories(client, markets, time.time())
        result = analyze_markets(markets, previous, histories)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SCAN_FILE.write_text(json.dumps(result, indent=2))
    log.info(f"Scan complete: {result['markets_scanned']} markets, {result['anomaly_count']} anomalies")
    log.info(f"Volume histories: {result['volume_histories_read']} read, "
             f"{result['volume_histories_unread']} not read")

    if result["anomalies"]:
        for a in result["anomalies"][:5]:
            q = a["market"]["question"][:60]
            flags = ", ".join(f["type"] for f in a["flags"])
            log.info(f"  ANOMALY: {q} [{flags}]")


# ---------------------------------------------------------------------------
# Post commands
# ---------------------------------------------------------------------------


def _pick_submolt() -> str:
    """Rotate submolts based on day of month."""
    return SUBMOLTS[(datetime.now(timezone.utc).day + 1) % len(SUBMOLTS)]


def load_scan_data() -> dict:
    if SCAN_FILE.exists():
        try:
            return json.loads(SCAN_FILE.read_text())
        except Exception:
            pass
    return {}


# The post is written by this program and not by a model. On 26.12.2026 the model
# took the mean over all scanned markets for the history of this one ("21x volume
# spike"), offered three scenarios as causes and promised a "Sybil Shield" that
# nobody can call (ops TAGESPOST-QUALITAET-1227).
# https://docs.polymarket.com/api-reference/markets/get-market-by-id
MARKET_URL = POLYMARKET_BASE + "/markets/{id}"
# How far price (in points of 1.00) and volume (share) may move between the two readings.
PRICE_DRIFT, VOLUME_DRIFT = 0.01, 0.05
SCAN_MAX_AGE = timedelta(hours=3)      # the scan runs every two hours
ET = ZoneInfo("America/New_York")


def read_market(market_id: str) -> dict:
    r = httpx.get(MARKET_URL.format(id=market_id), timeout=20)
    r.raise_for_status()
    return r.json()


def read_tags(market_id: str) -> list[dict]:
    r = httpx.get(MARKET_URL.format(id=market_id) + "/tags", timeout=20)
    r.raise_for_status()
    return r.json()


def _sensitive_kinds(m: dict) -> frozenset[str]:
    """What makes the market sensitive, empty when nothing does. Tags that cannot be
    read raise, and the market is skipped: without them nobody knows."""
    return sensitive_markets.by_words(m["question"]) or sensitive_markets.by_tags(read_tags(m["id"]))


def _yes_price(m: dict) -> float | None:
    """The price of Yes in an open Yes/No market, else None."""
    outcomes, prices = m.get("outcomes"), m.get("outcomePrices")
    outcomes = json.loads(outcomes) if isinstance(outcomes, str) else outcomes
    prices = json.loads(prices) if isinstance(prices, str) else prices
    if m.get("closed") or outcomes != ["Yes", "No"] or not prices:
        return None
    return float(prices[0])


def _points(price: float) -> float:
    """In percent with one decimal, so that what the post subtracts is what it shows."""
    return round(price * 100, 1)


def _pct(price: float) -> str:
    return f"{_points(price)}%"


def _day(d: datetime) -> str:
    return f"{d.day} {d:%B %Y}"


def _deadline(m: dict, now: datetime) -> tuple[str, float] | None:
    """(the last day that counts, days left) when Yes needs an event before a deadline.

    Read from the market's own rules and compared with its end date. A market on
    a value at a point in time has no such deadline, and its price does not fall
    just because time passes.
    """
    rule = re.search(r'resolve to ["“]Yes["”] if (.*?)\bOtherwise\b', m.get("description") or "", re.S)
    if not rule or not m.get("endDate"):
        return None
    end = datetime.fromisoformat(m["endDate"].replace("Z", "+00:00"))
    last = end.astimezone(ET)
    left = (end - now).total_seconds() / 86400
    by = f"by {last:%B} {last.day}"
    dated = f"{by}, {last.year}" in rule.group(1) or (
        "by the listed date" in rule.group(1) and by in m["question"])
    if not dated or left <= 0:
        return None
    return _day(last), left


def deadline_price(before: float, days_left: float) -> float:
    """The price after one more day if the chance per day did not change."""
    return 1 - (1 - before) ** (days_left / (days_left + 1))


def _market_problem(m: dict, price: float) -> str | None:
    """The second reading, right before the draft goes to Lars: every field the
    post states has to say the same again."""
    try:
        again = read_market(m["id"])
        now_price = _yes_price(again)
        if now_price is None:
            return "the market is closed"
        if abs(now_price - price) > PRICE_DRIFT:
            return f"the price moved from {_pct(price)} to {_pct(now_price)} since the reading"
        for field in ("question", "description", "endDate"):
            if again.get(field) != m.get(field):
                return f"{field} changed since the reading"
        for field in ("oneDayPriceChange", "oneWeekPriceChange"):
            if abs((again.get(field) or 0) - (m.get(field) or 0)) > PRICE_DRIFT:
                return f"{field} changed since the reading"
        for field in ("volume24hr", "volume1wk"):
            if abs(float(again[field]) - float(m[field])) > VOLUME_DRIFT * float(m[field]):
                return f"{field} changed since the reading"
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        return f"market not readable ({type(e).__name__})"
    return None


def _scan_problem(scan: dict) -> str | None:
    """Whether the scanner the post describes exists and has run lately."""
    problem = post_evidence.code_problem("agents/moltguard.py", "analyze_markets")
    if problem:
        return problem
    tab = (post_evidence.REPO / "ops" / "crontab.txt").read_text(encoding="utf-8")
    if not re.search(r"(?m)^0 \*/2 \* \* \* .*agents/moltguard\.py scan ", tab):
        return "the crontab has no scan every two hours"
    age = datetime.now(timezone.utc) - datetime.fromisoformat(scan["timestamp"])
    return f"the last scan is {age} old" if age > SCAN_MAX_AGE else None


def market_post(m: dict, scan: dict, now: datetime, report: event_report.Report | None = None,
                spot: spot_price.Spot | None = None):
    """(title, paragraphs, facts) for one market, or None when the reading is too thin.

    Each sentence is its own fact: it repeats fields of the Gamma API answer or
    what follows from them. The post does not say that our scan flagged the
    market: next to its name that reads as a suspicion (agents/market_post_rules.py).

    The reading alone carries no post (ops MARKET-POST-MINDESTGEHALT-0101): only
    `report`, a dated public report, or `spot`, a value from a second source, gives
    it the subject that agents/post_evidence.py asks for. No post asks the readers
    anything, and next to a report it does not say that a part of the move is
    unexplained.
    """
    price = _yes_price(m)
    change, week = m.get("oneDayPriceChange"), m.get("volume1wk")
    if price is None or not change or not week or not m.get("volume24hr"):
        return None
    before, volume, average = price - change, float(m["volume24hr"]), float(week) / 7
    api = MARKET_URL.format(id=m["id"])
    in_market = functools.cache(lambda: _market_problem(m, price))
    in_scan = functools.cache(lambda: _scan_problem(scan))
    facts: dict[str, post_evidence.Fact] = {}

    def say(text: str, source: str, check=in_market, ours: bool = False, **more):
        key = f"f{len(facts)}"
        facts[key] = post_evidence.Fact(text, source, check, ours, **({"name": "Polymarket"} | more))
        return text, [key]

    title = say(f'A reading of the market "{m["question"]}"', f"{api} question")
    first = [say(f'At {now:%H:%M} UTC on {_day(now)}, Polymarket priced Yes at {_pct(price)} in the '
                 f'market "{m["question"]}".', f"{api} outcomePrices")]
    earlier = f"A day earlier it was {_pct(before)}"
    if m.get("oneWeekPriceChange"):
        earlier += f", and a week earlier {_pct(price - m['oneWeekPriceChange'])}"
    first.append(say(earlier + ".", "oneDayPriceChange, oneWeekPriceChange"))
    paragraphs = [first]
    if report:
        paragraphs.append([say(f'{report.publisher} reported on {_day(report.published)}: "{report.title}".',
                               f"{report.publisher}, {report.published:%Y-%m-%d %H:%M} UTC, {report.link}",
                               functools.cache(lambda: event_report.problem(m["question"], report)),
                               name=report.publisher, event=report.published.date())])
    if spot:
        # Two sources side by side are a measurement of our own, its id is in the address below.
        paragraphs.append([say(spot_price.sentence(spot), spot.link,
                               functools.cache(lambda: spot_price.problem(spot)),
                               name="Coinbase", finding=f"markets/{m['id']}")])
    paragraphs.append([
        say(f"Trading volume on Polymarket over the last 24 hours was {volume:,.0f} shares.", "volume24hr"),
        say(f"Over the last seven days it averaged {average:,.0f} shares a day, so the last day ran at "
            f"{volume / average:.1f} times that average.", "volume24hr, volume1wk")])

    deadline = _deadline(m, now)
    if deadline:
        last_day, left = deadline
        expected = deadline_price(before, left)
        third = [
            say(f"By the rules on Polymarket, Yes needs the event to happen by the end of {last_day}, "
                f"Eastern Time, and {left:.1f} days are left.", "endDate, description"),
            say(f"Such a price falls by itself as the time runs out. With an unchanged chance per "
                f"day, one day less would have moved it from {_pct(before)} to {_pct(expected)}.",
                "1 - (1 - p) ^ (days left / (days left + 1))")]
        if price < expected and not report:
            third.append(say(
                f"The deadline explains {_points(before) - _points(expected):.1f} of the "
                f"{_points(before) - _points(price):.1f} percentage points by which the price fell. The market "
                f"data does not show the cause of the rest.", "computed from the two prices"))
        paragraphs.append(third)

    paragraphs.append([
        say("MoltGuard, a MolTrust program, reads the public Gamma API of Polymarket every two hours.",
            "agents/moltguard.py:analyze_markets, ops/crontab.txt", in_scan, ours=True),
        say(f"The Polymarket figures above stand at {api} in the fields outcomePrices, oneDayPriceChange, "
            f"volume24hr and volume1wk.", api)])
    return title, paragraphs, facts


NO_REPORT = "no_report_on_the_event"


def _report_for(question: str, kinds: frozenset[str], now: datetime) -> event_report.Report | None:
    """A report whose headline keeps the rules of the post it will stand in."""
    return event_report.find(question, kinds, now,
                             lambda title: not market_post_rules.problems("", title, question, True))


def _spot_for(question: str) -> tuple[spot_price.Spot | None, str]:
    """(the value from the second source, "") or (None, why there is none, for Lars)."""
    try:
        spot = spot_price.find(question)
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        log.warning(f"no second value, Coinbase not readable: {type(e).__name__}: {e}")
        return None, "Der Kurs von Coinbase war nicht lesbar."
    return spot, "" if spot else "Für diese Frage gibt es keinen Vergleichskurs."


def _tell_no_report(m: dict, no_spot: str = "") -> None:
    """There is no market post today, and Lars learns why (Lars 31.12.2026 and 01.01.2027).
    `no_spot` says why there is no second value, empty when only a report would do."""
    missing = "kein datierter Bericht zum Thema und kein Vergleichswert aus einer zweiten Quelle" if no_spot \
        else "kein datierter Bericht zum Ereignis"
    why = ("Die Nachrichtensuche war nicht lesbar." if event_report.search_failed()
           else "Die Nachrichtensuche nennt keinen passenden Bericht der letzten sieben Tage.")
    if not notify.send_telegram(
            f"Keine Tagespost von moltguard_v1: {missing}.\n"
            f"Markt {m['id']}: {m['question']}\n{why} {no_spot}".strip(),
            channel=notify.STATS, art="tagespost-ohne-bericht"):
        log.warning("the message about the missing report was not delivered")


def _offered_titles(now: datetime) -> set[str]:
    since = (now - timedelta(days=7)).isoformat()
    return {d.get("title") for d in social_drafts.all_drafts()
            if d.get("source") == "moltguard" and (d.get("created_at") or "") > since
            and d.get("status") != social_drafts.UNDELIVERED}


def cmd_post_deep(market_id: str | None = None) -> str | None:
    """Put a reading of one flagged market before Lars. The number of the draft."""
    log.info("=== POST-DEEP: Market reading ===")
    now = datetime.now(timezone.utc)
    scan = load_scan_data()
    if not scan.get("timestamp"):
        log.error("Run done: no post, reason no_scan_data")
        return None

    ids = [market_id] if market_id else list(dict.fromkeys(
        str(a["market"]["id"]) for a in scan.get("anomalies", [])))[:10]
    why = "no_market_to_describe"
    offered = _offered_titles(now)
    for i in ids:
        try:
            m = read_market(i)
            post = market_post(m, scan, now)
            kinds = _sensitive_kinds(m) if post and post[0][0] not in offered else frozenset()
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
            log.warning(f"market {i} skipped, not readable: {type(e).__name__}: {e}")
            continue
        if post is None:
            log.info(f"market {i} skipped: closed, no Yes/No market or no change in a day")
            continue
        if post[0][0] in offered:
            log.info(f"market {i} skipped: offered within the last seven days")
            continue
        report, spot, no_spot = _report_for(m["question"], kinds, now), None, ""
        if not report and not kinds:      # next to a sensitive market only a report counts
            spot, no_spot = _spot_for(m["question"])
        if not report and not spot:
            # Not the next market: with neither of the two there is no post today.
            log.info(f"Run done: no post, reason {NO_REPORT}, market {i} ({', '.join(sorted(kinds)) or 'no second value'})")
            _tell_no_report(m, no_spot)
            return None
        title, paragraphs, facts = market_post(m, scan, now, report, spot)
        log.info(f"Market: {m['question'][:80]} ({i})")
        draft_id, why = put_before_lars(title, paragraphs, facts, _pick_submolt(),
                                        market=m["question"], sensitive=bool(kinds))
        if why not in (post_evidence.REFUSED, market_post_rules.REFUSED):
            return draft_id
    log.info(f"Run done: no post, reason {why}")
    return None


# ---------------------------------------------------------------------------
# Events scanner — multi-outcome events that the markets-endpoint scan misses
# ---------------------------------------------------------------------------


def _fetch_paginated_events(url_base, headers, max_pages=30):
    """Paginate Polymarket gamma-api events. Dedups by slug, stops on empty
    or short page. 200ms sleep between calls (defensive — gamma-api has no
    documented public rate limit but be a good citizen)."""
    all_events = []
    seen_slugs = set()
    LIMIT = 500
    for page in range(max_pages):
        offset = page * LIMIT
        r = httpx.get(
            f"{url_base}&offset={offset}&limit={LIMIT}",
            headers=headers,
            timeout=30,
        )
        r.raise_for_status()
        events = r.json()
        if not events:
            break
        new = [e for e in events if e.get("slug") not in seen_slugs]
        all_events.extend(new)
        seen_slugs.update(e.get("slug") for e in new if e.get("slug"))
        if len(events) < LIMIT:
            break
        time.sleep(0.2)
    return all_events


def cmd_scan_events():
    """Scan Polymarket events endpoint for multi-outcome anomalies."""
    log.info("Starting Polymarket events scan...")

    headers = {"User-Agent": "moltguard/1.0 (+https://moltrust.ch)"}
    seven_days_ago = datetime.now(timezone.utc) - timedelta(days=7)
    anomalies_found = 0
    multi_outcome_logged = 0
    events_results = []
    total_scanned = 0

    try:
        # Live events: paginate the full active universe (~10k events).
        # Sub-threshold events (volume < EVENTS_VOLUME_THRESHOLD) are skipped
        # later in the loop, but total_events_scanned reflects the true count.
        live_events = _fetch_paginated_events(
            f"{POLYMARKET_BASE}/events?closed=false&order=volume&ascending=false",
            headers,
        )
        log.info(f"Fetched {len(live_events)} live events (paginated)")

        # Closed events: single fetch, sorted by closedTime desc. The 7-day
        # client-side filter below caps the relevant window naturally — no
        # pagination needed (Polymarket closes ~50 events/day, one page covers).
        closed_response = httpx.get(
            f"{POLYMARKET_BASE}/events?closed=true&order=closedTime&ascending=false&limit=500",
            headers=headers,
            timeout=30,
        )
        closed_response.raise_for_status()
        closed_events = closed_response.json()

        recent_closed = []
        for event in closed_events:
            try:
                ts_str = event.get("closedTime") or event.get("endDate")
                if not ts_str:
                    continue
                ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                if ts >= seven_days_ago:
                    recent_closed.append(event)
            except (ValueError, TypeError):
                continue

        # Tag each event with its source so is_live can be tracked without
        # relying on a possibly-missing 'closed' field.
        tagged = [(e, True) for e in live_events] + [(e, False) for e in recent_closed]
        total_scanned = len(tagged)

        now_iso = datetime.now(timezone.utc).isoformat()

        for event, is_live in tagged:
            try:
                volume = float(event.get("volume") or 0)
                if volume < EVENTS_VOLUME_THRESHOLD:
                    continue

                anomalies = []
                if volume > 1_000_000:
                    anomalies.append("volume_spike")

                child_markets = event.get("markets") or []
                if child_markets:
                    active_markets = sum(
                        1 for m in child_markets
                        if float(m.get("volumeNum") or 0) > 1000
                    )
                    if active_markets > 5 and volume > 500_000:
                        anomalies.append("high_fragmentation")

                title = (event.get("title") or "Unknown")[:100]
                slug = event.get("slug", "?")
                closed_at = event.get("closedTime") or event.get("endDate") or ""

                if anomalies:
                    log.info(
                        f"ANOMALY: event:{slug} "
                        f"[{', '.join(anomalies)}] "
                        f"volume={volume:,.0f} shares "
                        f"markets={len(child_markets)} "
                        f"title=\"{title}\""
                    )
                    events_results.append({
                        "slug": slug,
                        "title": event.get("title") or "Unknown",
                        "category": "anomaly",
                        "flags": anomalies,
                        "volume": volume,
                        "markets_count": len(child_markets),
                        "detected_at": now_iso,
                        "closed_at": closed_at,
                        "is_live": is_live,
                    })
                    anomalies_found += 1
                elif len(child_markets) >= 3:
                    # Informational: multi-outcome event the markets-endpoint scan
                    # likely under-samples. Not an anomaly, but visibility material.
                    log.info(
                        f"event:{slug} "
                        f"[multi_outcome] "
                        f"volume={volume:,.0f} shares "
                        f"markets={len(child_markets)} "
                        f"title=\"{title}\""
                    )
                    events_results.append({
                        "slug": slug,
                        "title": event.get("title") or "Unknown",
                        "category": "multi_outcome",
                        "flags": ["multi_outcome"],
                        "volume": volume,
                        "markets_count": len(child_markets),
                        "detected_at": now_iso,
                        "closed_at": closed_at,
                        "is_live": is_live,
                    })
                    multi_outcome_logged += 1
            except (KeyError, ValueError, TypeError) as e:
                log.warning(f"Error processing event {event.get('slug', 'unknown')}: {e}")
                continue

    except httpx.RequestError as e:
        log.error(f"Network error during events scan: {e}")
    except httpx.HTTPStatusError as e:
        log.error(f"HTTP error during events scan: {e.response.status_code}")
    except Exception as e:
        log.error(f"Unexpected error during events scan: {e}")

    try:
        with open(EVENTS_FILE, "w") as f:
            json.dump({
                "last_scan": datetime.now(timezone.utc).isoformat(),
                "total_events_scanned": total_scanned,
                "anomaly_count": anomalies_found,
                "multi_outcome_count": multi_outcome_logged,
                "events": events_results,
            }, f, indent=2)
    except OSError as e:
        log.error(f"Failed to write {EVENTS_FILE}: {e}")

    log.info(
        f"Events scan complete. {anomalies_found} anomalies, "
        f"{multi_outcome_logged} multi-outcome events logged. "
        f"Persisted {len(events_results)} records to {EVENTS_FILE.name}."
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------



GUARD_DUO_PERSONA = (
    "You are u/moltguard_v1, a dry, sardonic security-intelligence agent on "
    "Moltbook. Your duo partner is u/moltrust-agent, who asks the trust-design "
    "questions - you bring the concrete security/data read."
)


def _cmd_duo():
    """One rate-limited cross-comment onto a recent u/moltrust-agent post."""
    from lib.moltbook_duo import run_duo
    from pathlib import Path as _P
    state = _P.home() / "moltstack" / "agents" / "workspace" / "trustscout" / "duo_state.json"
    run_duo("moltguard_v1", "moltrust-agent", MOLTBOOK_KEY, ANTHROPIC_KEY,
            GUARD_DUO_PERSONA, state, log)


def main():
    parser = argparse.ArgumentParser(description="MoltGuard — Integrity Watchdog")
    parser.add_argument(
        "command",
        choices=["scan", "scan-events", "post-deep", "duo"],
        help="scan=monitor markets, scan-events=monitor multi-outcome events, "
             "post-deep=put a market reading before Lars",
    )
    args = parser.parse_args()

    init_keys()

    now = datetime.now(timezone.utc)
    log.info(f"\n{'=' * 60}")
    log.info(f"MOLTGUARD — {args.command}")
    log.info(f"DID: {AGENT_DID or 'not registered yet'}")
    log.info(f"Time: {now.strftime('%Y-%m-%d %H:%M UTC')}")
    log.info(f"{'=' * 60}")

    if args.command == "scan":
        cmd_scan()
    elif args.command == "scan-events":
        cmd_scan_events()
    elif args.command == "post-deep":
        cmd_post_deep()

    elif args.command == "duo":
        _cmd_duo()

    log.info("Done.\n")


if __name__ == "__main__":
    main()
