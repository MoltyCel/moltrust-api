"""ARI-1 re-submission check for the Monday daily stats (ops ARI-1, Lars 01.12.2026).

ARI-1 ("Agent Risk Intelligence") was closed with recommendation (c) later.
It goes back to Lars only once one of three thresholds is met; this script
measures them, read-only, over the last 7 days:

1. Paid foreign calls: payment_events rows whose sender is none of our own
   wallets (app/own_addresses.py). payment_events carries no endpoint, so this
   counts every foreign x402 payment to us, a superset of the /api/agent/*,
   /api/sybil/scan and /api/market/check calls the threshold names. Threshold 50.
2. Foreign checks: gate_events plus x402_verify_calls from caller IPs outside
   our own hosts (OWN_IP_PREFIXES, the prefixes of scripts/gate_measure.py and
   app/usage.py). Threshold 1,000.
3. ERC-8004 inventory refreshed: the newest erc8004_outreach.first_seen lies
   within the last 7 days. On 01.12.2026 it is the single snapshot of 09.04.

Output is one line for daily_stats.sh. A met threshold says so and names the
next step; a failed read prints "not available", never a zero.

    python3 scripts/ari1_resubmission.py
"""
from __future__ import annotations

import datetime as _dt
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.own_addresses import OWN_ADDRESSES  # noqa: E402

PAID_MIN = 50
CHECKS_MIN = 1000
FRESH_DAYS = 7
OWN_IP_PREFIXES = ("57.129.23.", "46.225.175.", "127.0.0.1", "10.")


def _own_ip_clause(col: str) -> str:
    return " AND ".join(f"{col} NOT LIKE '{p}%'" for p in OWN_IP_PREFIXES)


def _own_addr_list() -> str:
    return ", ".join(f"'{a}'" for a in sorted(OWN_ADDRESSES))


# The two queries below are built from module constants (OWN_ADDRESSES,
# OWN_IP_PREFIXES); no caller input reaches them.
_PAID_WHERE = "lower(from_address) NOT IN (" + _own_addr_list() + ")"
_GATE_WHERE = "caller_ip IS NOT NULL AND " + _own_ip_clause("caller_ip")

Q_PAID = ("SELECT COUNT(*) FROM payment_events WHERE received_at > now() - interval '7 days' AND "  # nosec B608
          + _PAID_WHERE)

Q_CHECKS = ("SELECT (SELECT COUNT(*) FROM gate_events WHERE created_at > now() - interval '7 days' AND "  # nosec B608
            + _GATE_WHERE + ") + (SELECT COUNT(*) FROM x402_verify_calls "
            "WHERE called_at > now() - interval '7 days' AND " + _GATE_WHERE + ")")

Q_ERC8004_NEWEST = "SELECT COALESCE(to_char(max(first_seen), 'YYYY-MM-DD'), '') FROM erc8004_outreach"


def psql_rows(sql: str) -> list[list[str]]:
    out = subprocess.run(
        ["psql", "-h", "localhost", "-U", os.environ.get("DB_USER", "moltstack"),
         "-d", os.environ.get("DB_NAME", "moltstack"), "-X", "-q", "-t", "-A",
         "-v", "ON_ERROR_STOP=1", "-c", sql],
        check=True, capture_output=True, text=True).stdout
    return [line.split("|") for line in out.splitlines() if line.strip()]


def check_line(run=psql_rows, today: _dt.date | None = None) -> str:
    today = today or _dt.datetime.now(_dt.timezone.utc).date()
    paid = int(run(Q_PAID)[0][0])
    checks = int(run(Q_CHECKS)[0][0])
    newest = run(Q_ERC8004_NEWEST)[0][0] if run(Q_ERC8004_NEWEST) else ""
    fresh = bool(newest) and (today - _dt.date.fromisoformat(newest)).days <= FRESH_DAYS
    met = []
    if paid >= PAID_MIN:
        met.append("paid")
    if checks >= CHECKS_MIN:
        met.append("checks")
    if fresh:
        met.append("erc8004")
    figures = (f"paid foreign 7d {paid}/{PAID_MIN}, foreign checks 7d {checks}/{CHECKS_MIN}, "
               f"ERC-8004 newest {newest or 'none'}")
    if met:
        return (f"ARI-1 re-submission: THRESHOLD MET ({', '.join(met)}): {figures}. "
                "Submit ops/ari-1/machbarkeit.md to Lars again.")
    return f"ARI-1 re-submission: no threshold met ({figures})"


def main() -> int:
    try:
        print(check_line())
    except (subprocess.CalledProcessError, FileNotFoundError, IndexError, ValueError) as e:
        print(f"ARI-1 re-submission: not available ({type(e).__name__})")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
