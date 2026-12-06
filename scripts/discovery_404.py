"""Discovery 404s from agent clients, per day (ops ADOPT-3-PATHS, adoption analysis 06.12.2026).

Two figures for the daily stats, one for the invariant
docs/invariants/c-discovery-404-agent-clients.yaml:

- discovery 404 yesterday: request_log, source fastapi, status 404, traffic class
  from app.usage.TRAFFIC_CLASS_SQL without self, scanner, bulk and monitor (the
  rule of the ADOPT-DATA README), on a discovery path. A discovery path is
  /.well-known/*, one of DISCOVERY_PATHS (the definition of the analysis), or a
  path app/path_hints.py redirects. Source fastapi only: MoltGuard logs its own
  paths without the /guard prefix, so its "/mcp" is /guard/mcp, not ours.
- 404 share in the first hour after a registration: calls carrying the DID of an
  agent registered in the last 30 days (agent_type system and platform test left
  out), made within one hour of its registration. Only keyed calls carry a DID,
  so this is the share an agent sees once it holds its key.

Read-only. A failed read prints "not available", never a zero.

    python3 scripts/discovery_404.py              # daily stats line
    python3 scripts/discovery_404.py --invariant  # invariant value
"""
from __future__ import annotations

import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.path_hints import REDIRECTS  # noqa: E402
from app.usage import BULK_REQUESTS_PER_DAY, TRAFFIC_CLASS_SQL  # noqa: E402

DISCOVERY_PATHS = ("/llms.txt", "/llms-full.txt", "/openapi.json", "/robots.txt", "/sitemap.xml",
                   "/agent.json", "/mcp", "/a2a", "/docs")

# Measured 06.12.2026 over request_log 06.11.-05.12. with this definition: the days
# left after the redirects of app/path_hints.py ranged from 28 to 66, one day 109
# (25.11.). The days 30.11.-05.12., driven by paths now redirected, stood at 157
# to 297. The limit lies above the highest residual day and below the lowest of
# those: a normal day stays silent, a day where the redirects stop working reports.
# tests/test_adopt3_paths.py carries both series.
LIMIT_PER_DAY = 120

NOT_AGENT = ("self", "scanner", "bulk", "monitor")


def _paths() -> list[str]:
    return sorted(set(DISCOVERY_PATHS) | set(REDIRECTS))


def _quote(p: str) -> str:
    if "'" in p:
        raise ValueError(f"quote in a path constant: {p!r}")
    return "'" + p + "'"


def _traffic_class() -> str:
    return TRAFFIC_CLASS_SQL.strip().replace("__BULK_THRESHOLD__", str(int(BULK_REQUESTS_PER_DAY)))


# Built from module constants only (DISCOVERY_PATHS, REDIRECTS, TRAFFIC_CLASS_SQL).
_NOT_AGENT_SQL = ", ".join(_quote(t) for t in NOT_AGENT)
_PATHS_SQL = ", ".join(_quote(p) for p in _paths())
Q_YESTERDAY = "".join([
    "WITH ipday AS (SELECT ip AS bulk_ip, count(*) AS requests_that_day FROM request_log ",
    "WHERE ts >= current_date - 1 AND ts < current_date GROUP BY 1), ",
    "c AS (SELECT r.endpoint, ", _traffic_class(), " AS tc FROM request_log r ",
    "JOIN ipday ON ipday.bulk_ip IS NOT DISTINCT FROM r.ip ",
    "WHERE r.ts >= current_date - 1 AND r.ts < current_date AND r.status_code = 404 ",
    "AND r.source = 'fastapi') ",
    "SELECT (current_date - 1)::text, count(*) FROM c WHERE tc NOT IN (", _NOT_AGENT_SQL,
    ") AND (endpoint LIKE '/.well-known/%' OR endpoint IN (", _PATHS_SQL, "))",
])

Q_FIRST_HOUR = (
    "SELECT count(DISTINCT a.did), count(r.id), count(r.id) FILTER (WHERE r.status_code = 404) "
    "FROM agents a LEFT JOIN request_log r ON r.agent_did = a.did "
    "AND r.ts >= a.created_at AT TIME ZONE 'UTC' "
    "AND r.ts < (a.created_at AT TIME ZONE 'UTC') + interval '1 hour' "
    "WHERE a.created_at >= (now() AT TIME ZONE 'UTC') - interval '30 days' "
    "AND a.agent_type <> 'system' AND a.platform <> 'test'")


def psql_rows(sql: str) -> list[list[str]]:
    out = subprocess.run(
        ["psql", "-h", "localhost", "-U", os.environ.get("DB_USER", "moltstack"),
         "-d", os.environ.get("DB_NAME", "moltstack"), "-X", "-q", "-t", "-A", "-F", "\t",
         "-v", "ON_ERROR_STOP=1", "-c", sql],
        check=True, capture_output=True, text=True).stdout
    return [line.split("\t") for line in out.splitlines() if line.strip()]


def breach(count: int) -> bool:
    return count > LIMIT_PER_DAY


def invariant_lines(day: str, count: int) -> list[str]:
    lines = [f"discovery404={count} limit={LIMIT_PER_DAY} day={day}"]
    if not breach(count):
        lines.append("DISCOVERY 404 OK")
    return lines


def first_hour_text(regs: int, calls: int, n404: int) -> str:
    share = f"{100 * n404 / calls:.0f}%" if calls else "n/a"
    return (f"404 share in the first hour after registration, 30d: {n404} of {calls} keyed calls"
            f" = {share} ({regs} registrations)")


def daily_line(run=psql_rows) -> str:
    day, count = run(Q_YESTERDAY)[0]
    regs, calls, n404 = (int(x) for x in run(Q_FIRST_HOUR)[0])
    flag = " ABOVE LIMIT" if breach(int(count)) else ""
    return (f"Discovery 404 from agent clients {day}: {count} (limit {LIMIT_PER_DAY}){flag} | "
            + first_hour_text(regs, calls, n404))


def main(argv: list[str]) -> int:
    try:
        if "--invariant" in argv:
            day, count = psql_rows(Q_YESTERDAY)[0]
            print("\n".join(invariant_lines(day, int(count))))
        else:
            print(daily_line())
    except (subprocess.CalledProcessError, FileNotFoundError, IndexError, ValueError) as e:
        if "--invariant" in argv:
            print(f"UNREADABLE: {type(e).__name__}")
            return 0
        print(f"Discovery 404: not available ({type(e).__name__})")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
