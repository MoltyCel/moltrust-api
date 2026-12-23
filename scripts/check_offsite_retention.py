#!/usr/bin/env python3
"""For the invariant c-offsite-retention: does the off-site repository hold no
more than the retention allows?

scripts/offsite_backup.sh keeps 7 daily, 4 weekly and 6 monthly snapshots per
tag. This check asks the repository, not the script, and counts per tag:

  - number: at most 7 + 4 + 6 snapshots. A normal day holds fewer, because the
    newest snapshot counts for its day, its week and its month.
  - age: none older than six months of 31 days. A snapshot the policy does not
    reach raises the number only once, but its age every day.
  - rule: every snapshot belongs to the host and to one of the tags that
    offsite_backup.sh applies the policy to. Any other one would stay forever.

The numbers stand here and in offsite_backup.sh; tests/test_check_offsite_retention.py
keeps the two equal.

Prints one line per finding (German, it goes to Telegram as it is) and the count
as the last line. A repository that does not answer, or a list without a
snapshot of tag daily, is UNREADABLE and never green. It reads with --no-lock
and removes nothing.
"""
import collections
import datetime as dt
import json
import os
import subprocess
import sys

KEEP = {"daily": 7, "weekly": 4, "monthly": 6}
HOST = "moltstack"
TAGS = ("daily", "daily-db")
MAX_COUNT = sum(KEEP.values())
MAX_AGE_DAYS = KEEP["monthly"] * 31


def day(snap: dict) -> dt.date:
    return dt.date.fromisoformat(snap["time"][:10])


def findings(snaps: list, today: dt.date) -> list:
    groups, strange = collections.defaultdict(list), collections.Counter()
    for s in snaps:
        tag = next((t for t in s.get("tags") or [] if t in TAGS), None)
        if s["hostname"] == HOST and tag:
            groups[tag].append(day(s))
        else:
            strange[(s["hostname"], ",".join(s.get("tags") or []) or "ohne")] += 1
    if not groups["daily"]:
        raise ValueError("no snapshot of tag daily")
    out = []
    for tag, days in sorted(groups.items()):
        if len(days) > MAX_COUNT:
            out.append(f"Im Sicherungsspeicher liegen {len(days)} Staende mit Tag {tag}, erlaubt sind "
                       f"hoechstens {MAX_COUNT} (7 taegliche, 4 woechentliche, 6 monatliche).")
        age = (today - min(days)).days
        if age > MAX_AGE_DAYS:
            out.append(f"Der aelteste Stand mit Tag {tag} im Sicherungsspeicher ist {age} Tage alt "
                       f"({min(days)}), erlaubt sind hoechstens {MAX_AGE_DAYS}.")
    for (host, tag), n in sorted(strange.items()):
        out.append(f"Fuer {n} Staende im Sicherungsspeicher gilt keine Aufbewahrungsregel "
                   f"(Host {host}, Tag {tag}).")
    return out


def read() -> list:
    """The list of snapshots. offsite.env is a shell file, so a shell reads it."""
    home = os.path.expanduser("~")
    p = subprocess.run(
        ["bash", "-c", 'set -a; . "$1" || exit 1; set +a; exec "$2" snapshots --no-lock --json', "_",
         os.environ.get("OFFSITE_ENV") or f"{home}/.config/restic/offsite.env",
         os.environ.get("RESTIC_BIN") or f"{home}/bin/restic"],
        capture_output=True, text=True, timeout=120)
    if p.returncode:
        # stderr can name the address of the storage; it is not passed on
        raise ValueError(f"restic snapshots ended with code {p.returncode}")
    return json.loads(p.stdout)


def main() -> int:
    try:
        found = findings(read(), dt.datetime.now(dt.timezone.utc).date())
    except subprocess.TimeoutExpired:
        print("UNREADABLE: Sicherungsspeicher antwortet nicht (120 s)")
        return 2
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"UNREADABLE: Liste der Sicherungen nicht lesbar ({type(exc).__name__}: {exc})")
        return 2
    for line in found:
        print(line)
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
