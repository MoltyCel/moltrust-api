"""Effect of the adoption hints: one line for scripts/daily_stats.sh
(ops ADOPT-6-NUDGE, criterion 5).

Three hints went live together on DEPLOY_DAY. This line compares the 14 days
before with the days after (up to 14), each figure as "before -> after":

- watch hints: (UTC day, source, DID) groups with at least three keyless 200
  lookups on /identity/verify/{did} or /skill/trust-score/{did}, read from
  request_log. That is the rule app/nudge.py applies, on the same anonymised
  source, so "before" is the number of hints that would have gone out.
- subscriptions from a hint: change subscriptions (agent_watch_subscriptions)
  created in the window on a DID that had a hint group in the 14 days up to
  the creation day.
- free calls from a hint: identities whose first free x402 call
  (x402_free_calls, written by moltguard) fell in the window. Every 402 on a
  priced read route carries the free-tier hint, so a first free call is a
  caller that acted on it; the hint text itself changed on DEPLOY_DAY.
- attestation after a denial: caller networks turned away with
  attestation_missing in the window that came back within 14 days with an
  attestation (any other gate reason), and how many of those passed ("ok").
  Read from gate_sources, which moltguard writes from DEPLOY_DAY on; before
  that no network was recorded, so "before" reads n/a, not 0.

Own systems are left out: the networks of free_tier_report (server /24,
operator /24, loopback, private ranges) for every source.

Read-only. A failed read prints "not available", never a zero.

    python3 scripts/nudge_report.py
"""
from __future__ import annotations

import datetime
import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.funnel import INTERNAL_IP_PREFIXES  # noqa: E402
from scripts.free_tier_report import OWN_NET_LIKE, _quote  # noqa: E402

DEPLOY_DAY = datetime.date(2026, 12, 13)
WINDOW_DAYS = 14
THRESHOLD = 3  # app/nudge.py THRESHOLD; tests/test_nudge_report.py pins both

LOOKUP_RE = r"^/(identity/verify|skill/trust-score)/(did:[^/]+)/?$"


def windows(today: datetime.date) -> tuple[tuple[str, str], tuple[str, str], int]:
    """(before, after, days_after) as half-open ISO date ranges."""
    before = (DEPLOY_DAY - datetime.timedelta(days=WINDOW_DAYS), DEPLOY_DAY)
    end = min(DEPLOY_DAY + datetime.timedelta(days=WINDOW_DAYS), today)
    end = max(end, DEPLOY_DAY)
    after = (DEPLOY_DAY, end)
    return ((before[0].isoformat(), before[1].isoformat()),
            (after[0].isoformat(), after[1].isoformat()),
            (end - DEPLOY_DAY).days)


def _not_own(col: str) -> str:
    nets = list(OWN_NET_LIKE) + list(INTERNAL_IP_PREFIXES)
    return " AND ".join(f"{col} NOT LIKE {_quote(p + '%')}" for p in nets)


def hint_groups_sql() -> str:
    # Module constants only, each quoted by _quote.
    return "".join([  # nosec B608
        "SELECT (r.ts AT TIME ZONE 'UTC')::date AS day, r.ip AS src, ",
        "substring(r.endpoint from ", _quote(LOOKUP_RE.replace("(identity", "(?:identity")), ") AS did, ",
        "count(*) AS n FROM request_log r ",
        "WHERE r.method = 'GET' AND r.status_code = 200 AND r.agent_did IS NULL ",
        "AND r.endpoint ~ ", _quote(LOOKUP_RE), " AND ", _not_own("r.ip"), " ",
        "AND r.ts >= ", _quote((DEPLOY_DAY - datetime.timedelta(days=2 * WINDOW_DAYS)).isoformat()), " ",
        "GROUP BY 1, 2, 3 HAVING count(*) >= ", str(int(THRESHOLD)),
    ])


