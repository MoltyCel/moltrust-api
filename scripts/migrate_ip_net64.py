#!/usr/bin/env python3
"""Cut stored IPv6 values with host bits down to their /64 (ops TRUST-RING-LONG-1216).

Until 17.12.2026 _anonymize_ip kept the host part of a compressed IPv6
address ('2001:db8::a' was stored as '2001:db8::a::0'), see app/ip_anon.py.
This script rewrites every stored IPv6 value in the columns that
_anonymize_ip writes into the form app.ip_anon.anonymize_ip gives today.
IPv4 values are untouched: the old code cut them correctly.

    python3 scripts/migrate_ip_net64.py            # dry run, read-only session
    python3 scripts/migrate_ip_net64.py --apply    # one transaction, then counts

Output per column: IPv6 rows, rows already in the new form, rows rewritten
(or to be rewritten), and rows that cannot be read as an address at all.
Those last ones are set to 'unknown', the value the app stores for a client
without an address: they carry address text the app can no longer judge.
Prints counts only, never an address.
"""
from __future__ import annotations

import argparse
import os
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from app.ip_anon import normalize_stored  # noqa: E402

# Every column app/main.py fills with _anonymize_ip(...).
COLUMNS = (
    ("agents", "registration_ip"),
    ("email_path_registrations", "registration_ip"),
    ("gate_events", "caller_ip"),
    ("request_log", "ip"),
    ("contact_inbox", "ip"),
)


def plan(values):
    """(counts, {old: new}) for the distinct values of one column."""
    counts = {"rows_v6": 0, "already": 0, "rewrite": 0, "unreadable": 0}
    changes = {}
    for value, n in values:
        counts["rows_v6"] += n
        new = normalize_stored(value)
        if new is None:
            counts["unreadable"] += n
            changes[value] = "unknown"
        elif new == value:
            counts["already"] += n
        else:
            counts["rewrite"] += n
            changes[value] = new
    return counts, changes


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)

    import psycopg2

    conn = psycopg2.connect(host="localhost", dbname=os.environ.get("DB_NAME", "moltstack"),
                            user="moltstack", password=os.environ.get("MOLTSTACK_DB_PW", ""))
    conn.set_session(readonly=not args.apply)
    cur = conn.cursor()
    total = 0
    for table, col in COLUMNS:
        cur.execute("SELECT to_regclass(%s) IS NOT NULL", (f"public.{table}",))
        if not cur.fetchone()[0]:
            print(f"{table}.{col}: table missing, skipped")
            continue
        cur.execute(f"SELECT {col}, count(*) FROM {table} WHERE {col} LIKE '%%:%%' GROUP BY 1")  # nosec B608 - table and column come from COLUMNS above
        counts, changes = plan(cur.fetchall())
        if args.apply:
            for old, new in changes.items():
                cur.execute(f"UPDATE {table} SET {col} = %s WHERE {col} = %s", (new, old))  # nosec B608 - table and column come from COLUMNS above
        total += counts["rewrite"] + counts["unreadable"]
        print(f"{table}.{col}: " + ", ".join(f"{k}={v}" for k, v in counts.items()))
    if args.apply:
        conn.commit()
    print(f"{'rewritten' if args.apply else 'to rewrite'}: {total}")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
