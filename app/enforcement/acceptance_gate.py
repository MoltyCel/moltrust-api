"""AAE Acceptance-Gate — D-1 (did:moltrust-only).

Verifies the compact JWS an issuer signed (AAE §5 Step 1 + Step 2) and the
subject-binding challenge-response (§5 Step 4), fail-closed, at submit-time.
Phase A resolves only did:moltrust (registry / agents table, no outbound);
did:web is deferred until the egress proxy exists.

Hardening (per #128 review) lives in app/enforcement/jws_common.py and is shared
with the Step 4 check:
- alg-confusion: JWS verified with an EXPLICIT algorithms=["EdDSA"] allowlist;
  header alg is never trusted (alg=none / HS* / RS* -> reject).
- kid: strict DID-URL validation BEFORE resolution (path-traversal / look-alike).
- canonicalization: raw_canonical = the EXACT base64url-decoded payload bytes
  (what was signed); never re-serialized. Parsed JSON is for schema only.
- JSON duplicate-keys rejected via object_pairs_hook.
"""
from __future__ import annotations

import json
import re

import jwt  # PyJWT
from app.did_patterns import DID_RESOLVE_PATTERN
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.enforcement.jws_common import (
    ALLOWED_ALGS,
    MAX_JWS_BYTES,
    MAX_PAYLOAD_B64URL,
    JwsGuardError,
    check_size_caps,
    protected_header,
    reject_duplicate_keys,
    split_kid,
)
from app.enforcement.delegation_chain import (
    DelegationChainError, _parse_rfc3339, constraint_list, verify_delegation_chain,
)
from app.enforcement.did_key import KeyResolutionError, require_current_key
from app.enforcement.subject_binding import SubjectBindingError, verify_subject_binding

CTY_AAE = "aae+json"
# signing-DID strict format (matches main.DID_PATTERN); the fragment is checked separately.
# The resolution pattern, `ext_` included: a signer is an existing agent.
# One definition in app/did_patterns.py, the reasoning sits there.
_DID_MOLTRUST_RE = DID_RESOLVE_PATTERN

# Kept as module names for callers and tests that referenced them before the split.
_split_kid = split_kid
_reject_duplicate_keys = reject_duplicate_keys


class AcceptanceError(ValueError):
    """AAE acceptance rejected (fail-closed). Maps to HTTP 422 at the boundary."""


async def _resolve_moltrust_ed25519(signing_did: str, kid: str, conn) -> bytes:
    """did:moltrust resolution. Returns the 32-byte Ed25519 public key authorized
    for assertionMethod, or raises. The kid must name the key in force, the one
    the DID document lists in assertionMethod; a revoked DID resolves to no key
    (app/enforcement/did_key.py, ops V6)."""
    if not _DID_MOLTRUST_RE.match(signing_did):
        raise AcceptanceError("signing DID is not a valid did:moltrust")
    try:
        return await require_current_key(conn, signing_did, kid)
    except KeyResolutionError as e:
        raise AcceptanceError(f"signing DID: {e}")


_MEMBER_TYPES = (("mandate", dict, "an object"), ("validity", dict, "an object"))


def _require_member_types(aae: dict) -> None:
    """§5 Step 2: a member of the wrong JSON type is a rejection."""
    for name, kind, wanted in _MEMBER_TYPES:
        if not isinstance(aae[name], kind):
            raise AcceptanceError(f"credentialSubject.aae.{name} must be {wanted}, "
                                  f"not {type(aae[name]).__name__}")
    if "delegation" in aae["mandate"] and not isinstance(aae["mandate"]["delegation"], dict):
        # delegation_chain.py reads anything but an object as "not delegated".
        raise AcceptanceError("mandate.delegation must be an object")


