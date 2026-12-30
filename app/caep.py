"""MolTrust CAEP Profile v1 — Continuous Access Evaluation events.

Proprietary event protocol, name-inspired by OpenID-CAEP. NOT a SET/RFC 8417
implementation.

Event types: see EVENT_TYPES. The table's CHECK constraint carries the same
list; ensure_event_types brings it up to date at every start of the API, and
tests/test_caep_emitters.py keeps the two equal.
Soft-ack model with 90d retention before hard-delete.

Every write goes through emit_caep_event (or emit_caep_event_logged). A direct
INSERT elsewhere skips expires_at, which is NOT NULL, and fails;
scripts/check_caep_single_writer.py refuses one.
"""
import json
import logging
from datetime import datetime, timezone, timedelta
from typing import Optional

import asyncpg
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response

from slowapi import Limiter

from app.registry_keys import get_public_jwk

logger = logging.getLogger("caep")

DEFAULT_TTL_HOURS = 24
SCORE_CHANGE_THRESHOLD = 10.0
PENDING_LIMIT_MAX = 200

EVENT_TYPES = (
    "trust_score_change",
    "flag_added",
    "flag_removed",
    "did_revoked",
    "agent_class_changed",
    "agent_revoked",
    "agent_unrevoked",
    "key_rotated",
    "spiffe_bound",
    "spiffe_unbound",
    "credential_revoked",
)

router = APIRouter(tags=["caep"])


_CHECK_NAME = "caep_events_event_type_check"


async def ensure_event_types(conn: asyncpg.Connection) -> None:
    """Let the CHECK of caep_events name every type in EVENT_TYPES.

    A type it does not name is refused by the database, and the event is lost
    (ops CAEP-EXPIRES). Changes nothing when the list is complete. The API's role
    owns the table.
    """
    async with conn.transaction():
        await conn.execute("SET LOCAL lock_timeout = '5s'")
        check = await conn.fetchval(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid = 'caep_events'::regclass AND conname = $1", _CHECK_NAME)
        if check is not None and all(f"'{t}'" in check for t in EVENT_TYPES):
            return
        types = ", ".join(f"'{t}'" for t in EVENT_TYPES)
        await conn.execute(f"ALTER TABLE caep_events DROP CONSTRAINT IF EXISTS {_CHECK_NAME}")
        await conn.execute(f"ALTER TABLE caep_events ADD CONSTRAINT {_CHECK_NAME} "
                           f"CHECK (event_type IN ({types}))")


# ── Service: emit / query / ack ─────────────────────────────────────────────

class RevocationEventRefused(Exception):
    """agent_revoked for a DID that is not revoked (or not in agents)."""


async def _revocation_event(conn: asyncpg.Connection, did: str) -> Optional[str]:
    """The rule for agent_revoked: one event per revocation, none without one.

    Raises RevocationEventRefused when the DID is not revoked. Returns the
    event_id already written for the current revocation, or None when there is
    none yet. A revocation is identified by agents.revoked_at, so a DID that is
    reinstated and revoked again gets a second event. The advisory lock holds
    until the caller's transaction ends and serialises two concurrent writers
    for the same DID (the route's cascade reaches an already revoked child,
    two revoke calls race past the 409 check).

    Herkunft: ops CAEP-REVOKE-EVENT, Console-Bericht ADOPT-Runde 10.12.2026.
    """
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext('caep:agent_revoked:' || $1))", did)
    revoked_at = await conn.fetchval("SELECT revoked_at FROM agents WHERE did = $1", did)
    if revoked_at is None:
        raise RevocationEventRefused(f"{did} is not revoked")
    return await conn.fetchval(
        "SELECT e.event_id FROM caep_events e JOIN agents a ON a.did = e.did "
        "WHERE e.did = $1 AND e.event_type = 'agent_revoked' AND e.created_at >= a.revoked_at "
        "ORDER BY e.created_at LIMIT 1", did)


async def emit_caep_event(
    conn: asyncpg.Connection,
    did: str,
    event_type: str,
    payload: dict,
    ttl_hours: int = DEFAULT_TTL_HOURS,
) -> str:
    """Emit a CAEP event. Returns the generated event_id.

    agent_revoked is written once per revocation: for a revocation that
    already has its event, that event_id comes back and nothing is written;
    for a DID that is not revoked, RevocationEventRefused is raised.
    """
    if event_type == "agent_revoked":
        existing = await _revocation_event(conn, did)
        if existing is not None:
            return existing
    expires_at = datetime.now(timezone.utc) + timedelta(hours=ttl_hours)
    row = await conn.fetchrow(
        """
        INSERT INTO caep_events (did, event_type, payload, expires_at)
        VALUES ($1, $2, $3::jsonb, $4)
        RETURNING event_id
        """,
        did, event_type, json.dumps(payload), expires_at,
    )
    return row["event_id"]