def queries(before: tuple[str, str], after: tuple[str, str]) -> dict[str, str]:
    g = hint_groups_sql()
    q = {}
    for name, (lo, hi) in (("before", before), ("after", after)):
        lo_q, hi_q = _quote(lo), _quote(hi)
        q[f"hints_{name}"] = "".join([  # nosec B608
            "WITH g AS (", g, ") SELECT count(*), coalesce(sum(n - ", str(int(THRESHOLD - 1)), "), 0) ",
            "FROM g WHERE day >= ", lo_q, " AND day < ", hi_q])
        q[f"subs_{name}"] = "".join([  # nosec B608
            "WITH g AS (", g, ") SELECT count(*) FROM agent_watch_subscriptions s ",
            "WHERE s.created_at >= ", lo_q, " AND s.created_at < ", hi_q, " ",
            "AND EXISTS (SELECT 1 FROM g WHERE g.did = s.did ",
            "AND g.day <= (s.created_at AT TIME ZONE 'UTC')::date ",
            "AND g.day > (s.created_at AT TIME ZONE 'UTC')::date - ", str(int(WINDOW_DAYS)), ")"])
        q[f"free_{name}"] = "".join([  # nosec B608
            "SELECT count(*) FROM (SELECT f.identity, min(f.ts) AS first_ts FROM x402_free_calls f ",
            "WHERE ", _not_own("f.net"), " GROUP BY 1) x ",
            "WHERE x.first_ts >= ", lo_q, " AND x.first_ts < ", hi_q])
    lo_q, hi_q = _quote(after[0]), _quote(after[1])
    q["att_after"] = "".join([  # nosec B608
        "WITH d AS (SELECT net, min(ts) AS denied FROM gate_sources ",
        "WHERE reason = 'attestation_missing' AND ts >= ", lo_q, " AND ts < ", hi_q, " ",
        "AND ", _not_own("net"), " GROUP BY 1) ",
        "SELECT count(*), ",
        "count(*) FILTER (WHERE EXISTS (SELECT 1 FROM gate_sources s WHERE s.net = d.net ",
        "AND s.ts > d.denied AND s.ts < d.denied + interval '", str(int(WINDOW_DAYS)), " days' ",
        "AND s.reason <> 'attestation_missing')), ",
        "count(*) FILTER (WHERE EXISTS (SELECT 1 FROM gate_sources s WHERE s.net = d.net ",
        "AND s.ts > d.denied AND s.ts < d.denied + interval '", str(int(WINDOW_DAYS)), " days' ",
        "AND s.reason = 'ok')) FROM d"])
    return q


def psql_rows(sql: str) -> list[list[str]]:
    out = subprocess.run(
        ["psql", "-h", "localhost", "-U", os.environ.get("DB_USER", "moltstack"),
         "-d", os.environ.get("DB_NAME", "moltstack"), "-X", "-q", "-t", "-A", "-F", "\t",
         "-v", "ON_ERROR_STOP=1", "-c", sql],
        check=True, capture_output=True, text=True).stdout
    return [line.split("\t") for line in out.splitlines() if line.strip()]


def line(days_after: int, hints: tuple, subs: tuple, free: tuple, att: tuple | None) -> str:
    (hg_b, ha_b), (hg_a, ha_a) = hints
    att_s = (f"n/a -> {att[0]} denied nets, {att[1]} came back with an attestation, {att[2]} passed"
             if att is not None else "n/a -> not available")
    return (f"Adoption hints (deploy {DEPLOY_DAY.isoformat()}, 14d before -> {days_after}d after, "
            f"own systems excluded): watch hint groups {hg_b} -> {hg_a} (answers {ha_b} -> {ha_a}) | "
            f"subscriptions from a hint {subs[0]} -> {subs[1]} | "
            f"first free x402 calls {free[0]} -> {free[1]} | attestation after a denial: {att_s}")


def daily_line(run=psql_rows, today: datetime.date | None = None) -> str:
    today = today or datetime.datetime.now(datetime.timezone.utc).date()
    before, after, days_after = windows(today)
    q = queries(before, after)
    hints = tuple(tuple(int(x) for x in run(q[f"hints_{w}"])[0]) for w in ("before", "after"))
    subs = tuple(int(run(q[f"subs_{w}"])[0][0]) for w in ("before", "after"))
    free = tuple(int(run(q[f"free_{w}"])[0][0]) for w in ("before", "after"))
    try:
        att = tuple(int(x) for x in run(q["att_after"])[0])
    except subprocess.CalledProcessError:
        # gate_sources does not exist until moltguard has written its first row.
        att = None
    return line(days_after, hints, subs, free, att)


def main() -> int:
    try:
        print(daily_line())
    except (subprocess.CalledProcessError, FileNotFoundError, IndexError, ValueError) as e:
        print(f"Adoption hints: not available ({type(e).__name__})")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
