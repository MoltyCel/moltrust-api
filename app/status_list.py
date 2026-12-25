"""credentialStatus for our credentials: W3C Bitstring Status List v1.0.

Until 2026-12-23 (ops STATUSLISTE-1223) a credential we signed stayed valid for
365 days in the eyes of anyone who checked it without asking us: only
POST /credentials/verify knew about a revocation. Every new credential now
names one position in two published lists, and a verifier that fetches the
lists sees the revocation with an ordinary W3C library.

Two lists, because the standard gives the two cases different meanings
(https://www.w3.org/TR/2025/REC-vc-bitstring-status-list-20250515/, 2.1):

  revocation  the credential itself was revoked (`credentials.revoked`, or a row
              in `credential_revocations`, app/credential_revocation.py).
              "This status is not reversible."
  suspension  the DID of the subject is revoked (`agents.revoked_at`). It is
              "reversible", and so is our DID revocation: POST
              /identity/unrevoke/{did} takes it back.

A credential stands when both bits are 0. That is the same question
POST /credentials/verify answers from the same source. Credentials MoltGuard
signs name positions in the same lists. Their issuer is did:web:moltrust.ch, not
the issuer of the lists, which the standard allows.

The register stays the only source. No bit is stored: each request for a list
reads the register and builds the bits from it, so a revocation written by
a route, a cascade, a script or by hand is in the next answer. What is stored
is which position belongs to which subject (`credential_status_entries`).
Positions are drawn at random, as the standard recommends, so that a position
says nothing about when a credential was issued.

The list is signed with eddsa-jcs-2022, a W3C cryptosuite, and not with the
older proof format of our credentials, which no common library verifies. The
key is the issuer key both use.

If the position cannot be reserved, nothing is issued (StatusUnavailable, 503):
a credential outside the list could not be revoked visibly. If the register
cannot be read, the list is a 503 as well, never an older copy.

Invariant: docs/invariants/c-status-list-matches-register.yaml.
"""
from __future__ import annotations

import asyncio
import base64
import datetime
import gzip
import hashlib
import json
import secrets
from typing import Any, Iterable, Optional

import asyncpg

ISSUER_DID = "did:web:api.moltrust.ch"
VERIFICATION_METHOD = f"{ISSUER_DID}#key-ed25519"
VC_V2_CONTEXT = "https://www.w3.org/ns/credentials/v2"

#: Not below /credentials/: app/renewal.py adds `renew_at` to JSON answers
#: there, and a field added after signing breaks the proof.
ROUTE_PREFIX = "/status-lists"
BASE_URL = f"https://api.moltrust.ch{ROUTE_PREFIX}"

#: Also what keeps the answer out of scrub_secrets() in app/main.py, which
#: rewrites application/json only. The encoded list looks like a long secret.
MEDIA_TYPE = "application/vc"

REVOCATION = "revocation"
SUSPENSION = "suspension"
PURPOSES = (REVOCATION, SUSPENSION)

#: Entries per list. The standard's minimum (16 KB of bits), so that one lookup
#: does not tell the host which credential was meant.
LIST_BITS = 131_072

#: A list takes new entries until it is half full. Up to there a random
#: position is free at least every second time, so RESERVE_ATTEMPTS misses in a
#: row do not happen by chance (2**-40).
LIST_FILL = LIST_BITS // 2
RESERVE_ATTEMPTS = 40

#: How long a verifier may keep a copy, and how old the signature on a list
#: without a change gets before it is renewed. A fetched list is therefore good
#: for at least 23 more hours, and a kept copy hides a revocation for at most 24.
VALIDITY = datetime.timedelta(hours=24)
RESIGN_AFTER = datetime.timedelta(hours=1)

_DB_ERRORS = (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, asyncio.TimeoutError)


class StatusUnavailable(Exception):
    """The register could not be read or no position could be reserved."""


async def ensure_table(conn) -> None:
    await conn.execute(
        """CREATE TABLE IF NOT EXISTS credential_status_entries (
               list_no      INTEGER     NOT NULL CHECK (list_no >= 1),
               idx          INTEGER     NOT NULL CHECK (idx >= 0),
               subject_did  TEXT        NOT NULL,
               reserved_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
               PRIMARY KEY (list_no, idx))""")
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_credential_status_entries_subject "
        "ON credential_status_entries (subject_did)")