async def emit_caep_event_logged(
    conn: asyncpg.Connection,
    did: str,
    event_type: str,
    payload: dict,
    ttl_hours: int = DEFAULT_TTL_HOURS,
) -> Optional[str]:
    """Emit a CAEP event from a route whose own work must not fail with it.

    Runs in its own transaction, which is a savepoint when the caller is
    already in one, so a failed write neither aborts the caller's transaction
    nor leaves the connection in an aborted state. A failure is logged at
    ERROR with the DID, the event type and the database error, and the
    function returns None. It is not swallowed: the event is lost to the
    subscriber, and the log is the only place that says so.
    """
    try:
        async with conn.transaction():
            return await emit_caep_event(conn, did, event_type, payload, ttl_hours)
    except (asyncpg.PostgresError, RevocationEventRefused) as e:
        logger.error(
            "CAEP %s for %s not written: %s: %s",
            event_type, did, type(e).__name__, e,
        )
        return None


async def get_pending_events(
    conn: asyncpg.Connection,
    did: str,
    limit: int = 50,
    since_event_id: Optional[str] = None,
) -> tuple[list[dict], bool]:
    """Return (events, has_more) for pending events for a DID."""
    if limit > PENDING_LIMIT_MAX:
        limit = PENDING_LIMIT_MAX

    if since_event_id:
        cursor_row = await conn.fetchrow(
            "SELECT created_at FROM caep_events WHERE event_id = $1",
            since_event_id,
        )
        cursor_ts = cursor_row["created_at"] if cursor_row else datetime.min.replace(tzinfo=timezone.utc)
        rows = await conn.fetch(
            """
            SELECT event_id, event_type, payload, created_at, expires_at
            FROM caep_events
            WHERE did = $1
              AND acknowledged_at IS NULL
              AND expires_at > NOW()
              AND created_at > $2
            ORDER BY created_at ASC
            LIMIT $3
            """,
            did, cursor_ts, limit + 1,
        )
    else:
        rows = await conn.fetch(
            """
            SELECT event_id, event_type, payload, created_at, expires_at
            FROM caep_events
            WHERE did = $1
              AND acknowledged_at IS NULL
              AND expires_at > NOW()
            ORDER BY created_at ASC
            LIMIT $2
            """,
            did, limit + 1,
        )

    has_more = len(rows) > limit
    return [dict(r) for r in rows[:limit]], has_more


async def acknowledge_event(
    conn: asyncpg.Connection, event_id: str, owner_did: str
) -> dict:
    """Mark event as acknowledged.

    Scoped to owner_did: an event may only be acknowledged by the DID it was
    raised for. Acknowledging is destructive — the event stops being delivered
    by /caep/pending — so an unscoped call let anyone suppress anyone's
    security events by guessing or observing an event_id.

    Returns {status: ok|not_found|forbidden|already_ack}.
    """
    existing = await conn.fetchrow(
        "SELECT did, acknowledged_at FROM caep_events WHERE event_id = $1",
        event_id,
    )
    if existing is None:
        return {"status": "not_found"}
    if existing["did"] != owner_did:
        return {"status": "forbidden"}
    if existing["acknowledged_at"] is not None:
        return {
            "status": "already_ack",
            "acknowledged_at": existing["acknowledged_at"].isoformat(),
        }
    now = datetime.now(timezone.utc)
    await conn.execute(
        "UPDATE caep_events SET acknowledged_at = $1 WHERE event_id = $2 AND did = $3",
        now, event_id, owner_did,
    )
    return {"status": "ok", "acknowledged_at": now.isoformat()}


