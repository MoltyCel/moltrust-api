#!/usr/bin/env python3
"""Did the markets MoltGuard flagged surprise more than markets it did not flag?

The verdict used until December 2026 compared the price at the flag with the
final price. Any market passed it, flagged or not (ops FIX-TREFFERQUOTE-MASS-1224).
This measure asks what the flag added:

  surprise    (final - price)^2 - price * (1 - price)
              Zero on average when prices are right, at any price. Above zero:
              markets ended further from their price than the price allowed for.
  group       a flagged market and the unflagged markets whose favourite stood
              within PRICE_WIDTH of its favourite's price at that moment
  advantage   surprise of the flagged market minus the mean surprise of the
              others in its group, averaged over all groups
  chance      the same number when a random member of each group is taken for
              the flagged one. Flags predict when the advantage lies above it.

A flag names no direction, so none is scored: a market at 0.95 is compared with
one at 0.05. At a price of 0.5 the surprise is zero whichever side wins; flags
there say nothing in this measure.

    python scripts/flag_advantage.py collect readings.json   # half an hour
    python scripts/flag_advantage.py judge readings.json

Reads public APIs and writes the named file only. The result is internal: no hit
rate is published (Lars, 24.12.2026).
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import random
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from typing import NamedTuple

import requests

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from agents.outcome_tracker import settlement_of  # noqa: E402

PRICE_WIDTH = 0.05
MIN_OTHERS = 5
SHUFFLES = 2000

FLAGS_URL = "https://api.moltrust.ch/guard/api/flags"
# https://docs.polymarket.com/api-reference/markets/list-markets
MARKETS_URL = "https://gamma-api.polymarket.com/markets"
# https://docs.polymarket.com/api-reference/markets/get-prices-history
PRICES_URL = "https://data-api.polymarket.com/v2/prices-history"
PAGE = 100
MAX_PAGES = 100
# 95 % of the flagged markets traded more than this in total.
MIN_VOLUME = 350_000
MAX_DRAWS = 150
MAX_PRICE_AGE = dt.timedelta(days=1)


class Reading(NamedTuple):
    moment: str
    market: str
    price: float
    final: float


def surprise(r: Reading) -> float:
    return (r.final - r.price) ** 2 - r.price * (1 - r.price)


def same_price(a: Reading, b: Reading) -> bool:
    return abs(abs(a.price - 0.5) - abs(b.price - 0.5)) <= PRICE_WIDTH


def groups(flagged: list[Reading], others: list[Reading]) -> list[list[float]]:
    """Surprises per group, the flagged market first. A market counts once, at
    its first flag; a group with fewer than MIN_OTHERS others is left out."""
    at: dict[str, list[Reading]] = {}
    for o in others:
        at.setdefault(o.moment, []).append(o)
    result, seen = [], set()
    for f in sorted(flagged):
        if f.market in seen:
            continue
        seen.add(f.market)
        near = [o for o in at.get(f.moment, ()) if o.market != f.market and same_price(o, f)]
        if len(near) >= MIN_OTHERS:
            result.append([surprise(r) for r in (f, *near)])
    return result


def advantage(flagged: list[Reading], others: list[Reading], seed: int = 0) -> dict:
    found = groups(flagged, others)
    markets = len({f.market for f in flagged})
    if not found:
        return {"markets": markets, "compared": 0, "advantage": None, "chance": None,
                "predicts": None}
    # Surprise of each member minus the mean of the rest of its group.
    gaps = [[(s * len(g) - sum(g)) / (len(g) - 1) for s in g] for g in found]
    measured = statistics.fmean(g[0] for g in gaps)
    rng = random.Random(seed)  # noqa: S311 # nosec B311 - a statistic, not a secret
    drawn = sorted(statistics.fmean(rng.choice(g) for g in gaps) for _ in range(SHUFFLES))
    low, high = drawn[int(SHUFFLES * 0.025)], drawn[int(SHUFFLES * 0.975)]
    return {"markets": markets, "compared": len(found), "advantage": measured,
            "chance": (low, high), "predicts": measured > high}


# ── collecting ──────────────────────────────────────────────────────────────

def ask(url: str, **params):
    problem = ""
    for attempt in range(5):
        time.sleep(3 * attempt)
        try:
            r = requests.get(url, params=params, timeout=30)
            if r.status_code == 200:
                return r.json()
            problem = f"HTTP {r.status_code}"
            if r.status_code < 500 and r.status_code != 429:
                break
        except (requests.RequestException, ValueError) as exc:
            problem = type(exc).__name__
    raise SystemExit(f"UNREADABLE: {url} {params}: {problem}")


def all_flags() -> list[dict]:
    flags: dict[str, dict] = {}
    for page in range(1, MAX_PAGES + 1):
        answer = ask(FLAGS_URL, limit=PAGE, page=page)
        if not answer["flags"]:
            if len(flags) != answer["pagination"]["total"]:
                raise SystemExit(f"UNREADABLE: {len(flags)} of {answer['pagination']['total']} flags")
            return list(flags.values())
        flags |= {f["flag_id"]: f for f in answer["flags"]}
    raise SystemExit("UNREADABLE: more flags than MAX_PAGES")


def closed_markets(start: dt.date, end: dt.date) -> dict[str, dict]:
    """Closed markets over MIN_VOLUME whose planned end lies in [start, end)."""
    markets: dict[str, dict] = {}
    for page in range(MAX_PAGES):
        answer = ask(MARKETS_URL, closed="true", limit=PAGE, offset=page * PAGE, order="id",
                     ascending="true", volume_num_min=MIN_VOLUME,
                     end_date_min=f"{start}T00:00:00Z", end_date_max=f"{end}T00:00:00Z")
        if not answer:
            return markets
        markets |= {m["id"]: m for m in answer}
    raise SystemExit(f"UNREADABLE: more markets from {start} to {end} than MAX_PAGES")


def reading(moment: str, market: dict) -> Reading | None:
    """The last price of the first outcome before the moment, and how it ended."""
    settled = settlement_of(market)
    if not settled:
        return None
    when = dt.datetime.fromisoformat(moment)
    token = json.loads(market["clobTokenIds"])[0]
    data = ask(PRICES_URL, token_id=token, as_of=int(when.timestamp()))["data"]
    if not data or when.timestamp() - data[-1]["timestamp"] > MAX_PRICE_AGE.total_seconds():
        return None
    return Reading(moment, market["id"], data[-1]["price"], settled["price"])


def open_at(market: dict, when: dt.datetime) -> bool:
    if not (market.get("startDate") and market.get("closedTime")):
        return False
    return (dt.datetime.fromisoformat(market["startDate"]) < when
            < dt.datetime.fromisoformat(market["closedTime"]))


def collect() -> dict:
    flags = [f for f in all_flags() if f["market_id"].isdigit() and f["settled_at"]]
    moments: dict[str, set[str]] = {}
    for f in flags:
        # To the second: the three flags of one post share their comparison.
        moments.setdefault(f["created_at"][:19] + "+00:00", set()).add(f["market_id"])
    ids = sorted({f["market_id"] for f in flags})
    first = dt.datetime.fromisoformat(min(moments)).date() - dt.timedelta(days=30)
    today = dt.datetime.now(dt.timezone.utc).date()
    # Polymarket answers 422 beyond offset 2000, so no window may hold more.
    weeks = [first - dt.timedelta(weeks=i) for i in range(300, 0, -1)]
    days = [first + dt.timedelta(days=i) for i in range((today - first).days + 180)]
    ends = [*weeks, *days, dt.date(2100, 1, 1)]
    windows = list(zip(ends, ends[1:]))

    with ThreadPoolExecutor(6) as pool:
        flagged_markets = dict(zip(ids, pool.map(lambda i: ask(f"{MARKETS_URL}/{i}"), ids)))
        listed: dict[str, dict] = {}
        for part in pool.map(lambda w: closed_markets(*w), windows):
            listed |= part
        expected = {i for i, m in flagged_markets.items()
                    if m["volumeNum"] >= MIN_VOLUME and m.get("endDate")}
        if missing := expected - listed.keys():
            raise SystemExit(f"UNREADABLE: the list of closed markets lacks {sorted(missing)[:5]}")
        unflagged = [m for i, m in sorted(listed.items()) if i not in flagged_markets]

        def one(item: tuple[str, set[str]]) -> tuple[list[Reading], list[Reading]]:
            moment, flagged_here = item
            when = dt.datetime.fromisoformat(moment)
            flagged = [r for i in sorted(flagged_here) if (r := reading(moment, flagged_markets[i]))]
            candidates = [m for m in unflagged if open_at(m, when)]
            random.Random(moment).shuffle(candidates)  # noqa: S311 # nosec B311 - reproducible draw
            others: list[Reading] = []
            # Drawn until every flagged price has company. The stop looks at
            # prices only, never at how a market ended.
            for m in candidates[:MAX_DRAWS]:
                if all(sum(same_price(o, f) for o in others) >= 2 * MIN_OTHERS for f in flagged):
                    break
                if r := reading(moment, m):
                    others.append(r)
            return flagged, others

        parts = list(pool.map(one, sorted(moments.items())))
    return {"flagged": [r for f, _ in parts for r in f], "others": [r for _, o in parts for r in o]}


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] not in ("collect", "judge"):
        print(__doc__)
        return 2
    path = pathlib.Path(argv[1])
    if argv[0] == "collect":
        path.write_text(json.dumps(collect()), encoding="utf-8")
    stored = json.loads(path.read_text(encoding="utf-8"))
    print(json.dumps(advantage([Reading(*r) for r in stored["flagged"]],
                               [Reading(*r) for r in stored["others"]]), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
