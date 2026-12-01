"""x402 conversion line for the daily stats (ops X402-FIX, Lars 01.12.2026).

The plain count of 402 answers is no measure of demand: from 21.11. to 01.12.2026,
83 % of the foreign 402 answers went to self-declared uptime monitors and 8 % to
directory crawlers and indexers (ops/x402-konversion/befund.md in
moltrust-security). This line relates paying wallets to the callers that are left
after those are taken out.

Read-only, last 7 days:

- callers: distinct IPs that got a 402 from request_log, outside our own hosts
  (OWN_IP_PREFIXES, as in scripts/ari1_resubmission.py), whose user agent is not
  classified as monitor, crawler or indexer by classify().
- paying wallets: distinct senders in payment_events outside app/own_addresses.py.

The two sets are not linked (a payment carries no IP), so the rate is paying
wallets over qualified callers, labelled as such. A failed read prints
"not available", never a zero.

    python3 scripts/x402_conversion.py
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.own_addresses import OWN_ADDRESSES  # noqa: E402

OWN_IP_PREFIXES = ("57.129.23.", "46.225.175.", "127.0.0.1", "10.")

# Order matters: an indexer that also calls itself a probe is an indexer.
_INDEXER = re.compile(r"bazaar|coinbase|cdp")
_MONITOR = re.compile(r"probe|prober|monitor|health|uptime|status|liveness|reliability|paycheck|observer")
_CRAWLER = re.compile(r"crawl|index|census|directory|roster|etl|router|bot\b|bot/|spider|scan|rank|research")


def classify(user_agent: str) -> str:
    """indexer, monitor, crawler or caller. An empty user agent is a caller."""
    ua = (user_agent or "").lower()
    if _INDEXER.search(ua):
        return "indexer"
    if _MONITOR.search(ua):
        return "monitor"
    if _CRAWLER.search(ua):
        return "crawler"
    return "caller"


def _ip_clause(col: str) -> str:
    return " AND ".join(f"{col} NOT LIKE '{p}%'" for p in OWN_IP_PREFIXES)


# Built from module constants only (OWN_IP_PREFIXES, OWN_ADDRESSES).
Q_402 = ("SELECT COALESCE(user_agent, ''), ip FROM request_log WHERE status_code = 402 "  # nosec B608
         "AND ts > now() - interval '7 days' AND ip IS NOT NULL AND " + _ip_clause("ip")
         + " GROUP BY 1, 2")
Q_PAYERS = ("SELECT COUNT(DISTINCT lower(from_address)) FROM payment_events "  # nosec B608
            "WHERE received_at > now() - interval '7 days' AND lower(from_address) NOT IN ("
            + ", ".join(f"'{a}'" for a in sorted(OWN_ADDRESSES)) + ")")


def psql_rows(sql: str) -> list[list[str]]:
    out = subprocess.run(
        ["psql", "-h", "localhost", "-U", os.environ.get("DB_USER", "moltstack"),
         "-d", os.environ.get("DB_NAME", "moltstack"), "-X", "-q", "-t", "-A", "-F", "\t",
         "-v", "ON_ERROR_STOP=1", "-c", sql],
        check=True, capture_output=True, text=True).stdout
    return [line.split("\t") for line in out.splitlines() if line.strip()]


def conversion_line(run=psql_rows) -> str:
    rows = run(Q_402)
    by_ip: dict[str, set[str]] = {}
    for ua, ip in rows:
        by_ip.setdefault(ip, set()).add(classify(ua))
    # An IP counts as a caller only if none of its user agents is a monitor,
    # crawler or indexer: one address serving both is not a buyer we can see.
    callers = sum(1 for kinds in by_ip.values() if kinds == {"caller"})
    excluded = len(by_ip) - callers
    payers = int(run(Q_PAYERS)[0][0])
    rate = f"{100 * payers / callers:.1f}%" if callers else "n/a"
    return (f"x402 conversion 7d, monitors/crawlers/indexers excluded: {payers} paying wallets / "
            f"{callers} callers = {rate} (excluded {excluded} of {len(by_ip)} IPs with a 402)")


def main() -> int:
    try:
        print(conversion_line())
    except (subprocess.CalledProcessError, FileNotFoundError, IndexError, ValueError) as e:
        print(f"x402 conversion: not available ({type(e).__name__})")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
