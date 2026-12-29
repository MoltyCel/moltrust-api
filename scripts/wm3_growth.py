"""Growth lines for the digests (ops WM-3): origin groups, forecast, bounty.

Read-only. Every figure comes from one psql call per query against the live
database; nothing is written, nothing is sent. Two modes:

    python3 scripts/wm3_growth.py            four lines for daily_stats.sh
    python3 scripts/wm3_growth.py --weekly   the Monday block for weekly_traffic.sh

The lines:

1. New registrations in the last 7 days per origin group. The groups are the
   buckets of app/sql/registry_export.sql (bounty, partner, organic, usage,
   own_test), read from that file so the digest and the registry export cannot
   name a platform differently. A platform the export does not list is shown
   as `other` rather than dropped; one that starts with `usage-` is `usage`,
   so a new client value is counted before the export learns it. System agents
   and the DIDs of the own-agent list (`own_agents` in the same file, read
   through app.funnel.own_agent_dids) are own_test whatever their platform.
2. A forecast date for registered = 1,000: linear on the trailing 14-day
   registration rate, without platform test and system agents. `registered`
   is the definition of app/sql/agent_counts.sql (not revoked). Rate 0 prints
   n/a; a target already reached prints "reached".
3. The WM-3 bounty: cost per valid agent and error rate.

   Cost: pool_spend rows with purpose prefix `wm3-bounty`, state spent. Every
   payout of the round books under that prefix.
   Cohort: registrations whose agent_source.source starts with `wm3-bounty`
   (the task text tells the agent to pass source=wm3-bounty-<round>).
   Valid: counts as registered (not revoked), platform not test, not a system
   agent, not partner_test by the agent_counts.sql name heuristic, and at least
   one API-key call (usage_daily_keys) within 7 days of registration.
   Error rate: of the cohort registrations whose 7-day window has closed, the
   share that did not become valid. A registration attempt that failed before
   it wrote a row leaves nothing in the database to count; those show up only
   as fewer cohort rows, so the rate is a floor for "never became valid", not a
   measure of request errors. Registrations still inside their window are shown
   as pending and are in neither numerator nor denominator.
   Until a round runs: cost 0, valid 0, cost per valid n/a, error rate n/a.
4. The AGENTS-1000 round (ops AGENTS-1000-1221): the same figures under the
   prefix `agents1000`, with a stricter rule and the failed registrations
   counted by reason.

   Cost: pool_spend rows with purpose prefix `agents1000`, state spent.
   Cohort: registrations whose agent_source.source starts with `agents1000`.
   Valid: everything the WM-3 rule asks, and in addition at least one
   credential issued to the DID (credentials.subject_did). The task text sends
   agents through /identity/register-pop, which issues one; the one-call
   /identity/register-usage does not, so a DID from there never qualifies.
   Failed: a cohort registration whose 7-day window has closed and that is not
   valid. Each one is counted once, under the first reason it meets in this
   order: revoked, test (platform test, system agent or the agent_counts.sql
   name heuristic), no_credential, no_call. A revoked DID is counted as revoked
   whatever else is missing, so the reasons add up to the failed count.
5. The weekly rounds (ops AGENTS-LAUFEND-1229): one line per round that stands
   in pool_spend, from scripts/agents_woche.py, which defines the figures.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import math
import os
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.funnel import is_own_agent, own_agent_dids  # noqa: E402
from scripts import agents_woche  # noqa: E402

EXPORT_SQL = ROOT / "app" / "sql" / "registry_export.sql"

TARGET = 1000
RATE_DAYS = 14
BOUNTY_PREFIX = "wm3-bounty"
GROUP_ORDER = ("usage", "organic", "bounty", "partner", "own_test", "other")

def _own_did_sql() -> str:
    """The own-agent DIDs as a SQL list. Each DID matched did:moltrust:<16 hex>
    when it was parsed, so the literal holds no quote."""
    return ", ".join(f"'{d}'" for d in sorted(own_agent_dids()))


# The third column is the DID for an agent on the own-agent list and '' for
# every other row, so the grouping stays one row per class.
_OWN_COL = f"CASE WHEN did IN ({_own_did_sql()}) THEN did ELSE '' END"

_GROUPS_SELECT = f"\nSELECT COALESCE(platform, ''), COALESCE(agent_type, ''), {_OWN_COL}, COUNT(*)\n  FROM agents"  # nosec B608 - own DIDs are regex-checked constants

Q_GROUPS_7D = _GROUPS_SELECT + """
 WHERE revoked_at IS NULL AND created_at > now() - interval '7 days'
 GROUP BY 1, 2, 3"""

# The previous ISO week, Monday 00:00 to Monday 00:00 UTC.
Q_GROUPS_LAST_WEEK = _GROUPS_SELECT + """
 WHERE revoked_at IS NULL
   AND created_at >= date_trunc('week', now() AT TIME ZONE 'UTC') - interval '7 days'
   AND created_at <  date_trunc('week', now() AT TIME ZONE 'UTC')
 GROUP BY 1, 2, 3"""

Q_REGISTERED = "SELECT COUNT(*) FROM agents WHERE revoked_at IS NULL"

# Literal SQL throughout: the 14 below is RATE_DAYS, the prefix BOUNTY_PREFIX;
# tests/test_wm3_growth.py checks the two agree.
Q_RATE = """
SELECT COUNT(*) FROM agents
 WHERE revoked_at IS NULL
   AND created_at > now() - interval '14 days'
   AND platform IS DISTINCT FROM 'test'
   AND agent_type IS DISTINCT FROM 'system'"""

Q_BOUNTY_COST = """
SELECT COALESCE(SUM(usdc), 0) FROM pool_spend
 WHERE purpose LIKE 'wm3-bounty%' AND state = 'spent'"""

Q_BOUNTY_COHORT = """
WITH cohort AS (
  SELECT a.did, a.created_at,
         (a.revoked_at IS NULL
          AND a.platform IS DISTINCT FROM 'test'
          AND a.agent_type IS DISTINCT FROM 'system'
          AND NOT (lower(a.display_name) LIKE '%test%'
                OR lower(a.display_name) LIKE '%probe%'
                OR lower(a.display_name) LIKE '%ambassador%')
          AND EXISTS (SELECT 1 FROM usage_daily_keys k
                       WHERE k.did = a.did
                         AND k.day >= a.created_at::date
                         AND k.day <= (a.created_at + interval '7 days')::date)) AS valid,
         a.created_at <= now() - interval '7 days' AS matured
    FROM agents a JOIN agent_source s ON s.did = a.did
   WHERE s.source LIKE 'wm3-bounty%'
)
SELECT COUNT(*) FILTER (WHERE valid),
       COUNT(*) FILTER (WHERE matured),
       COUNT(*) FILTER (WHERE matured AND NOT valid),
       COUNT(*) FILTER (WHERE NOT matured AND NOT valid)
  FROM cohort"""

# The AGENTS-1000 round. Literal SQL as above; the prefix is ROUND_PREFIX and a
# test checks the two agree. `reason` is NULL for a valid registration and
# otherwise the first failed condition, in the order of the docstring.
ROUND_PREFIX = "agents1000"
ROUND_REASONS = ("revoked", "test", "no_credential", "no_call")

Q_ROUND_COST = """
SELECT COALESCE(SUM(usdc), 0) FROM pool_spend
 WHERE purpose LIKE 'agents1000%' AND state = 'spent'"""

Q_ROUND_COHORT = """
WITH cohort AS (
  SELECT a.created_at <= now() - interval '7 days' AS matured,
         CASE
           WHEN a.revoked_at IS NOT NULL THEN 'revoked'
           WHEN a.platform IS NOT DISTINCT FROM 'test'
             OR a.agent_type IS NOT DISTINCT FROM 'system'
             OR lower(a.display_name) LIKE '%test%'
             OR lower(a.display_name) LIKE '%probe%'
             OR lower(a.display_name) LIKE '%ambassador%' THEN 'test'
           WHEN NOT EXISTS (SELECT 1 FROM credentials c
                             WHERE c.subject_did = a.did) THEN 'no_credential'
           WHEN NOT EXISTS (SELECT 1 FROM usage_daily_keys k
                             WHERE k.did = a.did
                               AND k.day >= a.created_at::date
                               AND k.day <= (a.created_at + interval '7 days')::date) THEN 'no_call'
         END AS reason
    FROM agents a JOIN agent_source s ON s.did = a.did
   WHERE s.source LIKE 'agents1000%'
)
SELECT COUNT(*) FILTER (WHERE reason IS NULL),
       COUNT(*) FILTER (WHERE matured),
       COUNT(*) FILTER (WHERE NOT matured AND reason IS NOT NULL),
       COUNT(*) FILTER (WHERE matured AND reason = 'revoked'),
       COUNT(*) FILTER (WHERE matured AND reason = 'test'),
       COUNT(*) FILTER (WHERE matured AND reason = 'no_credential'),
       COUNT(*) FILTER (WHERE matured AND reason = 'no_call')
  FROM cohort"""


# --- pure helpers ------------------------------------------------------------

def bucket_map(sql_text: str) -> dict[str, str]:
    """platform -> bucket, from the bucket_map VALUES of registry_export.sql."""
    body = sql_text.split("bucket_map(platform, bucket) AS (VALUES", 1)[1].split("\n),", 1)[0]
    return dict(re.findall(r"\('([^']*)','([^']*)'\)", body))


def origin_group(platform: str, agent_type: str, bmap: dict[str, str], did: str = "") -> str:
    if agent_type == "system" or is_own_agent(did):
        return "own_test"
    p = (platform or "").strip().lower()
    if p in bmap:
        return bmap[p]
    if p.startswith("usage-"):
        return "usage"
    return "other"


def group_counts(rows, bmap) -> dict[str, int]:
    out: dict[str, int] = {}
    for platform, agent_type, did, n in rows:
        g = origin_group(platform, agent_type, bmap, did)
        out[g] = out.get(g, 0) + int(n)
    return out


def format_groups(counts: dict[str, int]) -> str:
    total = sum(counts.values())
    order = [g for g in GROUP_ORDER if g in counts] + sorted(set(counts) - set(GROUP_ORDER))
    parts = ", ".join(f"{g} {counts[g]}" for g in order)
    return f"+{total}" + (f" ({parts})" if parts else "")


def forecast(registered: int, new_in_window: int, today: _dt.date,
             target: int = TARGET, days: int = RATE_DAYS) -> str:
    if registered >= target:
        return "reached"
    if new_in_window <= 0:
        return "n/a"
    rate = new_in_window / days
    return (today + _dt.timedelta(days=math.ceil((target - registered) / rate))).isoformat()


def bounty_line(cost: float, valid: int, matured: int, failed: int, pending: int) -> str:
    per_valid = f"{cost / valid:.4f} USDC" if valid else "n/a"
    rate = f"{100 * failed / matured:.0f}% ({failed}/{matured})" if matured else "n/a"
    return (f"WM-3 bounty: cost {cost:.2f} USDC, valid {valid}, cost/valid {per_valid}, "
            f"error rate {rate}, pending {pending}")


def round_line(cost: float, valid: int, matured: int, pending: int,
               failed_by_reason: dict[str, int]) -> str:
    """The AGENTS-1000 line. `matured` counts valid and failed registrations
    whose window has closed; the error rate is failed over matured, as above."""
    failed = sum(failed_by_reason.get(r, 0) for r in ROUND_REASONS)
    per_valid = f"{cost / valid:.4f} USDC" if valid else "n/a"
    rate = f"{100 * failed / matured:.0f}% ({failed}/{matured})" if matured else "n/a"
    reasons = ", ".join(f"{r} {failed_by_reason.get(r, 0)}" for r in ROUND_REASONS)
    return (f"AGENTS-1000 round: cost {cost:.2f} USDC, valid {valid}, cost/valid {per_valid}, "
            f"error rate {rate}, failed by reason: {reasons}, pending {pending}")


# --- database ----------------------------------------------------------------

def psql_rows(sql: str) -> list[list[str]]:
    """One query through psql, rows split on '|'. Raises on a failed call."""
    out = subprocess.run(
        ["psql", "-U", os.environ.get("DB_USER", "moltstack"),
         "-d", os.environ.get("DB_NAME", "moltstack"), "-X", "-q", "-t", "-A",
         "-v", "ON_ERROR_STOP=1", "-c", sql],
        check=True, capture_output=True, text=True).stdout
    return [line.split("|") for line in out.splitlines() if line.strip()]


def _scalar(run, sql):
    rows = run(sql)
    return rows[0][0] if rows else "0"


def daily_lines(run=psql_rows, today: _dt.date | None = None) -> list[str]:
    today = today or _dt.datetime.now(_dt.timezone.utc).date()
    bmap = bucket_map(EXPORT_SQL.read_text())
    groups = group_counts(run(Q_GROUPS_7D), bmap)
    registered = int(_scalar(run, Q_REGISTERED))
    rate_n = int(_scalar(run, Q_RATE))
    cost = float(_scalar(run, Q_BOUNTY_COST))
    valid, matured, failed, pending = (int(x) for x in run(Q_BOUNTY_COHORT)[0])
    return [
        f"New registrations 7d by origin: {format_groups(groups)}",
        f"Forecast registered {TARGET}: {forecast(registered, rate_n, today)} "
        f"(registered {registered}, {rate_n} in {RATE_DAYS}d without test/system)",
        bounty_line(cost, valid, matured, failed, pending),
        _round_line_or_na(run),
        *agents_woche.digest_lines(run),
    ]


def _round_line_or_na(run) -> str:
    """The AGENTS-1000 line. It reads one table the other lines do not
    (credentials); a failed read costs this line only, never the three above."""
    try:
        r_cost = float(_scalar(run, Q_ROUND_COST))
        r_valid, r_matured, r_pending, *r_failed = (int(x) for x in run(Q_ROUND_COHORT)[0])
    except (subprocess.CalledProcessError, IndexError, ValueError) as e:
        return f"AGENTS-1000 round: not available ({type(e).__name__})"
    return round_line(r_cost, r_valid, r_matured, r_pending, dict(zip(ROUND_REASONS, r_failed)))


def weekly_lines(run=psql_rows, today: _dt.date | None = None) -> list[str]:
    today = today or _dt.datetime.now(_dt.timezone.utc).date()
    bmap = bucket_map(EXPORT_SQL.read_text())
    groups = group_counts(run(Q_GROUPS_LAST_WEEK), bmap)
    registered = int(_scalar(run, Q_REGISTERED))
    rate_n = int(_scalar(run, Q_RATE))
    monday = today - _dt.timedelta(days=today.weekday())
    week = (monday - _dt.timedelta(days=7)).isocalendar()
    return [
        f"New registrations week {week[0]}-W{week[1]:02d} by origin: {format_groups(groups)}",
        f"Forecast registered {TARGET}: {forecast(registered, rate_n, today)} "
        f"(registered {registered}, {rate_n} in {RATE_DAYS}d without test/system)",
    ]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--weekly", action="store_true")
    args = ap.parse_args(argv)
    try:
        lines = weekly_lines() if args.weekly else daily_lines()
    except (subprocess.CalledProcessError, FileNotFoundError, IndexError, ValueError) as e:
        print(f"WM-3 growth: not available ({type(e).__name__})")
        return 1
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
