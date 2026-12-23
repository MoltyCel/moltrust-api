"""Where a mandate at the /enforce boundary comes from (ops ENFORCE-ECHTHEIT-1222).

The kernel (`enforce_check.py`, `f_ext`) decides over the mandate it is handed and
cannot tell one its principal signed from one the caller typed. This module runs in
front of it for callers who send the envelope itself (`aae_jws`, for a delegated one
also `ancestor_jws`): signature and key in force of every envelope, issuer, payload,
delegation chain, validity window, revocation (AAE section 5 steps 1, 2, 3, 8, 9).

An envelope that does not hold hands the kernel no mandate. The kernel then answers
DENY the way it does for any missing mandate, so no record with a PERMIT over a forged
mandate exists that somebody could pass on, and POST /enforce/ratify has no mandate to
derive an authority from. The reason of the refusal travels in `authenticity`.

The verdict core is not touched: the draft fixes its entries (section 2.5.2, "and no
others") and forbids server time in it (2.5.3). What this module establishes stands
next to the record. In a receipt it is covered by the receipt signature and carries
the envelopes, so `moltrust-verify` repeats the check (V5) against keys of the
verifier's own trust list.

Steps that are not run are listed in NOT_CHECKED and returned with every answer.
Two of them cannot be left out silently: an envelope that is single-use or carries a
required CONSTRAINTS entry is refused, because this endpoint holds no state and
evaluates grants only, and the draft requires rejection in that case (sections 2.3
and 2.4).

No fallback in the permitting direction: a database error leaves here as an exception
and becomes a 503; every way of not knowing the revocation status is a refusal.
"""
from __future__ import annotations

import asyncio
import base64
import datetime
import hashlib
import json
import re
from typing import Any, Optional

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.enforcement.acceptance_gate import AcceptanceError, _verify_envelope_core
from app.enforcement.delegation_chain import (
    MAX_ANCESTORS, DelegationChainError, verify_delegation_chain,
)
from app.enforcement.did_key import KeyResolutionError, require_current_key
from app.enforcement.enforce_check import _TAG_MANDATE, _ct_eq, _digest
from app.enforcement.evaluator import _eval_revocation_check
from app.enforcement.jws_common import check_size_caps, reject_duplicate_keys, split_kid

VERIFIED = "verified"
REFUSED = "refused"
NOT_CHECKED_STATUS = "not_checked"

# Refusal codes. moltrust_enforce/envelope.py carries the same strings.
SIGNATURE_INVALID = "mandate_signature_invalid"
KEY_NOT_IN_FORCE = "signing_key_not_in_force"
ENVELOPE_INVALID = "envelope_invalid"
CHAIN_INVALID = "delegation_chain_invalid"
OUTSIDE_WINDOW = "outside_validity_window"
CONDITION_NOT_EVALUATED = "envelope_condition_not_evaluated"
MANDATE_DIFFERS = "mandate_differs_from_envelope"
ISSUER_NOT_EXPECTED = "issuer_not_expected"
REVOKED = "mandate_revoked"
REVOCATION_UNKNOWN = "revocation_unknown"

NOT_CHECKED = (
    "subject binding: that the presenting agent controls credentialSubject.id "
    "(AAE section 5 step 4)",
    "mandate.actions identifiers; the grants decide (step 6)",
)
BARE_NOTE = ("The origin of this mandate was not verified: no signature, issuer, validity "
             "window, delegation chain or revocation was checked. Send aae_jws to have "
             "them checked.")
VERIFIED_NOTE = ("The named issuer signed this mandate. Whether that issuer may grant it is "
                 "the relying party's decision; expected_issuer pins it.")

# All lookups of one chain together; each one has its own timeout in evaluator.py.
REVOCATION_TOTAL_SECONDS = 5.0
MAX_ID_LEN = 2048
_B64URL = re.compile(r"^[A-Za-z0-9_-]+$")
_ENVELOPE_FIELDS = ("aae_jws", "ancestor_jws", "expected_issuer")


class Refused(Exception):
    """The envelope does not hold. `code` is stable, the text is for a reader."""

    def __init__(self, code: str, reason: str):
        super().__init__(reason)
        self.code = code


# ------------------------------------------------------------------ request form

