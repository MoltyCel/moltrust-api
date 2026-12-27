"""Routes for change subscriptions on the key's own DID (ops ADOPT-1-WATCH).

    POST   /caep/subscriptions             create (webhook or poll)
    GET    /caep/subscriptions             list the key's own
    DELETE /caep/subscriptions/{id}        delete one of the key's own
    POST   /caep/subscriptions/{id}/test   send one signed test event now
    GET    /caep/changes?since=<ISO 8601>  poll: changes since a point in time

Free, API key required, own DID only. The logic is in app/agent_watch.py.
"""
from __future__ import annotations

import datetime as dt
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import Field

from app import agent_watch as aw
from app.finite_model import FiniteModel as BaseModel  # finite numbers only (ops K4)
from app import egress

router = APIRouter(tags=["caep"])

Kind = Literal["trust_score", "credential", "revocation"]


class SubscriptionCreate(BaseModel):
    webhook_url: Optional[str] = Field(
        default=None, max_length=2048,
        description="HTTPS URL that receives a signed POST per change. Omit for a poll-only "
                    "subscription read with GET /caep/changes.",
        examples=["https://agent.example.com/hooks/moltrust"])
    kinds: list[Kind] = Field(
        default_factory=lambda: list(aw.KINDS), min_length=1,
        description="What to watch. Default: all three.")
    did: Optional[str] = Field(
        default=None, max_length=128,
        description="Optional. If given it must be the DID the API key is bound to; "
                    "subscriptions on other DIDs are not offered.")


def _key(x_api_key: str | None = Header(None, alias="X-API-Key")) -> str:
    from app.main import verify_api_key
    return verify_api_key(x_api_key)


async def _own_did(request: Request, conn, api_key: str) -> str:
    from app.main import resolve_did_from_api_key
    did = request.scope.get("moltrust_agent_did") or await resolve_did_from_api_key(conn, api_key)
    if not did:
        raise HTTPException(401, {
            "error": "No agent is linked to this API key.",
            "if_you_have_a_did": "Bind a key to it: POST /auth/signup-did.",
            "if_you_have_no_did_yet": "Register one in one call: POST /identity/register-usage.",
        })
    return did


def _pool():
    from app.main import db_pool
    if db_pool is None:
        raise HTTPException(503, "Database unavailable")
    return db_pool


def _limiter():
    from app.caep import _caep_limiter
    return _caep_limiter


async def _rebaseline(conn, did: str) -> bool:
    """Take a fresh baseline for `did` unless another active subscription keeps
    the stored one current. False when the source could not be read; the
    stored value is then removed, so the watcher's next run takes the baseline
    instead of comparing against something old."""
    others = await conn.fetchval(
        "SELECT count(*) FROM agent_watch_subscriptions WHERE did = $1 AND active", did)
    if others > 1:
        return True
    now = dt.datetime.now(dt.timezone.utc)
    try:
        values = await aw.observe(conn, did, now)
    except aw.SourceUnavailable:
        await conn.execute("DELETE FROM agent_watch_state WHERE did = $1", did)
        return False
    await aw.Store(conn).replace_state(did, values, now)
    return True


@router.post("/caep/subscriptions", status_code=201)
@_limiter().limit("20/hour")
async def create_subscription(request: Request, body: SubscriptionCreate,
                              api_key: str = Depends(_key)):
    """Subscribe to changes of your own DID: trust score, credentials, revocation.

    With `webhook_url`, each change is POSTed there, signed: header
    `X-MolTrust-Signature: t=<unix>,v1=<hex HMAC-SHA256 of "<t>." + raw body>`
    with the `secret` returned once by this call. Body: `type`, `subscription_id`,
    `change_id`, `did`, `kind`, `subject` (credential id), `old`, `new`,
    `observed_at`. A 2xx answer counts as delivered; anything else is retried
    at most 3 times, one attempt per watcher run (every 10 minutes). After 3
    changes in a row that could not be delivered the subscription is disabled,
    not deleted. Without `webhook_url`, read changes with GET /caep/changes.

    The webhook URL must be https and resolve only to public addresses.
    Free. At most 5 subscriptions per DID.
    """
    kinds = sorted(set(body.kinds))
    if body.webhook_url is not None:
        try:
            egress.check_url(body.webhook_url)
        except egress.EgressRefused as exc:
            raise HTTPException(422, {"error": "webhook_url refused", "reason": str(exc),
                                      "rule": "https only; every resolved address must be public "
                                              "(no private, loopback or link-local)"})
        except egress.EgressFailed as exc:
            raise HTTPException(422, {"error": "webhook_url not reachable", "reason": str(exc)})
    async with _pool().acquire() as conn:
        did = await _own_did(request, conn, api_key)
        if body.did is not None and body.did != did:
            raise HTTPException(403, {"error": "Subscriptions are only offered for the DID "
                                               "your API key is bound to.", "your_did": did})
        if await aw.count_for_did(conn, did) >= aw.MAX_SUBSCRIPTIONS_PER_DID:
            raise HTTPException(409, {"error": f"At most {aw.MAX_SUBSCRIPTIONS_PER_DID} "
                                               "subscriptions per DID. Delete one first."})
        row, secret = await aw.create(conn, did, body.webhook_url, kinds)
        baseline = await _rebaseline(conn, did)
    out = aw.public_view(row)
    out["baseline_taken"] = baseline
    if secret:
        out["secret"] = secret
        out["secret_note"] = ("Shown once. Verify each delivery: HMAC-SHA256 over "
                              "\"<t>.\" + raw body, compare with v1 in X-MolTrust-Signature, "
                              "reject if t is more than 300 s off.")
    out["poll"] = "https://api.moltrust.ch/caep/changes?since=<ISO 8601>"
    return out