# ── the entry in a credential ───────────────────────────────────────────────

def list_url(purpose: str, list_no: int) -> str:
    return f"{BASE_URL}/{purpose}/{list_no}"


def entries(list_no: int, idx: int) -> list[dict]:
    """The `credentialStatus` value for one position: one entry per purpose."""
    return [{
        "id": f"{list_url(purpose, list_no)}#{idx}",
        "type": "BitstringStatusListEntry",
        "statusPurpose": purpose,
        "statusListIndex": str(idx),
        "statusListCredential": list_url(purpose, list_no),
    } for purpose in PURPOSES]


def position_of(credential: Any, purpose: str) -> Optional[tuple[int, int]]:
    """(list_no, idx) a credential names for `purpose` in our lists, else None.

    None for a credential issued before the lists existed. An entry that points
    into our lists and cannot be read raises: it is not the same as no entry.
    """
    if not isinstance(credential, dict):
        return None
    status = credential.get("credentialStatus")
    for entry in status if isinstance(status, list) else [status]:
        if not isinstance(entry, dict) or entry.get("statusPurpose") != purpose:
            continue
        prefix, _, number = str(entry.get("statusListCredential")).rpartition("/")
        if prefix != f"{BASE_URL}/{purpose}":
            continue
        idx = int(entry["statusListIndex"])
        if not 0 <= idx < LIST_BITS:
            raise ValueError(f"statusListIndex {idx} is outside the list")
        return int(number), idx
    return None


async def reserve(conn, subject_did: str) -> list[dict]:
    """Reserve a random free position for a credential about to be signed.

    Returns its `credentialStatus`. A position whose credential is never signed
    stays reserved and does no harm.
    """
    try:
        list_no = await conn.fetchval(
            "SELECT coalesce(max(list_no), 1) FROM credential_status_entries")
        used = await conn.fetchval(
            "SELECT count(*) FROM credential_status_entries WHERE list_no = $1", list_no)
        if used >= LIST_FILL:
            list_no += 1
        for _ in range(RESERVE_ATTEMPTS):
            idx = await conn.fetchval(
                "INSERT INTO credential_status_entries (list_no, idx, subject_did) "
                "VALUES ($1, $2, $3) ON CONFLICT (list_no, idx) DO NOTHING RETURNING idx",
                list_no, secrets.randbelow(LIST_BITS), subject_did)
            if idx is not None:
                return entries(list_no, idx)
    except _DB_ERRORS as exc:
        raise StatusUnavailable(type(exc).__name__) from exc
    raise StatusUnavailable("no free position")


async def reserve_from(pool, subject_did: str) -> list[dict]:
    """`reserve` on a connection of its own, for callers that hold none."""
    if pool is None:
        raise StatusUnavailable("no database pool")
    try:
        async with pool.acquire() as conn:
            return await reserve(conn, subject_did)
    except _DB_ERRORS as exc:
        raise StatusUnavailable(type(exc).__name__) from exc


# ── the list ────────────────────────────────────────────────────────────────

async def set_positions(conn, purpose: str, list_no: int) -> set[int]:
    """The positions of one list whose bit is 1, read from the register now."""
    if purpose == SUSPENSION:
        rows = await conn.fetch(
            "SELECT e.idx FROM credential_status_entries e "
            "JOIN agents a ON a.did = e.subject_did "
            "WHERE e.list_no = $1 AND a.revoked_at IS NOT NULL", list_no)
        return {r["idx"] for r in rows}
    if purpose == REVOCATION:
        rows = await conn.fetch(
            "SELECT raw_vc FROM credentials WHERE revoked IS TRUE AND raw_vc IS NOT NULL")
        out = set()
        for r in rows:
            raw = r["raw_vc"]
            pos = position_of(json.loads(raw) if isinstance(raw, str) else raw, purpose)
            if pos is not None and pos[0] == list_no:
                out.add(pos[1])
        # Every revocation made through POST /credentials/revoke, credentials of
        # MoltGuard among them. A row here is never taken back.
        rows = await conn.fetch(
            "SELECT idx FROM credential_revocations WHERE list_no = $1", list_no)
        return out | {r["idx"] for r in rows}
    raise ValueError(f"unknown status purpose {purpose!r}")