def envelope_request(body: dict) -> Optional[dict]:
    """The signed form of the request, or None for a bare mandate.

    Raises ValueError where the request asks for a check without bringing what the
    check needs: ignoring `expected_issuer` next to a bare mandate would answer a
    question the caller did ask with a verdict that does not contain it.
    """
    if "aae_jws" not in body:
        for name in _ENVELOPE_FIELDS[1:]:
            if name in body:
                raise ValueError(f"{name} needs aae_jws; a bare mandate is not verified")
        return None
    if "ancestors" in body:
        raise ValueError("ancestors belong to a bare mandate; with aae_jws send the signed "
                         "parents as ancestor_jws")
    ancestor_jws = body.get("ancestor_jws")
    if ancestor_jws is None:
        ancestor_jws = []
    if not isinstance(ancestor_jws, list) or len(ancestor_jws) > MAX_ANCESTORS or not all(
            isinstance(a, str) and a.isascii() for a in ancestor_jws):
        raise ValueError(f"ancestor_jws must be an array of at most {MAX_ANCESTORS} "
                         "compact JWS strings")
    expected = body.get("expected_issuer")
    if "expected_issuer" in body and not _id_ok(expected):
        raise ValueError("expected_issuer must be a DID")
    out = {"aae_jws": body["aae_jws"], "ancestor_jws": ancestor_jws, "expected_issuer": expected}
    if body.get("mandate") is not None:
        out["sent_mandate"] = body["mandate"]
    return out


def claimed_mandate(aae_jws: Any) -> Any:
    """The mandate an envelope names, unverified. For counting the operation only."""
    try:
        check_size_caps(aae_jws, what="aae_jws")
        vc = json.loads(_b64url(aae_jws.split(".")[1]))
        return vc["credentialSubject"]["aae"]["mandate"]
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError):
        return None


def bare_statement() -> dict:
    """`authenticity` of every answer about a bare mandate."""
    return {"status": NOT_CHECKED_STATUS, "note": BARE_NOTE}


def receipt_statement(statement: dict, request: Optional[dict]) -> dict:
    """`authenticity` as a receipt carries it: with the envelopes, so it can be repeated."""
    if request is None:
        return statement
    jws = request["aae_jws"]
    return {**statement,
            "aae_jws": jws if isinstance(jws, str) and jws.isascii() else None,
            "ancestor_jws": list(request["ancestor_jws"])}


# ----------------------------------------------------------------------- helpers

def _b64url(segment: str) -> bytes:
    """Strict base64url without padding: one spelling per value."""
    if not _B64URL.match(segment or ""):
        raise ValueError("not base64url")
    raw = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    if base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") != segment:
        raise ValueError("not canonical base64url")
    return raw


