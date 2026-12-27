#!/usr/bin/env python3
"""Nobody waits for the count behind GET /stats/usage
(ops DEFEKT-STATS-USAGE-LATENZ-1223).

Two questions, one finding each:

- The route of this checkout, run in this process with an answer older than
  CACHE_SECONDS and a count that never ends: does the previous answer come? No
  network, no database.
- The running API: does it answer within LIVE_LIMIT_S? The defect took 41 to 48
  seconds, but only for the first caller after the five minutes, so this one GET
  would often have missed it. It sees a count that every caller waits for.

Last line is the number of findings, or UNREADABLE with a reason. Exit 0, 1, 2.
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import sys
import time
import urllib.request
from contextlib import asynccontextmanager

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from app import public_usage  # noqa: E402

URL = "https://api.moltrust.ch" + public_usage.PATH
ROUTE_LIMIT_S = 2.0
# The ticker on moltrust.ch gives up after 8 seconds. An answer takes 0.2 to 0.5.
LIVE_LIMIT_S = 5.0
GIVE_UP_S = 90


class Unreadable(Exception):
    """The API could not be asked. Never the same as a quick answer."""


class _Pool:
    @asynccontextmanager
    async def acquire(self):
        yield self

    async def fetchval(self, *_args):
        return None


async def _never(*_args):
    await asyncio.Event().wait()


async def route_waits(module=public_usage) -> bool:
    """True if the route holds back an expired answer until the count is done."""
    previous = {"previous": "answer"}
    module._pool = _Pool
    module.compute = _never
    module._cache = {"at": time.monotonic() - module.CACHE_SECONDS - 1, "body": previous}
    try:
        response = await asyncio.wait_for(module.usage_stats(None), ROUTE_LIMIT_S)
    except asyncio.TimeoutError:
        return True
    return json.loads(response.body) != previous


def live_seconds(url: str = URL) -> float:
    req = urllib.request.Request(url, headers={"User-Agent": "MolTrust-Selftest/1.0"})
    began = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=GIVE_UP_S) as r:  # nosec B310 - fixed https URL
            r.read()
    except OSError as exc:
        raise Unreadable(f"{url}: {type(exc).__name__}") from exc
    return time.monotonic() - began


def main(waits=route_waits, live=live_seconds) -> int:
    found = 0
    if asyncio.run(waits()):
        print("the route holds back an answer older than five minutes until the count is done")
        found += 1
    try:
        seconds = live()
    except Unreadable as exc:
        print(f"UNREADABLE: {exc}")
        return 2
    if seconds > LIVE_LIMIT_S:
        print(f"the running API took {seconds:.1f} s to answer, more than {LIVE_LIMIT_S:.0f}")
        found += 1
    print(found)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
