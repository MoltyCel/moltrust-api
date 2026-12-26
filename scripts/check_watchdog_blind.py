#!/usr/bin/env python3
"""Every check the watchdog could not measure is being counted, and reported in time.

agents/watchdog.py counts per key how long a check has been blind and sends one
line past BLIND_HOURS. Until 2026-12-23 it did not count at all, and a source
that was gone for good stood as ❔ in the log and nowhere else (ops
WATCHDOG-BLIND-DAUER-1223). If that count breaks again the symptom is silence,
so this compares two things the watchdog writes separately: the ❔ lines of its
log and data/watchdog_alert_state.json.

For every ❔ in the last finished run it asks three questions:

  1. does the state carry a blind time for that key at all
  2. does it start where the unbroken row of ❔ in the log starts
  3. past BLIND_HOURS, has the finding been sent

Only runs younger than agents/watchdog.py on disk are read: an older run was
written by the code before the deploy and says nothing about this one.

    python3 scripts/check_watchdog_blind.py

The count goes to stdout, the findings to stderr. Exit 2 when the log or the
state cannot be read.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import rotated_logs  # noqa: E402

WATCHDOG = os.path.join(ROOT, "agents", "watchdog.py")
LOG_FILE = os.path.join(ROOT, "logs", "watchdog.log")
STATE_FILE = os.path.join(ROOT, "data", "watchdog_alert_state.json")
# About a week of hourly runs at some thirty lines each. The first question
# needs one run, the second only as much history as there is.
TAIL = 6000
# The state is not saved in a run whose message was not delivered, so the count
# may start a run or two after the first ❔.
SLACK_HOURS = 2

RUN = re.compile(r"Watchdog run at (\d{4}-\d\d-\d\d \d\d:\d\d) UTC")
VERDICT = re.compile(r"\] [A-Z]+:   (❔|✅|❌|ℹ️) (.+?): (.*)$")
FINISHED = "healthcheck ping: "
SUMMARY = re.compile(r"❔ \d+ Oberflächen nicht lesbar")
# Switched off by Lars (ops X-PAUSE): not measured on purpose.
PAUSED = "nicht geprüft, pausiert"


class Unreadable(Exception):
    """Neither a finding nor an all-clear."""


def blind_hours() -> int:
    """BLIND_HOURS, read from the source: importing the watchdog needs its venv."""
    with open(WATCHDOG, encoding="utf-8") as fh:
        m = re.search(r"^BLIND_HOURS = (\d+)$", fh.read(), re.M)
    if not m:
        raise Unreadable("BLIND_HOURS nicht in agents/watchdog.py")
    return int(m.group(1))


def finished_runs(lines: list) -> list:
    """[(start, {name: blind})] of every run that reached its end, oldest first."""
    runs, start, seen = [], None, {}
    for line in lines:
        m = RUN.search(line)
        if m:
            start = datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").replace(
                tzinfo=datetime.timezone.utc)
            seen = {}
        elif start is None or SUMMARY.search(line):
            continue
        elif FINISHED in line:
            runs.append((start, seen))
            start = None
        else:
            v = VERDICT.search(line)
            if v:
                glyph, name, detail = v.groups()
                blind = glyph == "❔" and not detail.startswith(PAUSED)
                # One name can print twice (XBudget, then the crash of XSpend
                # under the same label): blind once is blind.
                seen[name] = seen.get(name, False) or blind
    return runs


def _z(when: datetime.datetime) -> str:
    return when.strftime("%Y-%m-%d %H:%MZ")


def findings(lines: list, state: dict, deployed: float) -> list:
    """What the log calls blind and the state does not carry the right way."""
    runs = finished_runs(lines)
    if not runs:
        raise Unreadable("kein beendeter Lauf im Log")
    runs = [r for r in runs if r[0].timestamp() >= deployed]
    if not runs:
        print("kein Lauf seit dem letzten Deploy des Watchdogs", file=sys.stderr)
        return []
    limit = blind_hours()
    last, verdicts = runs[-1]
    out = []
    for name in sorted(n for n, blind in verdicts.items() if blind):
        blind = (state.get(name) or {}).get("blind") or {}
        if not blind.get("since"):
            out.append(f"{name}: im Log nicht messbar, im Alarmzustand ohne Dauer")
            continue
        since = datetime.datetime.fromisoformat(blind["since"])
        first = last
        for start, seen in reversed(runs):
            if name not in seen:
                continue  # a weekly check on another day
            if not seen[name]:
                break
            first = start
        if (since - first).total_seconds() > SLACK_HOURS * 3600:
            out.append(f"{name}: seit {_z(first)} nicht messbar, "
                       f"gezaehlt erst ab {_z(since)}")
            continue
        hours = (last - since).total_seconds() / 3600
        if hours >= limit and not blind.get("reported"):
            out.append(f"{name}: seit {hours:.0f} h nicht messbar und nicht gemeldet")
    return out


def main() -> int:
    try:
        lines = rotated_logs.tail_lines(LOG_FILE, TAIL)
        with open(STATE_FILE, encoding="utf-8") as fh:
            state = json.load(fh)
        found = findings(lines, state, os.path.getmtime(WATCHDOG))
    except (OSError, ValueError, Unreadable) as e:
        print(f"nicht lesbar: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    for f in found:
        print(f, file=sys.stderr)
    print(len(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
