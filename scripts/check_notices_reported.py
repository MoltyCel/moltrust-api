"""Every finding queued by app/notices.py was in a digest.

app/notices.py wrote data/notices.jsonl from 05.10.2026 "for the collected
report", and until 25.12.2026 no report read it (ops DEFEKT-NOTICES-1224). A
queue without a reader looks the same as a queue without findings, so this
compares the two ends: the rows note() wrote, and the digest files
scripts/selftest.py leaves in ~/Downloads/selftest/digest-<slot>.md.

A row is reported here when it is older than SCHWELLE_STUNDEN and no digest
written after it names its check. Rows older than FENSTER_TAGE are left out,
the finding has been standing for days by then. So are rows without a source
field: they are from before the fix and went into the first digest after it.

Output: one line per check, then the count as the last line. UNREADABLE when
the queue or a digest cannot be read.
"""
from __future__ import annotations

import datetime as dt
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import notices, paths  # noqa: E402

UTC = dt.timezone.utc
# Digests are written at 08:00 and 20:00 UTC. A finding waits 12 hours at most,
# 24 when one digest is missed; two missed digests are a finding.
SCHWELLE_STUNDEN = 26
FENSTER_TAGE = 7


def digest_dir() -> str:
    from scripts import selftest
    return selftest.OUTDIR


def own_rows(path: str) -> list[tuple[dt.datetime, str]]:
    out = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            try:
                row = json.loads(raw)
                if row.get("source") == notices.SOURCE:
                    out.append((dt.datetime.fromisoformat(row["at"]), str(row["check"])))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue        # the digest itself names an unreadable line
    return out


def digests(verz: str) -> list[tuple[dt.datetime, str]]:
    out = []
    for p in glob.glob(os.path.join(verz, "digest-*.md")):
        with open(p, encoding="utf-8", errors="replace") as fh:
            out.append((dt.datetime.fromtimestamp(os.path.getmtime(p), UTC), fh.read()))
    return out


def befunde(rows, berichte, now: dt.datetime) -> list[str]:
    seit: dict[str, dt.datetime] = {}
    for at, check in rows:
        alter = now - at
        if alter < dt.timedelta(hours=SCHWELLE_STUNDEN) or alter > dt.timedelta(days=FENSTER_TAGE):
            continue
        # The line app/tagesbericht_eingang.zeilen() writes for an entry.
        if any(wann >= at and f"— {check}, " in text for wann, text in berichte):
            continue
        seit[check] = min(at, seit.get(check, at))
    return [f"{check} in keinem Sammelbericht seit {at:%d.%m.%Y %H:%MZ}"
            for check, at in sorted(seit.items())]


def main(now: dt.datetime | None = None) -> int:
    now = now or dt.datetime.now(UTC)
    try:
        rows = own_rows(paths.data(notices.FILENAME))
    except OSError as e:
        print(f"UNREADABLE: {notices.FILENAME}: {type(e).__name__}")
        return 2
    try:
        berichte = digests(digest_dir())
    except OSError as e:
        print(f"UNREADABLE: Sammelbericht: {type(e).__name__}")
        return 2
    out = befunde(rows, berichte, now)
    for line in out:
        print(line)
    print(len(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
