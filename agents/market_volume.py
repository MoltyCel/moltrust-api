"""Is the volume of a market unusual for this market? (ops MOLTGUARD-FLAG-KRITERIUM-1230)

Until 31.12.2026 the scan flagged a market when its 24h volume was more than three
standard deviations above the mean of the 500 scanned markets. That measures the size
of a market: the largest ones were flagged day after day, whatever they did, and a
quiet market that woke up never was. Now each market is compared with its own days:

  1. its last 24 hours reach WEEK_RATIO times its mean day of the week before
     (volume24hr and volume1wk of the Gamma API, no further request), and
  2. the robust z-score of ln(1 + volume) against its last HISTORY_DAYS windows of
     24 hours, median and median absolute deviation, is above THRESHOLD, and
  3. its usual day, the median, has at least MIN_USUAL shares. A market that rests on
     most days has no usual day: every sports market would be flagged on its match day.

The windows are summed from the public trade feed. Its sizes are shares, and so is
volume24hr: on 31.12.2026 both agreed to the share on 13 of 15 markets, the other two
were trading while they were read. The limits were set on the daily volumes of 90
days; numbers and script: ops/moltguard-flag-kriterium-1230 in moltrust-security.

A market younger than MIN_DAYS full days has no history and gets no verdict. A market
whose feed could not be read to the end gets none either and is counted as unread.
https://docs.polymarket.com/api-reference/feeds/list-trades
"""
from __future__ import annotations

import logging
import math
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import httpx

TRADES_URL = "https://data-api.polymarket.com/v2/trades"
HISTORY_DAYS = 30
MIN_DAYS = 7
WEEK_RATIO = 3.0
THRESHOLD = 3.5
MIN_USUAL = 100
# In ln: a market with the same volume every day would otherwise have a spread of zero.
SPREAD_FLOOR = 0.25
DAY = 86400
MAX_PAGES = 60          # of 1,000 trades each
READERS = 6             # the feed allows 300 requests in 10 seconds

log = logging.getLogger("moltguard")


def _number(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def full_days(market: dict, now: float) -> int | None:
    """Full windows of 24 hours before the current one since the market opened, at most HISTORY_DAYS."""
    try:
        start = datetime.fromisoformat(market["startDate"].replace("Z", "+00:00")).timestamp()
    except (KeyError, AttributeError, ValueError):
        return None
    return max(0, min(HISTORY_DAYS, int((now - start) // DAY) - 1))


def above_its_week(market: dict) -> bool:
    """Condition 1. A market without volume1wk is not ruled out, its trades decide."""
    day, week = _number(market.get("volume24hr")), _number(market.get("volume1wk"))
    if not day:
        return False
    return week is None or day >= WEEK_RATIO * max(week - day, 0) / 6


def robust_z(volume: float, past: list[float]) -> float:
    logs = [math.log1p(p) for p in past]
    median = statistics.median(logs)
    spread = statistics.median(abs(x - median) for x in logs)
    return 0.6745 * (math.log1p(volume) - median) / max(spread, SPREAD_FLOOR)


def _page(client: httpx.Client, params: dict) -> dict:
    for attempt in range(4):
        try:
            r = client.get(TRADES_URL, params=params, timeout=60)
        except httpx.TransportError:
            if attempt == 3:
                raise
            time.sleep(2)
            continue
        if r.status_code not in (429, 503) or attempt == 3:
            break
        time.sleep(min(_number(r.headers.get("Retry-After")) or 2, 30))
    r.raise_for_status()
    return r.json()


def past_days(client: httpx.Client, condition: str, now: float, days: int) -> list[float]:
    """Shares traded in each of the `days` windows of 24 hours before the current one, newest first.

    Raises when the feed was not read back to the oldest window.
    """
    volumes, oldest = [0.0] * days, now - (days + 1) * DAY
    params = {"condition": condition, "limit": 1000}
    for _ in range(MAX_PAGES):
        page = _page(client, params)
        for t in page["data"]:
            window = int((now - t["timestamp"]) // DAY) - 1
            if 0 <= window < days:
                volumes[window] += t["size"]
        cursor = page["pagination"].get("next_cursor")
        if not cursor or page["data"][-1]["timestamp"] < oldest:
            return volumes
        params = {"condition": condition, "limit": 1000, "cursor": cursor}
    raise ValueError(f"more than {MAX_PAGES} pages")


def read_histories(client: httpx.Client, markets: list[dict], now: float) -> dict[str, list[float] | None]:
    """The own past of every market that condition 1 leaves; None when it could not be read.

    A market that is too young is missing from the answer.
    """
    wanted = [(m["id"], m.get("conditionId"), days) for m in markets
              if above_its_week(m) and (days := full_days(m, now)) is not None and days >= MIN_DAYS]

    def read(job):
        market_id, condition, days = job
        try:
            if not condition:
                raise ValueError("no conditionId")
            return market_id, past_days(client, condition, now, days)
        except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError) as e:
            log.warning(f"volume history of market {market_id} not read: {type(e).__name__}: {e}")
            return market_id, None

    with ThreadPoolExecutor(READERS) as pool:
        return dict(pool.map(read, wanted))


def spike(volume: float, past: list[float] | None) -> dict | None:
    """The flag for a market whose volume is unusual for itself, else None."""
    if not past or len(past) < MIN_DAYS or statistics.median(past) < MIN_USUAL:
        return None
    z = robust_z(volume, past)
    if z <= THRESHOLD:
        return None
    return {"type": "volume_spike", "zscore": round(z, 2), "volume_24h": volume,
            "median": round(statistics.median(past), 2), "history_days": len(past)}
