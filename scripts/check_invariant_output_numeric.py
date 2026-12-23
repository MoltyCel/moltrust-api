#!/usr/bin/env python3
"""Does every invariant that compares numbers also print one?

For the invariant c-invariant-output-is-a-number. scripts/selftest.py casts the
last line of a query to a number. A check that ends on "befunde=0" or on a
sentence is red in every run, finding or not, and a real finding looks like
every other hour.

Read from the run reports, not from the code: the reports hold what each query
printed on the server, for shell and SQL alike, and running the queries a second
time would repeat their side effects (a repair, a dispatch, a message). The
current run is written at its end, so this sees the runs before it: a broken
check is named one run after it arrives, and a fixed one is dropped one run
after the fix.

Prints one line per invariant without a number, then the count. Read-only.
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from scripts import selftest  # noqa: E402

NUMERIC = ("eq", "lte", "gte")
# How selftest.judge() begins its answer when the last line is no number.
NO_NUMBER = "kein Zahlenwert"
# Appended by the runner to the detail of a known state.
SUFFIXES = (" · bekannter Zustand", " · ÜBERFÄLLIG")
# The daily run starts at 04:00 UTC, so its last result is up to a day old, plus
# the run itself and a run that starts late.
WINDOW = dt.timedelta(hours=30)


class Unreadable(Exception):
    pass


def latest_results(folder: pathlib.Path, now: dt.datetime) -> dict[str, dict]:
    """{invariant id: its newest result within WINDOW}, over the full runs."""
    newest: dict[str, tuple[dt.datetime, dict]] = {}
    day = (now - WINDOW).date()
    while day <= now.date():
        path = folder / f"{day.isoformat()}.json"
        day += dt.timedelta(days=1)
        if not path.exists():
            continue
        try:
            for run in json.loads(path.read_text(encoding="utf-8")):
                at = dt.datetime.fromisoformat(run["finished"])
                if now - at > WINDOW:
                    continue
                for r in run["ergebnisse"]:
                    if r["id"] not in newest or at >= newest[r["id"]][0]:
                        newest[r["id"]] = (at, r)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise Unreadable(f"{path.name}: {type(exc).__name__}") from exc
    if not newest:
        raise Unreadable(f"no run report within {WINDOW.total_seconds() / 3600:.0f} h in {folder}")
    return {i: r for i, (_, r) in newest.items()}


def last_value(inv: dict, result: dict) -> str | None:
    """What stood where the number belongs, or None if a number did or nobody can tell."""
    if result.get("status") in ("OK", "ERROR"):
        return None          # judged as a number, or no output at all and reported as such
    detail = str(result.get("detail") or "")
    for suffix in SUFFIXES:
        detail = detail.split(suffix)[0]
    if detail.startswith(NO_NUMBER):
        return detail[len(NO_NUMBER):].strip(" :")
    if detail.startswith("unlesbarer Messwert") or not inv.get("detail_aus_wert"):
        return None
    # detail_aus_wert replaces the verdict by the output itself, lines joined by
    # " | ". Cut short, its last line is gone; the finding is in the report anyway.
    if result.get("detail_eintraege_gezeigt") != result.get("detail_eintraege_gesamt"):
        return None
    last = detail.split(" | ")[-1].strip()
    try:
        float(last)
    except ValueError:
        return repr(last[:60])
    return None


def problems(catalogue: list[dict], results: dict[str, dict]) -> tuple[list[str], int]:
    """(one line per invariant without a number, how many were looked at)."""
    out, seen = [], 0
    for inv in catalogue:
        op = (inv.get("erwartung") or {}).get("operator") if not inv.get("broken") else None
        if op not in NUMERIC or inv.get("id") not in results:
            continue
        seen += 1
        value = last_value(inv, results[inv["id"]])
        if value is not None:
            out.append(f"{inv['id']}: letzte Zeile ist keine Zahl: {value}")
    return out, seen


def main(folder: str | None = None, now: dt.datetime | None = None) -> int:
    now = now or dt.datetime.now(dt.timezone.utc)
    try:
        results = latest_results(pathlib.Path(folder or selftest.OUTDIR), now)
        found, seen = problems(selftest.load_catalogue(), results)
        if not seen:
            raise Unreadable("no result of a numeric invariant in the run reports")
    except Unreadable as exc:
        print(f"UNREADABLE: {exc}")
        return 2
    print(f"{seen} Invarianten mit Zahlenvergleich gelesen")
    print("\n".join([*found, str(len(found))]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
