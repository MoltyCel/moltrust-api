"""A revoked DID issues nothing and has nothing issued for it.

`agents.revoked_at` is the one place a revocation lives (app/revocation.py).
The identity routes have read it since 2026-10-07: /identity/verify says
`verified: false`, /trust/gate says DENY, /delegation/verify rejects. The
routes that issue, sign or record something on behalf of a DID did not, with
four exceptions (/vc/aae/evaluate, /vc/ipr/submit, /vc/ipr/{id}/outcome,
/board). An API key stays valid when the DID behind it is revoked, so a
revoked DID could still obtain an AgentTrustCredential, a conformity
declaration, an interaction proof and endorsements that count in
/skill/trust-score.

Every route that issues a credential, a declaration, an attestation, an
endorsement, an interaction proof, a delegation or a renewal, or that writes
a row a score counts, asks here before it signs, writes, charges or anchors
anything:

  - the acting DID (the API key's owner, or the DID the route acts for) is
    revoked: 403, the body `did_revoked_refusal` in app/main.py has always
    returned (`detail`, `code: did_revoked`, `revoked: {at, reason}`);
  - another party the artefact would name (the endorsed DID, the audience of
    a delegation) is revoked: 403 with the same `code` and `revoked`, plus
    `did` and `role` so the caller can tell which party it was;
  - the lookup itself fails: 503 `revocation_status_unavailable`. Not 200 and
    not "assume live": a lookup that did not happen is no evidence that the
    DID is live (CLAUDE.md, "Kein Rueckfallwert in der erlaubenden Richtung").

Only the named database and connection errors are caught; anything else is a
bug and propagates.

Invariant: docs/invariants/c-revoked-did-issues-nothing.yaml.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Mapping, Optional

import asyncpg
from fastapi.responses import JSONResponse

from app.api_key_store import lookup_forms
from app.revocation import revoked_among

logger = logging.getLogger("moltrust.revocation_guard")

ACTOR_DETAIL = "the DID this API key belongs to is revoked"
REVOKED_CODE = "did_revoked"
UNAVAILABLE_CODE = "revocation_status_unavailable"

# The failures of the lookup that make it a non-answer: the database said no,
# the connection is gone, or the pool could not hand one out in time.
LOOKUP_ERRORS = (
    asyncpg.PostgresError,
    asyncpg.InterfaceError,
    OSError,
    asyncio.TimeoutError,
)


def actor_refusal(revoked: dict) -> JSONResponse:
    """403 for an acting DID that is revoked. Same body as did_revoked_refusal."""
    return JSONResponse(status_code=403, content={
        "detail": ACTOR_DETAIL,
        "code": REVOKED_CODE,
        "revoked": revoked,
    })


def party_refusal(did: str, role: str, revoked: dict) -> JSONResponse:
    """403 for another party the artefact would name, e.g. the endorsed DID."""
    return JSONResponse(status_code=403, content={
        "detail": f"the {role} DID is revoked",
        "code": REVOKED_CODE,
        "revoked": revoked,
        "did": did,
        "role": role,
    })


def unavailable() -> JSONResponse:
    """503 when the revocation status could not be read. Nothing was issued."""
    return JSONResponse(status_code=503, content={
        "detail": "the revocation status could not be read; nothing was issued",
        "code": UNAVAILABLE_CODE,
    })


async def refusal(conn, actor: Optional[str],
                  parties: Optional[Mapping[str, Optional[str]]] = None) -> Optional[JSONResponse]:
    """The refusal for `actor` and `parties` ({role: did}) on `conn`, or None.

    None means: the lookup ran and none of the DIDs is revoked. An unknown DID
    is not revoked; the route's own checks deal with it.
    """
    parties = dict(parties or {})
    try:
        revoked = await revoked_among(conn, [actor, *parties.values()])
    except LOOKUP_ERRORS as exc:
        logger.warning("revocation lookup failed: %s", type(exc).__name__)
        return unavailable()
    if actor and actor in revoked:
        return actor_refusal(revoked[actor])
    for role, did in parties.items():
        if did and did in revoked:
            return party_refusal(did, role, revoked[did])
    return None


async def refuse_revoked(pool, actor: Optional[str],
                         parties: Optional[Mapping[str, Optional[str]]] = None) -> Optional[JSONResponse]:
    """`refusal` on a connection of its own, for handlers that hold none yet.

    No pool is a lookup that cannot happen: 503, never a pass.
    """
    if pool is None:
        return unavailable()
    try:
        async with pool.acquire() as conn:
            return await refusal(conn, actor, parties)
    except LOOKUP_ERRORS as exc:
        logger.warning("revocation lookup failed: %s", type(exc).__name__)
        return unavailable()


async def refuse_revoked_key(pool, api_key: str,
                             parties: Optional[Mapping[str, Optional[str]]] = None) -> Optional[JSONResponse]:
    """For routes that take the API key in the body (/skill/interaction-proof,
    /skill/endorse): the key's owner is the actor.

    A key that resolves to nobody is left to the route, which answers it as it
    always has ("Invalid API key"); only the revocation question is asked here.
    """
    if pool is None:
        return unavailable()
    try:
        async with pool.acquire() as conn:
            owner = await conn.fetchval(
                "SELECT owner_did FROM api_keys WHERE key = ANY($1::text[]) AND active = true",
                lookup_forms(api_key))
            return await refusal(conn, owner, parties)
    except LOOKUP_ERRORS as exc:
        logger.warning("revocation lookup failed: %s", type(exc).__name__)
        return unavailable()


def subject_did_of(credential) -> Optional[str]:
    """The `credentialSubject.id` of a credential, or None when it has none.

    A list of subjects with more than one id is not judged here (None); the
    registry issues one subject per credential.
    """
    if not isinstance(credential, dict):
        return None
    subject = credential.get("credentialSubject")
    if isinstance(subject, list):
        ids = {s.get("id") for s in subject if isinstance(s, dict) and s.get("id")}
        return ids.pop() if len(ids) == 1 else None
    if isinstance(subject, dict):
        sid = subject.get("id") or subject.get("agentDid")
        return sid if isinstance(sid, str) else None
    return None


class LookupUnavailable(Exception):
    """The subject's revocation status could not be read."""


async def subject_revocation(pool, did: Optional[str]) -> Optional[dict]:
    """`{did, at, reason}` when `did` is revoked, None when it is not or is None.

    Raises LookupUnavailable when the lookup fails, so the caller cannot read a
    failure as "not revoked".
    """
    if not did:
        return None
    if pool is None:
        raise LookupUnavailable("no database pool")
    try:
        async with pool.acquire() as conn:
            revoked = await revoked_among(conn, [did])
    except LOOKUP_ERRORS as exc:
        raise LookupUnavailable(type(exc).__name__) from exc
    rev = revoked.get(did)
    return {"did": did, **rev} if rev else None
