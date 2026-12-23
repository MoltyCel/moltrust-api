#!/usr/bin/env python3
"""Cut the stored caller addresses of /x402/verify down to their network, once.

Until the deploy of ops FIX-X402-VERIFY-IP-1223 the route wrote the full address
into x402_verify_calls.caller_ip. This script rewrites every stored value into
the form app.ip_anon.anonymize_ip gives today: the /24 (IPv4) or /64 (IPv6).
Addresses older than 30 days are cleared by agents/retention_cleanup.py.

    python3 scripts/migrate_x402_caller_ip.py            # dry run, read-only session
    python3 scripts/migrate_x402_caller_ip.py --apply    # one transaction, then counts

Prints counts only, never an address. A second run finds nothing to rewrite.
"""
from __future__ import annotations

import argparse
import os
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from app.ip_anon import anonymize_ip  # noqa: E402


def migrate(conn, apply: bool) -> dict:
    """{"rows": rows with a value, "rewrite": rows not in the short form}."""
    counts = {"rows": 0, "rewrite": 0}
    with conn.cursor() as cur:
        cur.execute("SELECT caller_ip, count(*) FROM x402_verify_calls "
                    "WHERE caller_ip IS NOT NULL GROUP BY 1")
        for value, n in cur.fetchall():
            counts["rows"] += n
            short = anonymize_ip(value)
            if short == value:
                continue
            counts["rewrite"] += n
            if apply:
                cur.execute("UPDATE x402_verify_calls SET caller_ip = %s WHERE caller_ip = %s",
                            (short, value))
    return counts


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)

    import psycopg2

    # No host: the local socket, where PostgreSQL knows the account.
    conn = psycopg2.connect(dbname=os.environ.get("DB_NAME", "moltstack"), user="moltstack")
    conn.set_session(readonly=not args.apply)
    try:
        counts = migrate(conn, args.apply)
        conn.commit()
    finally:
        conn.close()
    print(f"x402_verify_calls.caller_ip: rows with a value={counts['rows']}, "
          f"{'rewritten' if args.apply else 'to rewrite'}={counts['rewrite']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
