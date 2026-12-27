"""Reports and logs that name callers go after 30 days, like the request log
(ops FIX-AUSWERTUNG-NETZE-1224).

The privacy policy says that entries in the API request log are deleted after 30 days.
The daily reports, the selftest digests and four logs copy networks out of it. Until
December 2026 the reports had no limit, and logrotate kept the logs for about nine weeks.

scripts/selftest.py calls clear_expired() with every digest, twice a day. A file is judged
by the day in its name, never by its mtime: a copy or a chmod must not extend it. Files
with another name stay, and so do the live logs.

    python -m app.report_retention      number of files beyond the limit, for the invariant
"""
from __future__ import annotations

import datetime as dt
import os
import re
import sys

from app import ablage, paths

LIMIT_DAYS = 30
# logrotate runs weekly and dates a copy with the day of the rotation, so the first line
# in it is up to seven days older than its name says.
ROTATION_DAYS = 7
LOGS = ("mcp_calls", "selftest", "security_report", "traffic_monitor")


def digest_dir() -> str:
    from scripts import selftest
    return selftest.OUTDIR


def rules():
    """(directory, file name with the day in it, days). Resolved on every call."""
    return (
        (ablage.verzeichnis(), re.compile(r"(\d{4}-\d\d-\d\d)\.md"), LIMIT_DAYS),
        (digest_dir(), re.compile(r"digest-(\d{4}-\d\d-\d\d)T\d\d\.md"), LIMIT_DAYS),
        (paths.logs(""), re.compile(rf"(?:{'|'.join(LOGS)})\.log-(\d{{8}})(?:\.gz)?"),
         LIMIT_DAYS - ROTATION_DAYS),
    )


def expired(now: dt.datetime | None = None, grace_days: int = 0) -> list[str]:
    """Paths of the files beyond their limit. A missing directory holds none."""
    today = (now or dt.datetime.now(dt.timezone.utc)).date()
    out = []
    for directory, name, days in rules():
        try:
            entries = sorted(os.listdir(directory))
        except FileNotFoundError:
            continue
        for entry in entries:
            m = name.fullmatch(entry)
            if not m:
                continue
            try:
                day = dt.date.fromisoformat(re.sub(r"^(\d{4})(\d\d)(\d\d)$", r"\1-\2-\3", m.group(1)))
            except ValueError:
                continue
            if (today - day).days > days + grace_days:
                out.append(os.path.join(directory, entry))
    return out


def clear_expired(now: dt.datetime | None = None) -> int:
    """Delete them, and say how many went. An OSError reaches the caller."""
    files = expired(now)
    for path in files:
        os.remove(path)
    return len(files)


def main() -> int:
    try:
        # One day on top for the time between two digests.
        late = expired(grace_days=1)
    except OSError as exc:
        print(f"UNREADABLE: {type(exc).__name__}")
        return 2
    for path in late:
        print(f"  {os.path.basename(path)}")
    print(len(late))
    return 0


if __name__ == "__main__":
    sys.exit(main())
