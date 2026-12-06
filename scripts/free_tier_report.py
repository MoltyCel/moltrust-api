"""Free x402 calls: one line for scripts/daily_stats.sh (ops ADOPT-2-FREETIER, criterion 6).

MoltGuard grants ten free calls per proven identity and month on its priced
read routes (moltguard src/services/free-tier.ts) and writes one row per free
call to x402_free_calls. This line reports what the job asks to watch:

- free calls on the last complete UTC day;
- foreign wallets with at least one free call in the last 30 days, and how
  many of them later paid: a payment_events row from the same address after
  their first free call;
- foreign DIDs with a free call in the same window (they cannot be linked to a
  payment, so they stand alone);
- the gate discount rate on the last complete UTC day: gate_decisions rows
  with a `via` over all rows.

Own systems are left out: wallets in app.own_addresses.OWN_ADDRESSES, DIDs of
own_agents and own_test platforms (scripts.returning_keys.own_definitions, one
list of what is ours), and calls from our own networks (the /24 of the server,
the operator /24 of app.funnel.INTERNAL_IP_PREFIXES, loopback and private
ranges).

Read-only. A failed read prints "not available", never a zero.

    python3 scripts/free_tier_report.py
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.funnel import INTERNAL_IP_PREFIXES  # noqa: E402
from app.own_addresses import OWN_ADDRESSES  # noqa: E402
from scripts.returning_keys import own_definitions  # noqa: E402

WINDOW_DAYS = 30

# x402_free_calls.net is "a.b.c.0/24" (or an IPv6 /48); these match it by prefix.
OWN_NET_LIKE = ("46.225.175.", "127.0.0.", "10.", "192.168.", "172.16.")


def _quote(v: str) -> str:
    if "'" in v:
        raise ValueError(f"quote in a constant: {v!r}")
    return "'" + v + "'"


def queries() -> tuple[str, str, str]:
    platforms, dids = own_definitions()
    nets = list(OWN_NET_LIKE) + list(INTERNAL_IP_PREFIXES)
    not_own_net = " AND ".join(f"f.net NOT LIKE {_quote(p + '%')}" for p in nets)
    not_own_wallet = f"f.identity NOT IN ({', '.join(map(_quote, sorted(OWN_ADDRESSES)))})"
    not_own_did = (
        f"f.identity NOT IN ({', '.join(map(_quote, dids))}) "  # nosec B608 - module constants via _quote
        "AND NOT EXISTS (SELECT 1 FROM agents a WHERE a.did = f.identity AND "
        f"(a.agent_type = 'system' OR coalesce(a.platform, '') IN ({', '.join(map(_quote, platforms))})))")
    day = ("f.ts >= (now() AT TIME ZONE 'UTC')::date - 1 "
           "AND f.ts < (now() AT TIME ZONE 'UTC')::date")
    # Joined from module constants only (own lists, network prefixes, the
    # window), each value quoted by _quote.
    q_day = ("SELECT count(*) FROM x402_free_calls f WHERE " + day + " AND " + not_own_net  # nosec B608
             + " AND ((f.identity_kind = 'wallet' AND " + not_own_wallet + ") OR "
             + "(f.identity_kind = 'did' AND " + not_own_did + "))")
    q_ids = "".join([  # nosec B608
        "WITH w AS (SELECT f.identity AS addr, min(f.ts) AS first_free FROM x402_free_calls f ",
        "WHERE f.identity_kind = 'wallet' AND f.ts >= now() - interval '", str(int(WINDOW_DAYS)), " days' ",
        "AND ", not_own_net, " AND ", not_own_wallet, " GROUP BY 1), ",
        "d AS (SELECT DISTINCT f.identity FROM x402_free_calls f ",
        "WHERE f.identity_kind = 'did' AND f.ts >= now() - interval '", str(int(WINDOW_DAYS)), " days' ",
        "AND ", not_own_net, " AND ", not_own_did, ") ",
        "SELECT (SELECT count(*) FROM w), ",
        "(SELECT count(*) FROM w WHERE EXISTS (SELECT 1 FROM payment_events p ",
        "WHERE lower(p.from_address) = w.addr AND p.received_at > w.first_free)), ",
        "(SELECT count(*) FROM d)",
    ])
    q_gate = ("SELECT count(*) FILTER (WHERE via IS NOT NULL), count(*) FROM gate_decisions "
              "WHERE ts >= (now() AT TIME ZONE 'UTC')::date - 1 AND ts < (now() AT TIME ZONE 'UTC')::date")
    return q_day, q_ids, q_gate


def psql_rows(sql: str) -> list[list[str]]:
    out = subprocess.run(
        ["psql", "-h", "localhost", "-U", os.environ.get("DB_USER", "moltstack"),
         "-d", os.environ.get("DB_NAME", "moltstack"), "-X", "-q", "-t", "-A", "-F", "\t",
         "-v", "ON_ERROR_STOP=1", "-c", sql],
        check=True, capture_output=True, text=True).stdout
    return [line.split("\t") for line in out.splitlines() if line.strip()]


def line(free_day: int, wallets: int, paying: int, dids: int, discounted: int, priced: int) -> str:
    rate = f"{discounted}/{priced} = {100 * discounted / priced:.1f}%" if priced else f"{discounted}/0 = n/a"
    return (f"Free x402 calls (own systems excluded): {free_day} yesterday | "
            f"foreign wallets with a free call {WINDOW_DAYS}d: {wallets}, of which paid later: {paying} | "
            f"foreign DIDs with a free call {WINDOW_DAYS}d: {dids} | gate discount rate yesterday: {rate}")


def daily_line(run=psql_rows) -> str:
    q_day, q_ids, q_gate = queries()
    free_day = int(run(q_day)[0][0])
    wallets, paying, dids = (int(x) for x in run(q_ids)[0])
    discounted, priced = (int(x) for x in run(q_gate)[0])
    return line(free_day, wallets, paying, dids, discounted, priced)


def main() -> int:
    try:
        print(daily_line())
    except (subprocess.CalledProcessError, FileNotFoundError, IndexError, ValueError) as e:
        print(f"Free x402 calls: not available ({type(e).__name__})")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
