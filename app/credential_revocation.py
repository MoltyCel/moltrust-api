"""Revoke one credential, and what MoltGuard needs from the status lists.

Until 2026-12-25 a single credential could only be revoked with SQL by hand:
no reason was kept and nobody was told (ops CREDENTIAL-WIDERRUF-1223). And a
credential MoltGuard signs named no status list, so a verifier that does not ask
us could not see any revocation of it (ops STATUSLISTE-MG-1223).

POST /credentials/revoke, with the admin key. The credential is named by one of

  credential_id  credentials.id
  proof_value    credentials.proof_value, the signature as issued
  status_id      the `id` of an entry in its `credentialStatus`. The only name a
                 credential of MoltGuard has here: MoltGuard signs it with a key
                 of its own and most kinds are stored nowhere.

In one transaction: a row in credential_revocations with reason and time,
credentials.revoked where the credential is stored here, the cached score of the
subject dropped, and the event credential_revoked (app/caep.py) for the subject.
The revocation stands if the event fails; the hourly check names the missing one.

There is no way back. The standard calls the purpose `revocation` "not
reversible", so no route takes one back, and the list (app/status_list.py) keeps
the bit while the row in credential_revocations exists, whatever
credentials.revoked says. A revocation that may end is that of the DID.

Two routes for MoltGuard on this host, /internal/credential-status: reserve a
position before signing, and ask which credentials are revoked. MoltGuard's
database role reaches neither table. They answer the loopback interface only.

Invariant: docs/invariants/c-status-list-matches-register.yaml.
"""
from __future__ import annotations

import datetime
import ipaddress
import json
import logging
import os
import re
import secrets
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app import status_list
from app.caep import emit_caep_event_logged
from app.revocation_guard import LOOKUP_ERRORS

logger = logging.getLogger("moltrust.credential_revocation")

EVENT_TYPE = "credential_revoked"
#: `service` of an entry reserved by MoltGuard.
MOLTGUARD = "moltguard"

_STATUS_ID = re.compile(
    re.escape(status_list.BASE_URL) + r"/(?:" + "|".join(status_list.PURPOSES)
    + r")/([1-9][0-9]{0,8})#(0|[1-9][0-9]{0,8})")

# nginx sets these on everything it forwards. A service on this host that calls
# port 8000 directly sends none.
_PROXY_HEADERS = ("x-real-ip", "x-forwarded-for", "forwarded")


async def ensure_tables(conn) -> None:
    """After status_list.ensure_table, whose table this extends."""
    await conn.execute(
        """ALTER TABLE credential_status_entries
               ADD COLUMN IF NOT EXISTS service         TEXT NOT NULL DEFAULT 'moltrust-api',
               ADD COLUMN IF NOT EXISTS credential_type TEXT,
               ADD COLUMN IF NOT EXISTS reference       TEXT""")
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_credential_status_entries_reference "
        "ON credential_status_entries (reference) WHERE reference IS NOT NULL")
    await conn.execute(
        """CREATE TABLE IF NOT EXISTS credential_revocations (
               id              BIGSERIAL   PRIMARY KEY,
               credential_id   INTEGER     UNIQUE,
               list_no         INTEGER,
               idx             INTEGER,
               subject_did     TEXT        NOT NULL,
               credential_type TEXT,
               reason          TEXT        NOT NULL,
               revoked_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
               UNIQUE (list_no, idx),
               CHECK ((list_no IS NULL) = (idx IS NULL)),
               CHECK (credential_id IS NOT NULL OR list_no IS NOT NULL))""")
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_credential_revocations_subject "
        "ON credential_revocations (subject_did)")


# ── the revocation ──────────────────────────────────────────────────────────

class NotFound(Exception):
    """No credential under this name."""


class AlreadyRevoked(Exception):
    def __init__(self, at: datetime.datetime, reason: str):
        super().__init__("already revoked")
        self.at, self.reason = at, reason


def position_in(status_id: str) -> Optional[tuple[int, int]]:
    """(list_no, idx) of an entry's `id` in our lists, else None."""
    match = _STATUS_ID.fullmatch(status_id)
    if not match or int(match[2]) >= status_list.LIST_BITS:
        return None
    return int(match[1]), int(match[2])


def status_id_of(position: tuple[int, int]) -> str:
    return status_list.entries(*position)[0]["id"]


def _position_of(raw: Any) -> Optional[tuple[int, int]]:
    if raw is None:
        return None
    credential = json.loads(raw) if isinstance(raw, str) else raw
    return status_list.position_of(credential, status_list.REVOCATION)