async def _verify_envelope_core(aae_jws: str, conn) -> tuple[dict, str, bytes, str]:
    """§5 Step 1 (signature + signing-authority) + Step 2 (payload/schema/cty).

    Returns (vc, signing_did, payload_bytes, issuer_trust_tier). This is the part of
    the algorithm that applies to every AAE in a chain, so the Step 9 walk runs it
    over each inline ancestor. Step 4 and Step 5 are deliberately not part of it:
    the draft forbids applying subject binding and the single-use check to ancestors.
    """
    try:
        check_size_caps(aae_jws, what="aae_jws")
    except JwsGuardError as e:
        raise AcceptanceError(str(e))

    # --- read protected header WITHOUT trusting it (to obtain alg / cty / kid) ---
    # Duplicate members are refused rather than resolved: with last-wins parsing, which
    # `kid` applies would depend on the parser instead of on the token.
    try:
        header = protected_header(aae_jws, what="aae_jws")
    except JwsGuardError as e:
        raise AcceptanceError(str(e))

    # alg-confusion guard: explicit, before any key operation. Never trust header alg as policy.
    if header.get("alg") != "EdDSA":
        raise AcceptanceError("alg must be EdDSA")
    if header.get("cty") != CTY_AAE:
        raise AcceptanceError('protected-header cty must be "aae+json"')

    kid = header.get("kid")
    try:
        signing_did, _frag = split_kid(kid)  # validates kid (traversal/look-alike) BEFORE resolve
    except JwsGuardError as e:
        raise AcceptanceError(str(e))

    # --- DID-method dispatch (Phase A: did:moltrust only) ---
    if signing_did.startswith("did:moltrust:"):
        pub_raw = await _resolve_moltrust_ed25519(signing_did, kid, conn)  # validated kid
        issuer_trust_tier = "trusted"  # did:moltrust registry key
    elif signing_did.startswith("did:web:"):
        raise NotImplementedError("did:web resolution is Phase B (requires egress-proxy)")
    else:
        raise AcceptanceError("unsupported DID method (Phase A: did:moltrust only)")

    pub = Ed25519PublicKey.from_public_bytes(pub_raw)

    # --- verify signature with EXPLICIT allowlist + explicit verify_signature -> exact bytes ---
    try:
        payload_bytes = jwt.api_jws.PyJWS().decode(
            aae_jws, key=pub, algorithms=ALLOWED_ALGS,
            options={"verify_signature": True},  # never rely on a library default
        )
    except Exception:
        raise AcceptanceError("JWS signature verification failed")
    # payload_bytes are the exact bytes the issuer signed — NEVER re-serialize these.

    # --- Step 2: payload / schema (parse for checks only; signature already bound to bytes) ---
    try:
        vc = json.loads(payload_bytes.decode("utf-8"), object_pairs_hook=reject_duplicate_keys)
    except JwsGuardError as e:
        raise AcceptanceError(str(e))
    except Exception:
        raise AcceptanceError("payload is not valid UTF-8 JSON")
    if not isinstance(vc, dict):
        raise AcceptanceError("payload is not a JSON object")

    issuer = vc.get("issuer")
    cs = vc.get("credentialSubject")
    if not isinstance(vc.get("id"), str) or not isinstance(issuer, str) or not isinstance(cs, dict):
        raise AcceptanceError("VC must contain id, issuer (string), credentialSubject (object)")
    if not isinstance(cs.get("id"), str):
        raise AcceptanceError("VC missing credentialSubject.id")
    aae = cs.get("aae")
    if not isinstance(aae, dict) or not all(k in aae for k in ("mandate", "constraints", "validity")):
        raise AcceptanceError("credentialSubject.aae must contain mandate, constraints, validity")
    _require_member_types(aae)
    try:  # an array from here on; payload_bytes keeps the form that was signed
        aae["constraints"] = constraint_list(aae["constraints"])
    except DelegationChainError as e:
        raise AcceptanceError(f"credentialSubject.{e}")

    # --- signing-authority: the signing DID MUST equal the VC issuer. A delegated AAE
    # narrows this further in Step 9, where both must also equal delegator_did. ---
    if signing_did != issuer:
        raise AcceptanceError("signing DID does not match VC issuer")

    return vc, signing_did, payload_bytes, issuer_trust_tier


def _require_timestamp(vc: dict, value, name: str) -> None:
    """Anything but a timestamp is a rejection: nobody could say whether it has been
    reached."""
    try:
        _parse_rfc3339(value, name)
    except DelegationChainError as e:
        raise AcceptanceError(f"AAE {vc['id']}: {e}")
    except OverflowError:  # year 1 or 9999 with an offset that leaves the calendar
        raise AcceptanceError(f"AAE {vc['id']}: {name} is out of range")


def _require_bounds(vc: dict) -> None:
    """validity.not_before and validity.not_after, both REQUIRED (§2.4). Without an end an
    authorization never ends. null counts as absent. The ancestors of a delegated AAE are
    held to the same in the Step 9 walk, which compares their windows."""
    validity = vc["credentialSubject"]["aae"]["validity"]
    for name in ("not_before", "not_after"):
        if validity.get(name) is None:
            raise AcceptanceError(f"AAE {vc['id']}: validity.{name} is required")
        _require_timestamp(vc, validity[name], f"validity.{name}")


def _valid_from(vc: dict) -> str | None:
    """The validFrom of the credential (§2.4), None when it carries none. null counts as
    absent, as in envelope_proof.py."""
    value = vc.get("validFrom")
    if value is not None:
        _require_timestamp(vc, value, "validFrom")
    return value


