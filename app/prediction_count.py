"""Which sports predictions count, in one place (ops PRED-DATE-1216).

A prediction counts toward the prediction bonus of the trust score and toward
the public signal track record and leaderboard only if

  1. the result oracle settled it (source "api-football", ops TRUST-RING-1207,
     kta1kri 07.12.2026), and
  2. it was committed before the kickoff of the game the oracle settled it
     against (ops PRED-DATE-1216, kta1kri 16.12.2026), and
  3. it is the first one the agent committed for that game (ops
     DEFEKT-API-0102, kta1kri 02.01.2027). One game has several event_ids:
     epl and premier-league name the same league, 20261224 and 2026-12-24 the
     same day. Whoever commits all three outcomes is always right once.

An owner cannot take a prediction out of this count either: PATCH
/sports/predictions/settle/{hash} refuses an event the oracle settles
(app/settlement.py oracle_event).

Before 16.12.2026 the commit route checked only that event_start lay in the
future. The oracle never reads event_start: it reads the date out of event_id,
asks API-Football for that day and settles against the game it finds there.
A commit with event_start a minute ahead and the date of a game already
played in event_id came back oracle-settled and correct.

Three guards, each on its own path:

  commit      event_id_date_error: a date in event_id must be a real date, not
              before today (UTC) and the day of event_start (UTC).
  settlement  kickoff_verdict: the kickoff of the settled game must lie after
              created_at; otherwise the row is closed with "invalid" in the
              outcome and no correct value.
  queries     COUNTED_SQL: oracle source, not invalid, a stored kickoff after
              created_at, and no earlier row of the agent for the same
              fixture_id. The bonus and every public signal query use it.

A row without a stored kickoff or fixture_id does not count. That covers the
rows the oracle settled before the kickoff was recorded; on 16.12.2026 there
were none in production (15 rows, 5 settled, all through the manual route).
"""
from __future__ import annotations

import datetime
import re

# The result oracle that run_settlement_cycle reads. PATCH
# /sports/predictions/settle/{hash} lets the owner settle an event the oracle
# does not settle, with a result from the request body (source "manual"); such a
# row stays in the owner's history and counts for nothing.
ORACLE_SETTLEMENT_SOURCES = ("api-football",)

_SOURCES_SQL = ", ".join("'" + s.replace("'", "''") + "'" for s in ORACLE_SETTLEMENT_SOURCES)


def counted_sql(alias: str = "") -> str:
    """SQL predicate: this sports_predictions row counts. ``alias`` is the table alias, if any.

    Every column is qualified: inside the subquery a bare name would mean the
    earlier row.
    """
    p = alias or "sports_predictions"
    return (
        f"({p}.settled_at IS NOT NULL"
        f" AND {p}.outcome->>'source' IN ({_SOURCES_SQL})"
        f" AND NOT ({p}.outcome ? 'invalid')"
        f" AND ({p}.outcome->>'kickoff')::timestamptz > {p}.created_at"
        f" AND {p}.outcome->>'fixture_id' IS NOT NULL"
        f" AND NOT EXISTS (SELECT 1 FROM sports_predictions earlier"
        f" WHERE earlier.agent_did = {p}.agent_did"
        f" AND earlier.outcome->>'source' IN ({_SOURCES_SQL})"
        f" AND earlier.outcome->>'fixture_id' = {p}.outcome->>'fixture_id'"
        # alias is a literal at every call site, the sources are a module constant
        f" AND (earlier.created_at, earlier.id) < ({p}.created_at, {p}.id)))"  # nosec B608
    )


COUNTED_SQL = counted_sql()

# The date segment the oracle reads (app/settlement.py _parse_event_id):
# {sport}:{competition}:{YYYYMMDD or YYYY-MM-DD}:{home}-{away}
_DATE_SEGMENT = re.compile(r"^(\d{8}|\d{4}-\d{2}-\d{2})$")


def event_id_date(event_id: str) -> datetime.date | None:
    """The date the oracle would read from event_id, or None if it reads none.

    Raises ValueError for a date segment that is no calendar date.
    """
    parts = event_id.split(":")
    if len(parts) < 4 or not _DATE_SEGMENT.match(parts[2]):
        return None
    s = parts[2].replace("-", "")
    return datetime.date(int(s[:4]), int(s[4:6]), int(s[6:8]))


def event_id_date_error(event_id: str, event_start: str,
                        now: datetime.datetime | None = None) -> str | None:
    """Why a commit must be refused for its event_id date, or None.

    event_id is the normalized id; event_start the ISO 8601 string of the request.
    """
    try:
        day = event_id_date(event_id)
    except ValueError:
        return "event_id carries a date that is not a calendar date"
    if day is None:
        return None  # no date segment: the oracle does not settle this event
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if day < now.astimezone(datetime.timezone.utc).date():
        return "the date in event_id lies in the past"
    start = datetime.datetime.fromisoformat(event_start.replace("Z", "+00:00"))
    if start.tzinfo is None:
        start = start.replace(tzinfo=datetime.timezone.utc)
    if day != start.astimezone(datetime.timezone.utc).date():
        return "the date in event_id is not the day of event_start (UTC)"
    return None


def parse_kickoff(value) -> datetime.datetime | None:
    """A kickoff as an aware datetime, from an ISO string, a UNIX timestamp or a datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime.datetime):
        dt = value
    elif isinstance(value, (int, float)):
        dt = datetime.datetime.fromtimestamp(value, datetime.timezone.utc)
    else:
        try:
            dt = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=datetime.timezone.utc)


def kickoff_verdict(kickoff, created_at: datetime.datetime) -> str | None:
    """None if a prediction committed at ``created_at`` may count for a game with ``kickoff``.

    Otherwise the reason it may not. A missing kickoff is a reason: the
    answer without the data is "does not count", never "counts".
    """
    ko = parse_kickoff(kickoff)
    if ko is None:
        return "kickoff_unknown"
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=datetime.timezone.utc)
    if ko <= created_at:
        return "committed_after_kickoff"
    return None
