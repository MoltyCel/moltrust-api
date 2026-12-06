"""Returning keys: DIDs whose API key called on at least 7 of the last 30 days
(ops ADOPT-1-WATCH, criterion 6; adoption analysis 06.12.2026).

The figure the change subscriptions are meant to move: an agent that is told
about changes comes back on its own schedule instead of polling a public
lookup. One line for scripts/daily_stats.sh.

Definition
- A key call is a request_log row with agent_did set; the credit middleware
  sets it from the API key, so it counts keys by the DID they are bound to.
- Window: the 30 complete UTC days before today. A day counts once per DID.
- Own systems are left out, by agent and by network:
    agents  agent_type 'system', the platforms of the own_test bucket and the
            DIDs of own_agents, both read from app/sql/registry_export.sql so
            there is one list of what is ours (ops ADOPT-4);
    calls   the 'self' networks of app.usage.TRAFFIC_CLASS_SQL and the
            operator /24 of app.funnel.INTERNAL_IP_PREFIXES.
- Context on the same line: change subscriptions active now, webhook and
  poll, own agents left out the same way.

Read-only. A failed read prints "not available", never a zero.

    python3 scripts/returning_keys.py
"""
from __future__ import annotations

import os
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.funnel import INTERNAL_IP_PREFIXES  # noqa: E402

EXPORT_SQL = ROOT / "app" / "sql" / "registry_export.sql"
MIN_DAYS = 7
WINDOW_DAYS = 30

# The 'self' branch of app.usage.TRAFFIC_CLASS_SQL, as LIKE patterns; a test
# checks that every pattern there is here.
SELF_IP_LIKE = ("127.0.0.1", "46.225.175.%", "10.%", "192.168.%", "172.16.%")


def own_definitions(text: str | None = None) -> tuple[list[str], list[str]]:
    """(own_test platforms, own agent DIDs) from the registry export query."""
    text = text if text is not None else EXPORT_SQL.read_text()
    platforms = re.findall(r"\('([^']+)','own_test'\)", text)
    block = re.search(r"own_agents\(did, why\) AS \(VALUES(.*?)\n\),", text, re.S)
    dids = re.findall(r"\('(did:moltrust:[0-9a-f]{16})'", block.group(1)) if block else []
    if not platforms or not dids:
        raise ValueError("own definitions not found in registry_export.sql")
    return platforms, dids


def _quote(v: str) -> str:
    if "'" in v:
        raise ValueError(f"quote in a constant: {v!r}")
    return "'" + v + "'"


def queries() -> tuple[str, str]:
    platforms, dids = own_definitions()
    ips = list(SELF_IP_LIKE) + [p + "%" for p in INTERNAL_IP_PREFIXES]
    not_own_agent = (
        "a.agent_type IS DISTINCT FROM 'system' "
        f"AND coalesce(a.platform, '') NOT IN ({', '.join(map(_quote, platforms))}) "
        f"AND a.did NOT IN ({', '.join(map(_quote, dids))})")
    not_own_ip = " AND ".join(f"coalesce(r.ip, '') NOT LIKE {_quote(p)}" for p in ips)
    # Joined from module constants only (the export query's own lists, the
    # network prefixes, the two numbers above), each value quoted by _quote.
    keys = "".join([
        "WITH k AS (SELECT r.agent_did AS did, ",
        "count(DISTINCT (r.ts AT TIME ZONE 'UTC')::date) AS days ",
        "FROM request_log r JOIN agents a ON a.did = r.agent_did ",
        "WHERE r.ts >= (now() AT TIME ZONE 'UTC')::date - ", str(int(WINDOW_DAYS)), " ",
        "AND r.ts < (now() AT TIME ZONE 'UTC')::date ",
        "AND ", not_own_agent, " AND ", not_own_ip, " GROUP BY 1) ",
        "SELECT count(*) FILTER (WHERE days >= ", str(int(MIN_DAYS)), "), count(*) FROM k",
    ])
    subs = "".join([
        "SELECT count(*), count(*) FILTER (WHERE s.webhook_url IS NOT NULL) ",
        "FROM agent_watch_subscriptions s JOIN agents a ON a.did = s.did ",
        "WHERE s.active AND ", not_own_agent,
    ])
    return keys, subs


def psql_rows(sql: str) -> list[list[str]]:
    out = subprocess.run(
        ["psql", "-h", "localhost", "-U", os.environ.get("DB_USER", "moltstack"),
         "-d", os.environ.get("DB_NAME", "moltstack"), "-X", "-q", "-t", "-A", "-F", "\t",
         "-v", "ON_ERROR_STOP=1", "-c", sql],
        check=True, capture_output=True, text=True).stdout
    return [line.split("\t") for line in out.splitlines() if line.strip()]


def line(returning: int, keyed: int, subs: int, webhook: int) -> str:
    return (f"Returning keys {WINDOW_DAYS}d (calls on >= {MIN_DAYS} days, own systems excluded): "
            f"{returning} of {keyed} keyed DIDs | change subscriptions active: {subs} "
            f"({webhook} webhook, {subs - webhook} poll)")


def daily_line(run=psql_rows) -> str:
    q_keys, q_subs = queries()
    returning, keyed = (int(x) for x in run(q_keys)[0])
    subs, webhook = (int(x) for x in run(q_subs)[0])
    return line(returning, keyed, subs, webhook)


def main() -> int:
    try:
        print(daily_line())
    except (subprocess.CalledProcessError, FileNotFoundError, IndexError, ValueError) as e:
        print(f"Returning keys: not available ({type(e).__name__})")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
