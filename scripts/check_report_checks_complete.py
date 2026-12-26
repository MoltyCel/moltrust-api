#!/usr/bin/env python3
"""Do the checks behind the daily report still come to a result?

For the invariant c-report-checks-complete. It does not ask the report. Each check
writes its result file as the last thing it does, and only when it got that far,
so the age of that file says when the check last completed, whatever exit code
came back and however the report read it.

Prints one line per check without a recent result, then the count. Read-only.
"""
from __future__ import annotations

import datetime as dt
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from scripts.daily_report import DOWNLOADS, FAILED_RUNS  # noqa: E402

FOLDER = DOWNLOADS
EVIDENCE = {
    "artefact-check": "artefact-check-*.md",
    "did-conformance": "did-conformance-run.json",
}
# The report runs hourly. A result is up to one interval old in normal operation
# and FAILED_RUNS + 1 intervals old when that many runs in a row left none.
MAX_AGE = dt.timedelta(hours=FAILED_RUNS + 1)


def problems(folder: pathlib.Path, now: dt.datetime | None = None) -> list[str]:
    now = now or dt.datetime.now(dt.UTC)
    out = []
    for name, pattern in EVIDENCE.items():
        times = [p.stat().st_mtime for p in folder.glob(pattern)]
        last = dt.datetime.fromtimestamp(max(times), dt.UTC) if times else None
        if last is None or now - last > MAX_AGE:
            seen = last.isoformat(timespec="seconds") if last else "nie"
            out.append(f"{name}: letztes Ergebnis {seen}")
    return out


def main() -> int:
    if not FOLDER.is_dir():
        print(f"UNREADABLE: {FOLDER} fehlt")
        return 2
    found = problems(FOLDER)
    print("\n".join([*found, str(len(found))]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
