"""No check stays red in the supervise workflow without a finding that names it.

agents/supervision.py sends three kinds of red at once and writes the rest to
data/notices.jsonl "for the collected report". No report ever read that file.
From 17.12. to 23.12.2026 supervise was red in 22 scheduled runs, its log said
only "selftest reported red", and nobody had the name of the check.

This reads data/supervision_history.jsonl, one row per run, and reports every
check that is red in the newest run and was red without a break in the runs
before it, over at least two runs and SCHWELLE_STUNDEN. One red run is left
out: the next one is hours away and often clears it.

Not reported here:
  - a check supervision.py sends at once (supervision.exception_for);
  - a check in ~/selftest/bekannte-abweichungen.json that has not expired.

Output: one line per check, then the count as the last line. The line carries
no counter and no detail text, both change from run to run and would make the
same finding a new message each time. The detail is in data/notices.jsonl.
UNREADABLE when the history or the register cannot be read, or when the newest
run is older than ALT_STUNDEN: an old row says nothing about now.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agents import supervision  # noqa: E402
from scripts import selftest_throttle as throttle  # noqa: E402

UTC = dt.timezone.utc
# GitHub delivers the four daily runs 4 to 10 hours apart. Three hours is below
# every regular gap and above two runs started by hand one after the other.
SCHWELLE_STUNDEN = 3
# The longest gap between two runs in December 2026 was 18 hours.
ALT_STUNDEN = 30
# A run that returned no readable result has no list of checks.
OHNE_ERGEBNIS = "supervise/ergebnis"


class Unlesbar(Exception):
    """The source could not be read, so there is no number."""


def laeufe(path: str) -> list[dict]:
    """The read-only runs, oldest first. A heal run repeats the check before it."""
    try:
        with open(path, encoding="utf-8") as fh:
            lines = [z for z in fh if z.strip()]
    except OSError as e:
        raise Unlesbar(f"{os.path.basename(path)}: {type(e).__name__}") from e
    out = []
    for i, z in enumerate(lines, 1):
        try:
            r = json.loads(z)
            r["_at"] = supervision.parse_ts(r["at"])
        except (ValueError, KeyError, TypeError) as e:
            raise Unlesbar(f"Zeile {i} der Historie: {type(e).__name__}") from e
        if r["_at"] is None:
            raise Unlesbar(f"Zeile {i} der Historie: kein Zeitstempel")
        if r.get("mode", "check") == "check":
            out.append(r)
    if not out:
        raise Unlesbar("kein Lauf in der Historie")
    return sorted(out, key=lambda r: r["_at"])


def rot(lauf: dict) -> set[str]:
    if lauf.get("light") == "broken":
        return {OHNE_ERGEBNIS}
    return {k for k, v in (lauf.get("offenders") or {}).items()
            if v.get("light") == supervision.RED}


def befunde(runs: list[dict], bekannt: set[str], now: dt.datetime) -> list[str]:
    neuester = runs[-1]
    if now - neuester["_at"] > dt.timedelta(hours=ALT_STUNDEN):
        raise Unlesbar(f"juengster Lauf vom {neuester['_at']:%d.%m.%Y %H:%M}Z")
    out = []
    for check in sorted(rot(neuester)):
        if check in bekannt or supervision.exception_for(check):
            continue
        seit = neuester["_at"]
        for r in reversed(runs[:-1]):
            if check not in rot(r):
                break
            seit = r["_at"]
        if neuester["_at"] - seit >= dt.timedelta(hours=SCHWELLE_STUNDEN):
            out.append(f"{check} rot seit {seit:%d.%m.%Y %H:%MZ}")
    return out


def bekannte(now: dt.datetime) -> set[str]:
    try:
        entries = throttle.load_register()
    except (OSError, ValueError) as e:
        raise Unlesbar(f"bekannte-abweichungen.json: {type(e).__name__}") from e
    token = os.environ.get("MOLTYCEL_GH_TOKEN", "")
    return {e["invariante"] for e in entries
            if e["befund"] == "FAIL" and not throttle.expired(e, now, token=token)}


def main() -> int:
    now = dt.datetime.now(UTC)
    try:
        out = befunde(laeufe(supervision.HISTORY), bekannte(now), now)
    except Unlesbar as e:
        print(f"UNREADABLE: {e}")
        return 2
    for line in out:
        print(line)
    print(len(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