async def cleanup_acknowledged_events(
    conn: asyncpg.Connection,
    retention_days: int = 90,
) -> int:
    """Hard-delete events ack'd > retention_days ago. Returns deleted count."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    result = await conn.execute(
        "DELETE FROM caep_events WHERE acknowledged_at IS NOT NULL AND acknowledged_at < $1",
        cutoff,
    )
    if isinstance(result, str) and result.startswith("DELETE "):
        return int(result.split()[1])
    return 0


# ── Routes ──────────────────────────────────────────────────────────────────

def _did_keyfunc(request: Request) -> str:
    """Per-DID rate-limit key — pulls did from path params.

    Routes without a did path param (e.g. /caep/acknowledge/{event_id}) fall
    back to the caller address, so they get their own bucket instead of all
    sharing one "anonymous" one.
    """
    did = request.path_params.get("did")
    if did:
        return did
    client = getattr(request, "client", None)
    return getattr(client, "host", None) or "anonymous"


# Local slowapi limiter for per-DID enforcement on /caep/pending.
# Independent from app.main.limiter (which is IP-based, global).
_caep_limiter = Limiter(key_func=_did_keyfunc)


def _require_api_key(x_api_key: str = Header(alias="X-API-Key")) -> str:
    """app.main.verify_api_key, imported lazily.

    main.py imports this module, so a module-level import of the real
    dependency would be circular.
    """
    from app.main import verify_api_key
    return verify_api_key(x_api_key)


def pending_event(row, did: str) -> dict:
    """One row of caep_events as GET /caep/pending answers it.

    @moltrust/agent-firewall drops an event without subject_did or emitted_at
    and acts on a revocation only as did_revoked. The table keeps
    agent_revoked: the once-per-revocation rule above reads it.

    Herkunft: ops DEFEKT-FIREWALL-CAEP-1229, external report 29.12.2026.
    """
    event_type, payload = row["event_type"], row["payload"]
    if not isinstance(payload, dict):
        payload = json.loads(payload)
    created_at = row["created_at"].isoformat()
    if event_type == "agent_revoked":
        event_type = "did_revoked"
        payload = {"revoked_at": created_at, **payload}
    return {
        "event_id": row["event_id"],
        "event_type": event_type,
        "subject_did": did,
        "payload": payload,
        "emitted_at": created_at,
        "created_at": created_at,
        "expires_at": row["expires_at"].isoformat(),
    }


@router.get("/caep/pending/{did:path}")
@_caep_limiter.limit("120/hour")
async def caep_pending(
    request: Request,
    did: str,
    limit: int = Query(default=50, ge=1, le=PENDING_LIMIT_MAX),
    since: str | None = Query(default=None, description="event_id cursor for pagination"),
):
    """Pending CAEP events for a DID. Free during Early Access. 120/h per DID."""
    from app.main import db_pool
    if db_pool is None:
        raise HTTPException(status_code=503, detail="DB pool not ready")

    async with db_pool.acquire() as conn:
        events, has_more = await get_pending_events(conn, did, limit=limit, since_event_id=since)

    formatted = [pending_event(e, did) for e in events]
    return {
        "did": did,
        "events": formatted,
        "count": len(formatted),
        "has_more": has_more,
    }


@router.post("/caep/acknowledge/{event_id}")
@_caep_limiter.limit("120/hour")
async def caep_acknowledge(
    request: Request,
    event_id: str,
    api_key: str = Depends(_require_api_key),
):
    """Mark a CAEP event as acknowledged. Only the DID the event was raised for."""
    from app.main import db_pool, resolve_did_from_api_key
    if db_pool is None:
        raise HTTPException(status_code=503, detail="DB pool not ready")

    async with db_pool.acquire() as conn:
        caller_did = await resolve_did_from_api_key(conn, api_key)
        if caller_did is None:
            raise HTTPException(status_code=403, detail="API key is not bound to a DID")
        result = await acknowledge_event(conn, event_id, caller_did)

    if result["status"] == "not_found":
        raise HTTPException(status_code=404, detail="Event not found")
    if result["status"] == "forbidden":
        raise HTTPException(status_code=403, detail="Event belongs to a different DID")
    if result["status"] == "already_ack":
        raise HTTPException(
            status_code=409,
            detail={"detail": "Event already acknowledged", "acknowledged_at": result["acknowledged_at"]},
        )
    return {
        "event_id": event_id,
        "acknowledged": True,
        "acknowledged_at": result["acknowledged_at"],
    }


@router.get("/.well-known/registry-key.json")
async def well_known_registry_key(response: Response):
    """Public Ed25519 registry key in JWK format. 1h cache."""
    response.headers["Cache-Control"] = "public, max-age=3600"
    return get_public_jwk()
