"""Routes of the evidence quota (ops BELEG-ZAEHLUNG-1216). Logic: app/evidence_quota.py.

- GET  /evidence/usage        the caller's count for a month (customer)
- POST /evidence/charge       an x402 route draws one call from a plan key's quota
- GET  /admin/evidence/meter  every account's count for a month (Stripe meter hand-off)
"""
from __future__ import annotations

import os
import re
import secrets
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import Field

from app import evidence_quota as eq
from app.finite_model import FiniteModel as BaseModel  # finite numbers only (ops K4)

router = APIRouter(tags=["Evidence quota"])
admin_router = APIRouter(prefix="/admin/evidence", tags=["billing-admin"],
                         include_in_schema=False)

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_OP_RE = re.compile(r"^[0-9a-f]{64}$")


def _pool():
    from app.main import db_pool
    if not db_pool:
        raise HTTPException(503, "Database unavailable")
    return db_pool


async def _auth(request: Request,
                x_api_key: Optional[str] = Header(None, alias="X-API-Key"),
                x_moltrust_did: Optional[str] = Header(None, alias="X-MolTrust-DID")) -> dict:
    """A key or a request signed by the DID (RFC 9421). The usage report is account
    data; X-MolTrust-DID alone names a DID and proves nothing, so it gets 401 with
    the way to sign (ops EVIDENCE-DID-QUOTA-1217)."""
    from app.main import _DID_HEADER_NOT_AUTH, verify_api_key_or_did
    auth = await verify_api_key_or_did(request, x_api_key=x_api_key,
                                       x_moltrust_did=x_moltrust_did)
    if auth.get("auth_method") not in ("api_key", "signature"):
        raise HTTPException(401, _DID_HEADER_NOT_AUTH)
    return auth


def _month(month: Optional[str]) -> Optional[str]:
    if month is not None and not _MONTH_RE.match(month):
        raise HTTPException(422, "month must be YYYY-MM")
    return month


class EvidenceCount(BaseModel):
    used: int = Field(description="Receipts about agents that are not the caller's own, this month")
    limit: int = Field(description="Receipts the plan includes per calendar month (UTC)")
    remaining: int
    percent: float
    overage: int = Field(description="Receipts past the limit (card on file or Pro only)")
    overage_events_unreported: int = Field(description="Overage events not yet handed to Stripe")
    warned_80: bool = Field(description="The 80 % mail for this month has gone out")


class AgentPlanCount(BaseModel):
    operations: int = Field(description="Operations of the caller's own agents, this month")


class EvidenceUsageResponse(BaseModel):
    account: Optional[str] = Field(description="payer_ref of the account; null for a key or "
                                               "DID without an account")
    month: str = Field(description="Calendar month, UTC, YYYY-MM")
    plan: str = Field(description="verifier_free (no card, 402 at the limit), verifier_usage "
                                  "(card on file, overage by use) or verifier_pro")
    evidence: EvidenceCount
    agent_plan: AgentPlanCount
    upgrade: str = Field(description="Link to the next plan")
    rules: str


@router.get("/evidence/usage", response_model=EvidenceUsageResponse)
async def evidence_usage(
    request: Request,
    month: Optional[str] = Query(None, description="YYYY-MM, default the current UTC month"),
    auth: dict = Depends(_auth),
):
    """Receipt count of the calling account: evidence quota (receipts about other
    agents), agent plan (operations of own agents), plan, limit and link to the next
    plan. One operation (mandate + transaction) counts once per month, whatever the
    verdict; ratifying or recomputing a receipt never counts. Auth: X-API-Key, or a
    request signed with the key of the DID (RFC 9421, X-MolTrust-DID plus
    Signature-Input, Signature and Content-Digest over the empty body).
    X-MolTrust-DID alone is 401."""
    mk = _month(month)
    async with _pool().acquire() as conn:
        account = await eq.account_for(conn, auth)
        return await eq.usage_report(conn, account, mk)


class ChargeRequest(BaseModel):
    route: str = Field(description="Price key of the x402 route, e.g. 'POST /guard/api/molcheck/check'")
    op: str = Field(description="SHA-256 hex of the call (the route hashes its request); "
                                "the same op counts once per month")


@router.post("/evidence/charge")
async def evidence_charge(body: ChargeRequest,
                          x_api_key: Optional[str] = Header(None, alias="X-API-Key")):
    """For x402 routes in moltguard: a call that carries a plan key is paid from the
    account's receipt quota instead of per call in USDC. 200 covered, 402 quota used
    up (free plan), 403 the key has no account (the route falls back to x402)."""
    from app.main import verify_api_key
    key = verify_api_key(x_api_key)
    if body.route not in eq.X402_COVERED_ROUTES:
        raise HTTPException(422, f"route not covered by the quota: {sorted(eq.X402_COVERED_ROUTES)}")
    if not _OP_RE.match(body.op):
        raise HTTPException(422, "op must be 64 lowercase hex characters")
    async with _pool().acquire() as conn:
        account = await eq.account_for(conn, {"auth_method": "api_key", "key_id": key})
        if not account["payer_ref"]:
            return JSONResponse(status_code=403, content={
                "error": "not_a_plan_key",
                "message": "This key has no account, so it carries no quota. Pay per call "
                           "via x402, or get a key with an account: POST /auth/signup."})
        op_id = eq.operation_id({"x402_route": body.route}, {"op": body.op})
        decision = await eq.charge(conn, account, eq.KIND_EVIDENCE, op_id)
        if decision.get("warn"):
            await eq.notify_threshold(conn, account, decision)
    headers = eq.response_headers(decision)
    if not decision["allowed"]:
        return JSONResponse(status_code=402, content=decision["body"], headers=headers)
    return JSONResponse(content={"covered": True, "counted": decision["counted"],
                                 "plan": decision["plan"], "month": decision["month"],
                                 "used": decision["used"], "limit": decision["limit"],
                                 "overage": decision["overage"]},
                        headers=headers)


@admin_router.get("/meter")
async def evidence_meter(request: Request,
                         month: Optional[str] = Query(None, description="YYYY-MM")):
    """Every account's evidence count for a month, with the Stripe customer and the
    number of overage events not yet reported. Requires x-admin-key."""
    admin_key = request.headers.get("x-admin-key", "")
    expected = os.environ.get("ADMIN_KEY", "")
    if not expected or not admin_key or not secrets.compare_digest(admin_key, expected):
        raise HTTPException(401, "Admin key required")
    mk = _month(month) or eq.month_key()
    async with _pool().acquire() as conn:
        return {"month": mk, "accounts": await eq.meter_export(conn, mk)}
