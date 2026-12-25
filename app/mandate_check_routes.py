"""Mandate check routes (ops MANDAT-CHECK-1209).

    POST /mandate-check          company identifier + AAE envelope -> differences
    GET  /mandate-check/counts   calls and outcomes per register source

POST needs an API key; the logic is in app/mandate_check.py, fetching in
app/mandate_check_sources.py. Every POST is counted in mandate_check_counts
(migrations/2026-12-10_mandate_check_counts.sql) by day, source and outcome,
whatever the outcome, so demand per source is measurable, including demand for
a source this endpoint does not read yet.

Outcomes: deviations | no_deviations | not_found | source_unavailable | bad_request.
A register that cannot be read is 503 with its reason, never an empty result.
"""
from __future__ import annotations

import collections
import logging
import time
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import mandate_check as mc
from app import mandate_check_sources as src

log = logging.getLogger(__name__)
router = APIRouter(tags=["mandate-check"])

OUTCOMES = ("deviations", "no_deviations", "not_found", "source_unavailable", "bad_request")
SOURCES = ("zefix", "handelsregister", "unknown")
RATE_PER_HOUR = 30
_calls: dict[str, collections.deque] = collections.defaultdict(collections.deque)


class MandateCheckRequest(BaseModel):
    company_id: str = Field(..., max_length=120,
                            description="Register identifier: CHE-xxx.xxx.xxx (Zefix) or "
                                        "'HRB 12345, Amtsgericht <court>' (Handelsregister).",
                            examples=["CHE-115.481.407"])
    envelope: Any = Field(..., description="The AAE (draft-kroehl-agentic-trust-aae-03): JWS compact "
                                           "string, JWS JSON serialisation, or the bare VC object.")
    signatory: str | None = Field(default=None, max_length=200,
                                     description="Optional. The person who issued the envelope for the "
                                                 "company, as named in the register. Enables the "
                                                 "per-person comparisons.")


def _key(x_api_key: str | None = Header(None, alias="X-API-Key")) -> str:
    from app.main import verify_api_key
    return verify_api_key(x_api_key)


def _pool():
    from app.main import db_pool
    return db_pool


def _rate_ok(key: str) -> bool:
    now, q = time.monotonic(), _calls[key]
    while q and now - q[0] > 3600:
        q.popleft()
    if len(q) >= RATE_PER_HOUR:
        return False
    q.append(now)
    return True


async def count(source: str, outcome: str) -> None:
    """One row per day, source and outcome. A failed write is logged and does not
    change the answer the caller gets; the answer does not depend on the counter."""
    pool = _pool()
    if pool is None:
        log.warning("mandate_check count not written: no database (source=%s outcome=%s)", source, outcome)
        return
    try:
        async with pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO mandate_check_counts (day, source, outcome, n) "
                "VALUES (current_date, $1, $2, 1) "
                "ON CONFLICT (day, source, outcome) DO UPDATE SET n = mandate_check_counts.n + 1",
                source, outcome)
    except Exception as e:  # noqa: BLE001 - counting must not turn a result into an error
        log.warning("mandate_check count not written: %s", e.__class__.__name__)


def _err(status: int, source: str, error: str, reason: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": error, "source": source, "reason": reason})


@router.post("/mandate-check", summary="Compare commercial register data with an AAE envelope")
async def mandate_check(body: MandateCheckRequest, api_key: str = Depends(_key)):
    """Lists where the register (Zefix; Handelsregister is counted, not read) differs
    from the envelope. Each difference names the register publication and the
    envelope path. No conclusion is drawn; see the `notice` field."""
    if not _rate_ok(api_key):
        raise HTTPException(429, f"at most {RATE_PER_HOUR} checks per hour per key")
    try:
        source, company_id = mc.parse_company_id(body.company_id)
    except ValueError as e:
        await count("unknown", "bad_request")
        return _err(400, "unknown", "bad_company_id", str(e))
    try:
        env = mc.parse_envelope(body.envelope)
    except mc.EnvelopeError as e:
        await count(source, "bad_request")
        return _err(400, source, "bad_envelope", str(e))
    try:
        rec = await src.fetch(source, company_id)
    except src.NotFound:
        await count(source, "not_found")
        return _err(404, source, "not_in_register", f"{company_id} not found in {source}")
    except src.SourceUnavailable as e:
        await count(source, "source_unavailable")
        return _err(503, source, "source_unavailable", e.reason)
    result = mc.compare(rec, env, body.signatory)
    await count(source, "deviations" if result["deviations"] else "no_deviations")
    return mc.build_response(company_id, rec, env, result)


@router.get("/mandate-check/counts", summary="Mandate check calls and outcomes per register source")
async def mandate_check_counts(days: int = Query(30, ge=1, le=366)):
    pool = _pool()
    if pool is None:
        raise HTTPException(503, "Database unavailable")
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT source, outcome, sum(n)::bigint AS n FROM mandate_check_counts "
            "WHERE day > current_date - $1::int GROUP BY source, outcome", days)
    out: dict[str, dict] = {}
    for r in rows:
        s = out.setdefault(r["source"], {"calls": 0, **{o: 0 for o in OUTCOMES}})
        s[r["outcome"]] = int(r["n"])
        s["calls"] += int(r["n"])
    return {"days": days, "sources": out}