def _id_ok(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= MAX_ID_LEN and value.isascii()


def _plain(text: str) -> str:
    """Reasons quote envelope content; keep them short and encodable."""
    return text.encode("ascii", "backslashreplace").decode("ascii")[:400]


def _ts(at: datetime.datetime) -> str:
    return at.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(value: Any, what: str) -> datetime.datetime:
    try:
        parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        raise Refused(ENVELOPE_INVALID, f"{what} is missing or not an RFC 3339 timestamp")
    if parsed.tzinfo is None:
        raise Refused(ENVELOPE_INVALID, f"{what} carries no UTC offset")
    return parsed


def _aae(vc: dict) -> dict:
    return vc["credentialSubject"]["aae"]


# ------------------------------------------------------------------ one envelope

async def _one(raw: Any, conn, entries: list) -> tuple[dict, str]:
    """Steps 1 and 2 over one compact JWS. Returns (vc, signing DID)."""
    try:
        check_size_caps(raw, what="envelope")
        if not raw.isascii():
            raise ValueError("not ASCII")
        head_b64, payload_b64, sig_b64 = raw.split(".")
        header = json.loads(_b64url(head_b64), object_pairs_hook=reject_duplicate_keys)
        _b64url(payload_b64)
        if not isinstance(header, dict):
            raise ValueError("protected header is not an object")
        if "crit" in header or "b64" in header:
            raise ValueError("protected header carries crit or b64")
        kid = header.get("kid")
        did, _fragment = split_kid(kid)
    except (ValueError, RecursionError) as e:  # JwsGuardError is a ValueError
        raise Refused(ENVELOPE_INVALID, f"envelope is malformed: {e}")
    entry = {"jws_sha256": hashlib.sha256(raw.encode("ascii")).hexdigest(),
             "kid": kid, "public_key": None, "aae_id": None}
    entries.append(entry)

    try:
        key = await require_current_key(conn, did, kid)
    except KeyResolutionError as e:
        raise Refused(KEY_NOT_IN_FORCE, f"the signing key is not in force: {e}")
    entry["public_key"] = base64.b64encode(key).decode("ascii")

    try:
        Ed25519PublicKey.from_public_bytes(key).verify(
            _b64url(sig_b64), f"{head_b64}.{payload_b64}".encode("ascii"))
    except (InvalidSignature, ValueError):
        raise Refused(SIGNATURE_INVALID,
                      "mandate signature does not verify: the envelope was changed after "
                      f"signing or was not signed by {kid}")
    # The acceptance gate of POST /vc/aae/submit over the same bytes: algorithm, cty,
    # schema, issuer. It verifies the signature a second time with its own code.
    try:
        vc, signing_did, _payload, _tier = await _verify_envelope_core(raw, conn)
    except (AcceptanceError, NotImplementedError) as e:
        raise Refused(ENVELOPE_INVALID, f"envelope refused: {e}")

    aae = _aae(vc)
    mandate = aae["mandate"]
    if not (_id_ok(vc["id"]) and _id_ok(vc["credentialSubject"]["id"])):
        raise Refused(ENVELOPE_INVALID, "envelope id or subject id is not a plain identifier")
    if not (isinstance(mandate, dict) and isinstance(aae["constraints"], list)
            and isinstance(aae["validity"], dict)):
        raise Refused(ENVELOPE_INVALID,
                      "mandate and validity must be objects, constraints an array")
    if "delegation" in mandate and not isinstance(mandate["delegation"], dict):
        # delegation_chain.py reads anything but an object as "not delegated".
        raise Refused(ENVELOPE_INVALID, "mandate.delegation is not an object")
    entry["aae_id"] = vc["id"]
    return vc, signing_did


def _within_window(chain: list, at: datetime.datetime) -> None:
    """Step 3 over the whole chain, validFrom included. No skew allowance."""
    for vc in chain:
        validity = _aae(vc)["validity"]
        starts = [_parse_time(validity.get("not_before"), "validity.not_before")]
        if vc.get("validFrom") is not None:
            starts.append(_parse_time(vc["validFrom"], "validFrom"))
        end = _parse_time(validity.get("not_after"), "validity.not_after")
        if not max(starts) <= at <= end:
            raise Refused(OUTSIDE_WINDOW,
                          f"envelope {vc['id']} is not valid at {_ts(at)}: "
                          f"{_ts(max(starts))} to {_ts(end)}")


def _no_open_condition(vc: dict) -> None:
    """What the envelope makes a condition and this endpoint cannot evaluate."""
    single_use = _aae(vc)["validity"].get("single_use", False)
    if single_use is not False:
        raise Refused(CONDITION_NOT_EVALUATED,
                      "the envelope is single-use and this endpoint keeps no state; "
                      "use POST /vc/aae/evaluate")
    for c in _aae(vc)["constraints"]:
        if not isinstance(c, dict) or c.get("required", True) is not False:
            ctype = c.get("type") if isinstance(c, dict) else None
            raise Refused(CONDITION_NOT_EVALUATED,
                          f"the envelope requires constraint {ctype!r}, which this endpoint "
                          "does not evaluate (grants only); use POST /vc/aae/evaluate")


# -------------------------------------------------------------------- revocation

async def _revocation_of(vc: dict) -> dict:
    """Step 8 for one envelope, over the lookup of evaluator.py."""
    try:
        v = await _eval_revocation_check(
            _aae(vc)["validity"], vc["id"], vc["credentialSubject"]["id"])
    except (ValueError, OSError) as e:  # a host name the resolver cannot encode, for one
        return {"aae_id": vc["id"], "status": "unknown", "reason": type(e).__name__}
    if v is None:
        return {"aae_id": vc["id"], "status": "no_endpoint_named"}
    if v["verdict"] == "ALLOW":
        return {"aae_id": vc["id"], "status": "not_revoked"}
    if v.get("code") == "revoked":
        return {"aae_id": vc["id"], "status": "revoked"}
    return {"aae_id": vc["id"], "status": "unknown", "reason": _plain(v["reason"])}


async def _revocation(chain: list) -> list:
    try:
        return list(await asyncio.wait_for(
            asyncio.gather(*(_revocation_of(vc) for vc in chain)), REVOCATION_TOTAL_SECONDS))
    except asyncio.TimeoutError:
        return [{"aae_id": vc["id"], "status": "unknown",
                 "reason": f"no answer within {REVOCATION_TOTAL_SECONDS:g} s"} for vc in chain]


# ------------------------------------------------------------------------ public

async def _verify(request: dict, conn, at: datetime.datetime, statement: dict) -> list:
    """The verified chain, presented envelope first, or Refused. Everything but the
    revocation status. Fills `statement` as far as it gets."""
    parsed: dict = {}
    entries = statement["envelopes"]

    async def ancestor(raw, c):
        vc, did = await _one(raw, c, entries)
        parsed.setdefault(vc["id"], vc)
        return vc, did

    vc, signing_did = await _one(request["aae_jws"], conn, entries)
    statement.update(aae_id=vc["id"], issuer=vc["issuer"])
    mandate = _aae(vc)["mandate"]

    if "sent_mandate" in request:
        sent = _digest(_TAG_MANDATE, request["sent_mandate"])
        statement["sent_mandate_digest"] = sent
        if sent is None or not _ct_eq(sent, _digest(_TAG_MANDATE, mandate)):
            raise Refused(MANDATE_DIFFERS,
                          "the mandate sent along is not the one the envelope signs")

    try:
        walk = await verify_delegation_chain(
            vc, aae_jws=request["aae_jws"], ancestor_jws=request["ancestor_jws"], conn=conn,
            verify_core=ancestor, signing_did=signing_did)
    except (DelegationChainError, NotImplementedError) as e:
        raise Refused(CHAIN_INVALID, f"delegation chain refused: {e}")
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        # Members of an ancestor in a shape the walk does not expect.
        raise Refused(CHAIN_INVALID, f"delegation chain unreadable ({type(e).__name__})")
    chain = [vc] + ([parsed[i] for i in walk["path"][1:]] if walk else [])
    statement["path"] = [c["id"] for c in chain]
    statement["root_issuer"] = chain[-1]["issuer"]

    expected = request["expected_issuer"]
    if expected is not None:
        statement["expected_issuer"] = expected
        if not _ct_eq(expected, statement["root_issuer"]):
            raise Refused(ISSUER_NOT_EXPECTED,
                          f"the authority comes from {statement['root_issuer']}, "
                          f"expected was {expected}")

    _within_window(chain, at)
    _no_open_condition(vc)
    return chain


async def _not_revoked(chain: list, statement: dict) -> None:
    statement["revocation"] = await _revocation(chain)
    for r in statement["revocation"]:
        if r["status"] == "revoked":
            raise Refused(REVOKED, f"envelope {r['aae_id']} is revoked")
    for r in statement["revocation"]:
        if r["status"] == "unknown":
            raise Refused(REVOCATION_UNKNOWN,
                          f"the revocation status of envelope {r['aae_id']} could not be "
                          f"determined: {r['reason']}")


async def verify_envelope(request: dict, pool, now: datetime.datetime) -> tuple[Any, dict]:
    """(mandate for the kernel, authenticity statement).

    The mandate is None unless every check held. Database errors are not caught here.
    The connection goes back to the pool before the revocation lookup: how long that
    takes is up to a host the caller named.
    """
    at = now.astimezone(datetime.timezone.utc).replace(microsecond=0)
    statement: dict = {"status": REFUSED, "code": None, "reason": None, "checked_at": _ts(at),
                       "aae_id": None, "issuer": None, "envelopes": [],
                       "not_checked": list(NOT_CHECKED)}
    try:
        async with pool.acquire() as conn:
            chain = await _verify(request, conn, at, statement)
        await _not_revoked(chain, statement)
    except Refused as e:
        statement.update(code=e.code, reason=_plain(str(e)))
        return None, statement
    statement.update(status=VERIFIED, note=VERIFIED_NOTE)
    return _aae(chain[0])["mandate"], statement