def _ancestor_record(vc: dict) -> dict:
    """What Steps 3 and 8 need of an ancestor, now and at every evaluation. Its
    not_before is not in here: the walk has the child's start no earlier."""
    subject = vc["credentialSubject"]
    return {"aae_id": vc["id"], "issuer_did": vc["issuer"], "subject_did": subject["id"],
            "revocation_check": subject["aae"]["validity"].get("revocation_check"),
            "valid_from": _valid_from(vc)}


async def _core_for_ancestor(aae_jws: str, conn) -> tuple[dict, str]:
    """Adapter the Step 9 walk calls for each inline ancestor."""
    vc, signing_did, _payload, _tier = await _verify_envelope_core(aae_jws, conn)
    return vc, signing_did


async def verify_aae_jws(aae_jws: str, conn, *, subject_challenge_jws: str | None = None,
                         aud: str | None = None, ancestor_jws: list | None = None) -> dict:
    """§5 Step 1 + Step 2 + Step 4 + Step 9 (delegation chain, inline ancestors).

    Returns the verified envelope fields (incl. raw_canonical = exact signed bytes,
    issuer_trust_tier) on success; raises AcceptanceError (fail-closed) on any failure.

    SCOPE: both bounds of the validity window have to be there and readable; comparing them
    with the clock (§5 Step 3), single_use (Step 5), action and constraint
    evaluation (Step 6+7) are enforced by the Evaluator at evaluate-time, and so is the
    revocation status (Step 8) of the presented AAE. The status of the ancestors is not
    asked here, because this function holds a database connection: `ancestors` lists what
    to ask, parent first, and the caller asks before it stores anything
    (evaluator.eval_ancestor_revocation). `valid_from` here and in `ancestors` is the
    validFrom of each credential, well-formed but not compared with the clock: the caller
    does that too (evaluator.valid_from_denial). did:web resolution and ancestor retrieval over
    delegator_aae_uri are deferred; see docs/specs/d1-acceptance-gate-design.md.
    """
    vc, signing_did, payload_bytes, issuer_trust_tier = await _verify_envelope_core(aae_jws, conn)
    cs = vc["credentialSubject"]
    aae = cs["aae"]
    # Both before Step 4: a form error does not cost the nonce.
    _require_bounds(vc)
    valid_from = _valid_from(vc)

    # --- Step 4: subject-binding challenge-response (holder proof-of-possession) ---
    if not isinstance(subject_challenge_jws, str) or not subject_challenge_jws:
        raise AcceptanceError(
            "subject-binding challenge-response required (§5 Step 4): "
            "obtain a nonce from POST /vc/aae/challenge and sign it under credentialSubject.id")
    try:
        binding = await verify_subject_binding(
            subject_challenge_jws, conn, aae_id=vc["id"], subject_did=cs["id"], aud=aud)
    except SubjectBindingError as e:
        raise AcceptanceError(f"subject binding failed: {e}")

    # --- Step 9: delegation chain, conditional on a delegation member ---
    parsed: dict[str, dict] = {}

    async def ancestor_core(raw, c):
        ancestor, did = await _core_for_ancestor(raw, c)
        parsed[ancestor["id"]] = ancestor
        return ancestor, did

    try:
        chain = await verify_delegation_chain(
            vc, aae_jws=aae_jws, ancestor_jws=ancestor_jws, conn=conn,
            verify_core=ancestor_core, signing_did=signing_did)
    except AcceptanceError:
        raise
    except DelegationChainError as e:
        raise AcceptanceError(f"delegation chain rejected: {e}")
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as e:
        # Members of an ancestor in a shape the walk does not expect, a missing
        # delegation.depth for one. Same answer as in envelope_proof.py.
        raise AcceptanceError(
            f"delegation chain unreadable ({type(e).__name__}): a member of mandate.delegation, "
            "constraints or validity is missing or has the wrong type")

    return {
        "raw_canonical": payload_bytes,      # exact signed bytes (-> aae_ref = sha256(raw_canonical))
        "aae_id": vc["id"],
        "issuer_did": vc["issuer"],
        "subject_did": cs["id"],
        "envelope_signature": aae_jws,
        "mandate": aae["mandate"],
        "constraints": aae["constraints"],
        "validity": aae["validity"],
        "valid_from": valid_from,
        "aae_version": str(aae.get("aae_version", "1.0")),
        "taxonomy_version": str(aae.get("taxonomy_version", "1.0")),
        "issuer_trust_tier": issuer_trust_tier,
        "subject_binding": binding,
        "delegation_chain": chain,
        # path[0] is the presented AAE; ancestors supplied off the path do not count.
        "ancestors": [_ancestor_record(parsed[i]) for i in chain["path"][1:]] if chain else [],
    }