async def _find(conn, credential_id: Optional[int], proof_value: Optional[str],
                status_id: Optional[str]) -> dict:
    """The credential named: id in `credentials` or None, position or None, subject, type."""
    if status_id is not None:
        position = position_in(status_id)
        entry = position and await conn.fetchrow(
            "SELECT subject_did, service, credential_type FROM credential_status_entries "
            "WHERE list_no = $1 AND idx = $2", *position)
        if not entry:
            raise NotFound("no credential has this status_id")
        found = {"id": None, "position": position, "subject": entry["subject_did"],
                 "type": entry["credential_type"]}
        if entry["service"] != MOLTGUARD:
            for row in await conn.fetch(
                    "SELECT id, credential_type, raw_vc FROM credentials "
                    "WHERE subject_did = $1 AND raw_vc IS NOT NULL", entry["subject_did"]):
                if _position_of(row["raw_vc"]) == position:
                    found.update(id=row["id"], type=row["credential_type"])
                    break
        return found
    if credential_id is not None:
        row = await conn.fetchrow(
            "SELECT id, subject_did, credential_type, raw_vc FROM credentials WHERE id = $1", credential_id)
    else:
        row = await conn.fetchrow(
            "SELECT id, subject_did, credential_type, raw_vc FROM credentials WHERE proof_value = $1 "
            "ORDER BY id LIMIT 1", proof_value)
    if row is None:
        raise NotFound("no credential under this name")
    return {"id": row["id"], "position": _position_of(row["raw_vc"]),
            "subject": row["subject_did"], "type": row["credential_type"]}


async def revoke(conn, reason: str, *, credential_id: Optional[int] = None,
                 proof_value: Optional[str] = None, status_id: Optional[str] = None) -> dict:
    """Revoke one credential for good. Raises NotFound or AlreadyRevoked."""
    async with conn.transaction():
        # Two calls for one credential, under two names, one after the other.
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('credential_revocations'))")
        found = await _find(conn, credential_id, proof_value, status_id)
        list_no, idx = found["position"] or (None, None)
        earlier = await conn.fetchrow(
            "SELECT revoked_at, reason FROM credential_revocations "
            "WHERE credential_id = $1 OR (list_no = $2 AND idx = $3)", found["id"], list_no, idx)
        if earlier:
            raise AlreadyRevoked(earlier["revoked_at"], earlier["reason"])
        revoked_at = await conn.fetchval(
            "INSERT INTO credential_revocations (credential_id, list_no, idx, subject_did, "
            "credential_type, reason) VALUES ($1, $2, $3, $4, $5, $6) RETURNING revoked_at",
            found["id"], list_no, idx, found["subject"], found["type"], reason)
        if found["id"] is not None:
            # One revoked by hand before keeps its time.
            await conn.execute(
                "UPDATE credentials SET revoked = TRUE, revoked_at = coalesce(revoked_at, now()) "
                "WHERE id = $1", found["id"])
        await conn.execute("DELETE FROM trust_score_cache WHERE did = $1", found["subject"])
        named = {
            "credential_id": found["id"],
            "status_id": status_id_of(found["position"]) if found["position"] else None,
            "credential_type": found["type"],
            "reason": reason,
        }
        event_id = await emit_caep_event_logged(conn, found["subject"], EVENT_TYPE, {
            "type": EVENT_TYPE, "did": found["subject"], **named, "timestamp": _iso(revoked_at)})
    logger.info("CREDENTIAL REVOKED id=%s status=%s", found["id"], named["status_id"])
    return {"revoked": True, "subject_did": found["subject"], **named,
            "revoked_at": _iso(revoked_at), "event_id": event_id}


def _iso(at: datetime.datetime) -> str:
    return at.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


async def revoked_at_of(conn, credential: dict) -> Optional[str]:
    """When the credential at this position was revoked, for one that is not in
    `credentials`. Read the position only from a credential whose signature holds."""
    position = status_list.position_of(credential, status_list.REVOCATION)
    if position is None:
        return None
    at = await conn.fetchval(
        "SELECT revoked_at FROM credential_revocations WHERE list_no = $1 AND idx = $2", *position)
    return _iso(at) if at else None


# ── POST /credentials/revoke ────────────────────────────────────────────────

router = APIRouter(include_in_schema=False)


def require_admin_key(request: Request) -> None:
    """A dependency, so a stranger reads 403 whatever the body looks like."""
    given, expected = request.headers.get("x-admin-key", ""), os.environ.get("ADMIN_KEY", "")
    if not expected or not given or not secrets.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(403, "Admin key required to revoke a credential")


class RevokeCredentialRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    credential_id: Optional[int] = Field(None, ge=1, le=2**31 - 1)
    proof_value: Optional[str] = Field(None, min_length=1, max_length=256)
    status_id: Optional[str] = Field(None, min_length=1, max_length=256)
    reason: str = Field(max_length=500, description="Kept, and sent to the subject in the event")

    @field_validator("reason")
    @classmethod
    def _reason(cls, v: str) -> str:
        v = v.strip()
        if len(v) < 3 or not v.isprintable():
            raise ValueError("reason must be one line of at least 3 characters")
        return v

    @model_validator(mode="after")
    def _one_name(self):
        if sum(x is not None for x in (self.credential_id, self.proof_value, self.status_id)) != 1:
            raise ValueError("name the credential by one of credential_id, proof_value, status_id")
        return self


def _pool():
    # app.main imports this module.
    from app.main import db_pool
    if db_pool is None:
        raise HTTPException(503, "Database unavailable")
    return db_pool


@router.post("/credentials/revoke", dependencies=[Depends(require_admin_key)])
async def revoke_credential(body: RevokeCredentialRequest):
    """Revoke one credential for good. Admin only."""
    pool = _pool()
    try:
        async with pool.acquire() as conn:
            return await revoke(conn, body.reason, credential_id=body.credential_id,
                                proof_value=body.proof_value, status_id=body.status_id)
    except NotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except AlreadyRevoked as exc:
        raise HTTPException(409, {"code": "already_revoked", "revoked_at": _iso(exc.at),
                                  "reason": exc.reason}) from exc
    except LOOKUP_ERRORS as exc:
        logger.error("credential not revoked: %s", type(exc).__name__)
        raise HTTPException(503, "The revocation could not be written. Send the request again; "
                                 "409 already_revoked means that it was.") from exc


# ── for MoltGuard on this host ──────────────────────────────────────────────

def same_host_only(request: Request) -> None:
    try:
        loopback = ipaddress.ip_address(request.client.host if request.client else "").is_loopback
    except ValueError:
        loopback = False
    if not loopback or any(h in request.headers for h in _PROXY_HEADERS):
        raise HTTPException(status_code=404, detail="Not Found")


internal = APIRouter(prefix="/internal/credential-status", include_in_schema=False,
                     dependencies=[Depends(same_host_only)])


class ReserveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject_did: str = Field(max_length=256, pattern=r"^did:[a-z0-9]+:\S+$")
    credential_type: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9]{1,63}$")
    #: What the issuer keeps instead of the credential, to ask for it later.
    reference: Optional[str] = Field(None, pattern=r"^[A-Za-z0-9:._-]{1,128}$")


@internal.post("/reserve")
async def reserve_for_moltguard(body: ReserveRequest):
    """The `credentialStatus` of a credential MoltGuard is about to sign."""
    try:
        async with _pool().acquire() as conn, conn.transaction():
            status = await status_list.reserve(conn, body.subject_did)
            await conn.execute(
                "UPDATE credential_status_entries SET service = $3, credential_type = $4, "
                "reference = $5 WHERE list_no = $1 AND idx = $2",
                *status_list.position_of({"credentialStatus": status}, status_list.REVOCATION),
                MOLTGUARD, body.credential_type, body.reference)
            return {"credentialStatus": status}
    except LOOKUP_ERRORS as exc:
        raise status_list.StatusUnavailable(type(exc).__name__) from exc


class RevokedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status_ids: list[str] = Field(default_factory=list, max_length=500)
    references: list[str] = Field(default_factory=list, max_length=500)


@internal.post("/revoked")
async def revoked_among(body: RevokedRequest):
    """`{at, reason}` for each name whose credential is revoked. A `status_id`
    that is none of ours is a 422: "not revoked" would be a guess."""
    positions = {s: position_in(s) for s in body.status_ids}
    if None in positions.values():
        raise HTTPException(422, "status_ids must name entries of our status lists")
    out = {}
    try:
        async with _pool().acquire() as conn:
            for status_id, position in positions.items():
                row = await conn.fetchrow(
                    "SELECT revoked_at, reason FROM credential_revocations "
                    "WHERE list_no = $1 AND idx = $2", *position)
                if row:
                    out[status_id] = {"at": _iso(row["revoked_at"]), "reason": row["reason"]}
            for row in await conn.fetch(
                    "SELECT e.reference, r.revoked_at, r.reason FROM credential_status_entries e "
                    "JOIN credential_revocations r ON r.list_no = e.list_no AND r.idx = e.idx "
                    "WHERE e.reference = ANY($1::text[])", body.references):
                out[row["reference"]] = {"at": _iso(row["revoked_at"]), "reason": row["reason"]}
    except LOOKUP_ERRORS as exc:
        raise HTTPException(503, "The revocations could not be read") from exc
    return {"revoked": out}
