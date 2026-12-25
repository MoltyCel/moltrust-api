"""`seven_days_ago`: the public figures as they stood one week earlier
(ops STATS-DELTA-1222).

Four public endpoints carry the block, each for its own figures:

    GET /stats            agents_registered, agents_test, agents_partner_test,
                          agents_active, credentials
    GET /stats/usage      requests_30d, requests_total
    GET /x402/stats       total_verify_calls   (without ?did=)
    GET /vc/ipr/stats     anchored

The form is the same everywhere::

    "seven_days_ago": {
      "as_of": "2026-12-15T00:30:00Z",   # when the values were true, or null
      "basis": "stored",                 # "stored", "rebuilt" or null
      "agents_registered": 905,          # same name as the current figure
      "credentials": null                # not known, which is not zero
    }

Every field of the block is always present. A figure without history is null,
never 0: a reader that computes a change must be able to tell "nothing there
last week" from "nobody wrote it down".

The values come from the row of the day `today - 7` (UTC) in
`discovery_snapshots`, key `public_figures`. scripts/discovery_snapshot.py
writes one row a day at 00:30 UTC; app/stats_snapshot.py says what goes in and
how days from before the first stored one are rebuilt. No other day stands in
for a missing one.
"""
from __future__ import annotations

import json
import logging
from typing import Literal, Optional

import asyncpg
from pydantic import BaseModel, Field

log = logging.getLogger("moltrust.stats_history")

DAYS = 7
PAYLOAD_KEY = "public_figures"

STATS_FIELDS = ("agents_registered", "agents_test", "agents_partner_test",
                "agents_active", "credentials")
USAGE_FIELDS = ("requests_30d", "requests_total")
X402_FIELDS = ("total_verify_calls",)
IPR_FIELDS = ("anchored",)
ALL_FIELDS = STATS_FIELDS + USAGE_FIELDS + X402_FIELDS + IPR_FIELDS

READ_SQL = """
SELECT payload -> 'public_figures' AS figures
FROM discovery_snapshots
WHERE snapshot_at = (now() AT TIME ZONE 'utc')::date - $1::int
"""


def empty(fields) -> dict:
    """The block when nothing is known about last week."""
    return {"as_of": None, "basis": None, **{name: None for name in fields}}


def block(record, fields) -> dict:
    """The block for `fields` out of one stored `public_figures` object."""
    if isinstance(record, str):
        record = json.loads(record)
    if not isinstance(record, dict):
        return empty(fields)
    figures = record.get("figures") or {}
    out = {"as_of": record.get("as_of"), "basis": record.get("basis")}
    for name in fields:
        value = figures.get(name)
        out[name] = value if type(value) is int else None
    return out


async def seven_days_ago(conn, fields) -> dict:
    """Read last week's block. An unreadable history is an unknown one: the
    current figures are still right and are still served."""
    try:
        record = await conn.fetchval(READ_SQL, DAYS)
    except asyncpg.PostgresError as exc:
        log.warning("stats history unreadable: %s", type(exc).__name__)
        return empty(fields)
    return block(record, fields)


# ---- OpenAPI contract -----------------------------------------------------

class SevenDaysAgo(BaseModel):
    as_of: Optional[str] = Field(
        description="When these values were current (UTC). null: no values for that day.",
        examples=["2026-12-15T00:30:00Z"])
    basis: Optional[Literal["stored", "rebuilt"]] = Field(
        description="stored: written down on that day. rebuilt: computed later from dated rows.",
        examples=["stored"])


def _week(description: str):
    return Field(description=f"{description} seven days ago. null: not known (never 0 for unknown).")


class StatsSevenDaysAgo(SevenDaysAgo):
    agents_registered: Optional[int] = _week("agents_registered")
    agents_test: Optional[int] = _week("agents_test")
    agents_partner_test: Optional[int] = _week("agents_partner_test")
    agents_active: Optional[int] = _week("agents_active")
    credentials: Optional[int] = _week("credentials")


class UsageSevenDaysAgo(SevenDaysAgo):
    requests_30d: Optional[int] = _week("requests_30d")
    requests_total: Optional[int] = _week("requests_total")


class X402SevenDaysAgo(SevenDaysAgo):
    total_verify_calls: Optional[int] = _week("total_verify_calls")


class IprSevenDaysAgo(SevenDaysAgo):
    anchored: Optional[int] = _week("anchored")


# The three models below describe answers that app/main.py builds as plain
# dicts. They are passed as `responses=`, which documents without filtering.

class PublicStats(BaseModel):
    agents: int = Field(description="Same as agents_external, kept for older readers.")
    agents_total: int = Field(description="Every row in the registry, revoked ones included.")
    agents_external: int = Field(description="Rows with agent_type external.")
    ratings: int
    credentials: int = Field(description="Credentials issued.")
    agents_registered: int = Field(description="Registered DIDs that are not revoked.")
    agents_active: int = Field(
        description="DIDs with at least one API-key call in the last agents_active_window_days.")
    agents_active_window_days: int
    agents_test: int = Field(description="Our own test and system agents, part of agents_registered.")
    agents_partner_test: int = Field(
        description="Partner agents whose name says test, part of agents_registered.")
    agents_usage: int = Field(description="Agents registered on first use by a client package.")
    seven_days_ago: StatsSevenDaysAgo


class X402TopQueried(BaseModel):
    did: str
    total_calls: int
    unique_callers: int = Field(
        description="Distinct callers. New calls are counted by network (IPv4 /24, IPv6 /64).")
    last_call: Optional[str]


class X402Stats(BaseModel):
    """The answer without `did`. With `did` the answer is `{did, stats}` for that
    one DID and carries no seven_days_ago."""
    total_verify_calls: int = Field(description="Calls to /x402/verify since start.")
    unique_dids_queried: int
    top_queried: list[X402TopQueried]
    seven_days_ago: X402SevenDaysAgo


class IprStats(BaseModel):
    total_iprs: int
    anchored: int = Field(description="Interaction proof records anchored on Base.")
    pending: int
    failed: int
    unique_agents: int
    avg_confidence: float
    seven_days_ago: IprSevenDaysAgo