def encode_list(positions: Iterable[int]) -> str:
    """Multibase base64url of the gzipped bits; position 0 is the left-most bit."""
    bits = bytearray(LIST_BITS // 8)
    for idx in positions:
        if not 0 <= idx < LIST_BITS:
            raise ValueError(f"position {idx} is outside the list")
        bits[idx // 8] |= 0x80 >> (idx % 8)
    # mtime=0: the same bits give the same text.
    packed = gzip.compress(bytes(bits), mtime=0)
    return "u" + base64.urlsafe_b64encode(packed).rstrip(b"=").decode()


def _z(when: datetime.datetime) -> str:
    return when.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def list_credential(purpose: str, list_no: int, positions: Iterable[int],
                    now: datetime.datetime) -> dict:
    """The unsigned BitstringStatusListCredential."""
    url = list_url(purpose, list_no)
    return {
        "@context": [VC_V2_CONTEXT],
        "id": url,
        "type": ["VerifiableCredential", "BitstringStatusListCredential"],
        "issuer": ISSUER_DID,
        "validFrom": _z(now),
        "validUntil": _z(now + VALIDITY),
        "credentialSubject": {
            "id": f"{url}#list",
            "type": "BitstringStatusList",
            "statusPurpose": purpose,
            "encodedList": encode_list(positions),
        },
    }


def sign_eddsa_jcs_2022(document: dict, signing_key, created: str) -> dict:
    """`document` with a Data Integrity proof (VC-DI-EDDSA 3.3, eddsa-jcs-2022).

    Signed are SHA-256 over the JCS form of the proof options followed by
    SHA-256 over the JCS form of the document. `signing_key` is a
    nacl.signing.SigningKey.
    """
    import jcs
    from app.foreign_proof.common import b58encode

    options = {
        "type": "DataIntegrityProof",
        "cryptosuite": "eddsa-jcs-2022",
        "created": created,
        "verificationMethod": VERIFICATION_METHOD,
        "proofPurpose": "assertionMethod",
        "@context": document["@context"],
    }
    payload = (hashlib.sha256(jcs.canonicalize(options)).digest()
               + hashlib.sha256(jcs.canonicalize(document)).digest())
    signature = signing_key.sign(payload).signature
    return {**document, "proof": {**options, "proofValue": "z" + b58encode(signature)}}


#: (purpose, list_no) -> (positions, signed at, body). Saves a signature per
#: request; it never decides what the bits are.
_signed: dict[tuple[str, int], tuple[frozenset, datetime.datetime, bytes]] = {}


async def current_list(conn, purpose: str, list_no: int,
                       now: Optional[datetime.datetime] = None) -> Optional[bytes]:
    """The signed list as it stands now, or None if there is no such list.

    List 1 exists from the start, with all bits 0. The register is read on every
    call; the last signature is reused only while the bits are the same and it
    is younger than RESIGN_AFTER.
    """
    if purpose not in PURPOSES:
        return None
    try:
        last = await conn.fetchval(
            "SELECT coalesce(max(list_no), 1) FROM credential_status_entries")
        if not 1 <= list_no <= last:
            return None
        positions = frozenset(await set_positions(conn, purpose, list_no))
    except _DB_ERRORS as exc:
        raise StatusUnavailable(type(exc).__name__) from exc

    now = now or datetime.datetime.now(datetime.timezone.utc)
    known = _signed.get((purpose, list_no))
    if known and known[0] == positions and now - known[1] < RESIGN_AFTER:
        return known[2]

    from app.credentials import get_signing_key
    document = list_credential(purpose, list_no, positions, now)
    body = json.dumps(sign_eddsa_jcs_2022(document, get_signing_key(), _z(now))).encode()
    _signed[(purpose, list_no)] = (positions, now, body)
    return body


async def current_list_from(pool, purpose: str, list_no: int) -> Optional[bytes]:
    """`current_list` on a connection of its own."""
    if pool is None:
        raise StatusUnavailable("no database pool")
    try:
        async with pool.acquire() as conn:
            return await current_list(conn, purpose, list_no)
    except _DB_ERRORS as exc:
        raise StatusUnavailable(type(exc).__name__) from exc