@router.get("/caep/subscriptions")
@_limiter().limit("120/hour")
async def list_subscriptions(request: Request, api_key: str = Depends(_key)):
    """Your own subscriptions. The secret is never shown again."""
    async with _pool().acquire() as conn:
        did = await _own_did(request, conn, api_key)
        subs = await aw.list_for_did(conn, did)
    return {"did": did, "subscriptions": subs, "count": len(subs)}


@router.delete("/caep/subscriptions/{subscription_id}")
@_limiter().limit("60/hour")
async def delete_subscription(request: Request, subscription_id: str,
                              api_key: str = Depends(_key)):
    """Delete one of your own subscriptions."""
    async with _pool().acquire() as conn:
        did = await _own_did(request, conn, api_key)
        if not await aw.delete_own(conn, did, subscription_id[:64]):
            raise HTTPException(404, "No subscription with this id for your DID")
    return {"id": subscription_id, "deleted": True}


@router.post("/caep/subscriptions/{subscription_id}/test")
@_limiter().limit("10/hour")
async def test_subscription(request: Request, subscription_id: str,
                            api_key: str = Depends(_key)):
    """Send one signed test event to your webhook now, so you can check your
    receiver and its signature check. Type `moltrust.did.change.test`, the same
    shape as a real change. The result does not count toward disabling."""
    now = dt.datetime.now(dt.timezone.utc)
    async with _pool().acquire() as conn:
        did = await _own_did(request, conn, api_key)
        sub = await aw.get_own(conn, did, subscription_id[:64])
    if sub is None:
        raise HTTPException(404, "No subscription with this id for your DID")
    if not sub["webhook_url"]:
        raise HTTPException(409, "Poll-only subscription: there is no webhook to test")
    change = {"id": 0, "did": did, "kind": "trust_score", "subject": "",
              "old_value": {"score": None, "grade": "N/A", "withheld": True},
              "new_value": {"score": None, "grade": "N/A", "withheld": True},
              "observed_at": now}
    result = await aw.attempt(sub, aw.payload(change, sub["id"], aw.TEST_EVENT_TYPE), now)
    return {"id": sub["id"], "delivered": result.ok, "status": result.status}


@router.get("/caep/changes")
@_limiter().limit("120/hour")
async def poll_changes(request: Request,
                       since: dt.datetime = Query(..., description="ISO 8601; changes observed after it",
                                                  examples=["2026-12-06T00:00:00Z"]),
                       limit: int = Query(default=100, ge=1, le=aw.POLL_LIMIT_MAX),
                       api_key: str = Depends(_key)):
    """Changes of your own DID observed after `since`, oldest first, each with
    old value, new value and time. Needs at least one active subscription
    (poll-only is enough); `watching` and `last_observed_at` say whether an
    empty list means "nothing changed" or "not watched"."""
    if since.tzinfo is None:
        since = since.replace(tzinfo=dt.timezone.utc)
    async with _pool().acquire() as conn:
        did = await _own_did(request, conn, api_key)
        active = await conn.fetchval(
            "SELECT count(*) FROM agent_watch_subscriptions WHERE did = $1 AND active", did)
        rows, more = await aw.changes_since(conn, did, since, limit)
        last = await aw.last_observed(conn, did)
    changes = [{k: v for k, v in aw.payload(r, None).items()
                if k not in ("type", "subscription_id")} for r in rows]
    out = {"did": did, "since": since.isoformat(), "changes": changes, "count": len(changes),
           "has_more": more, "watching": active > 0,
           "last_observed_at": last.isoformat() if last else None}
    if not active:
        out["note"] = ("No active subscription for this DID, so nothing is being watched. "
                       "Create one with POST /caep/subscriptions (no webhook_url = poll only).")
    return JSONResponse(out)
