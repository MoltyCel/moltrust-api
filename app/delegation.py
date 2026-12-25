"""UCAN 0.10.0 delegation tokens (JWT), minting + verification.

Pinned to docs/spec-fakten/ucan-0.10.0.md. MolTrust registry Ed25519 key signs
all tokens (iss = did:web:api.moltrust.ch, verifiable via /.well-known/jwks.json);
the delegating agent DID is carried in fct.delegator. Proofs are embedded UCAN
JWT strings in `prf` (self-contained chain) — deliberate, documented deviation
from 0.10.0's [CID] proofs so a chain verifies end-to-end in one call.
"""
from __future__ import annotations

import base64
import datetime
import json
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.registry_keys import get_private_key, get_public_key_bytes

UCAN_VERSION = "0.10.0"
ISSUER_DID = "did:web:api.moltrust.ch"
MAX_CHAIN_DEPTH = 8


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _now() -> int:
    return int(datetime.datetime.utcnow().timestamp())


# --- Minting ----------------------------------------------------------------
def mint_ucan(*, delegator_did: str, audience_did: str, capabilities: dict,
              ttl_seconds: int = 3600, not_before: int | None = None,
              nonce: str | None = None, facts: dict | None = None,
              proofs: list[str] | None = None) -> str:
    """Mint a signed UCAN 0.10.0 JWT. Signature = Ed25519 over b64(header).b64(payload)."""
    header = {"alg": "EdDSA", "typ": "JWT"}
    now = _now()
    fct = dict(facts or {})
    fct["delegator"] = delegator_did
    payload = {
        "ucv": UCAN_VERSION,
        "iss": ISSUER_DID,
        "aud": audience_did,
        "nbf": not_before if not_before is not None else now,
        "exp": now + int(ttl_seconds) if ttl_seconds else None,
        "cap": capabilities,
        "fct": fct,
        "prf": proofs or [],
    }
    if nonce:
        payload["nnc"] = nonce
    h_b64 = _b64url_encode(json.dumps(header, separators=(",", ":"), sort_keys=True).encode())
    p_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    sig = get_private_key().sign(signing_input)
    return f"{h_b64}.{p_b64}.{_b64url_encode(sig)}"


# --- Attenuation ------------------------------------------------------------
def _caveat_narrower(child_cavs: list, parent_cavs: list) -> bool:
    """child caveat array must be equal-or-narrower than parent (0.10.0 rules)."""
    if parent_cavs == []:          # empty array disallows the capability
        return False
    if parent_cavs == [{}]:        # parent unrestricted -> any child narrows
        return True
    if child_cavs == [{}] or child_cavs == []:
        return False               # escalation to unrestricted / disallow mismatch
    # every child caveat must be a superset (>= restrictive) of some parent caveat
    for c in child_cavs:
        if not isinstance(c, dict):
            return False
        if not any(isinstance(p, dict) and all(c.get(k) == v for k, v in p.items()) for p in parent_cavs):
            return False
    return True


def cap_is_narrower(child_cap: dict, parent_cap: dict) -> bool:
    """Every resource+ability in child must be present in parent and equal-or-narrower."""
    if not isinstance(child_cap, dict) or not isinstance(parent_cap, dict):
        return False
    for resource, abilities in child_cap.items():
        if resource not in parent_cap:
            return False
        for ability, caveats in abilities.items():
            if ability not in parent_cap[resource]:
                return False
            if not _caveat_narrower(caveats, parent_cap[resource][ability]):
                return False
    return True


# --- Policy -----------------------------------------------------------------
async def policy_problem(conn, delegator_did: str, n_proofs: int) -> tuple[int, str] | None:
    """(status, detail) when the delegator's agent_delegation_config refuses a
    token with `n_proofs` embedded proofs, else None. An absent table or row
    allows, as it always has. Every token MolTrust mints passes this gate."""
    try:
        cfg = await conn.fetchrow(
            "SELECT delegation_permitted, max_depth, constraint_mode "
            "FROM agent_delegation_config WHERE did = $1", delegator_did)
    except Exception:
        cfg = None
    if cfg is None:
        return None
    if not cfg["delegation_permitted"]:
        return 403, "delegation not permitted for this delegator (configure first)"
    if cfg["max_depth"] and n_proofs >= cfg["max_depth"]:
        return 400, f"proof depth exceeds configured max_depth={cfg['max_depth']}"
    if cfg["constraint_mode"] == "restrict" and not n_proofs:
        return 400, "constraint_mode 'restrict' forbids minting a root delegation"
    return None


# --- Verification -----------------------------------------------------------
class TokenFormatError(ValueError):
    """The token as presented is not one we issue. The text goes to the caller."""


def _decode_token(token: str) -> tuple[dict, dict, bytes, bytes]:
    parts = token.split(".")
    if len(parts) != 3:
        raise TokenFormatError("not a compact JWT (need 3 segments)")
    header = json.loads(_b64url_decode(parts[0]))
    payload = json.loads(_b64url_decode(parts[1]))
    sig = _b64url_decode(parts[2])
    # One spelling per signature (ops DEFEKT-API-1222). The decoder also reads
    # padding, foreign characters and set spare bits in the last character, but
    # the leak canary looks the token up by the SHA-256 of its text. The first
    # two segments are covered by the signature as text; this one is not.
    if _b64url_encode(sig) != parts[2]:
        raise TokenFormatError("signature is not canonical base64url, the form the token was issued in")
    signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    return header, payload, sig, signing_input


def _verify_sig(signing_input: bytes, sig: bytes) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(get_public_key_bytes()).verify(sig, signing_input)
        return True
    except InvalidSignature:
        return False


def verify_ucan(token: str, *, expected_audience: str | None = None,
                revoked_dids: set[str] | None = None, _depth: int = 0) -> dict:
    """Verify a UCAN 0.10.0 JWT + its embedded proof chain. Returns a structured result."""
    revoked_dids = revoked_dids or set()
    errors: list[str] = []
    checks: dict[str, bool] = {}
    try:
        header, payload, sig, signing_input = _decode_token(token)
    except TokenFormatError as e:
        return {"valid": False, "errors": [f"decode: {e}"], "checks": {}}
    except Exception:  # the caller's own bytes: not base64url, not JSON
        return {"valid": False, "errors": ["decode: header or payload is not base64url JSON"],
                "checks": {}}

    checks["header_typ_alg"] = header.get("typ") == "JWT" and header.get("alg") == "EdDSA"
    if header.get("alg") == "none":
        errors.append("alg 'none' forbidden")
    if not checks["header_typ_alg"]:
        errors.append("header must be {alg:EdDSA, typ:JWT}")

    checks["signature"] = _verify_sig(signing_input, sig)
    if not checks["signature"]:
        errors.append("Ed25519 signature invalid (must verify against issuer JWKS)")

    checks["required_fields"] = all(k in payload for k in ("ucv", "iss", "aud", "cap")) and "exp" in payload
    if not checks["required_fields"]:
        errors.append("missing required field(s): ucv/iss/aud/exp/cap")

    now = _now()
    nbf, exp = payload.get("nbf"), payload.get("exp")
    checks["time_bounds"] = (nbf is None or now >= nbf) and (exp is None or now <= exp)
    if not checks["time_bounds"]:
        errors.append("token not currently valid (nbf/exp)")

    if expected_audience is not None:
        checks["audience"] = payload.get("aud") == expected_audience
        if not checks["audience"]:
            errors.append("aud does not match expected executor DID")

    delegator = (payload.get("fct") or {}).get("delegator")
    if delegator in revoked_dids or payload.get("aud") in revoked_dids:
        checks["not_revoked"] = False
        errors.append("delegator or audience DID is revoked")
    else:
        checks["not_revoked"] = True

    # Proof chain
    proofs = payload.get("prf") or []
    checks["depth_ok"] = _depth < MAX_CHAIN_DEPTH
    if not checks["depth_ok"]:
        errors.append(f"chain exceeds max depth {MAX_CHAIN_DEPTH}")
    if proofs and checks["depth_ok"]:
        chain_ok = True
        for pj in proofs:
            pres = verify_ucan(pj, revoked_dids=revoked_dids, _depth=_depth + 1)
            if not pres["valid"]:
                chain_ok = False
                errors.append("proof invalid: " + "; ".join(pres.get("errors", []))[:200])
                continue
            pp = pres["payload"]
            # iss/aud chain alignment: proof audience == outer delegator
            if pp.get("aud") != delegator:
                chain_ok = False
                errors.append("chain: proof.aud must equal outer delegator")
            # time nesting: proof window >= outer window
            if pp.get("nbf") is not None and nbf is not None and pp["nbf"] > nbf:
                chain_ok = False
                errors.append("chain: proof starts after outer token")
            if pp.get("exp") is not None and (exp is None or pp["exp"] < exp):
                chain_ok = False
                errors.append("chain: proof expires before outer token")
            # attenuation: outer cap must be narrower-or-equal to proof cap
            if not cap_is_narrower(payload.get("cap", {}), pp.get("cap", {})):
                chain_ok = False
                errors.append("chain: capability escalation (attenuation violated)")
        checks["chain"] = chain_ok
    else:
        checks["chain"] = True

    valid = all(v for k, v in checks.items() if k != "audience" or expected_audience is not None) and not errors
    return {"valid": bool(valid), "checks": checks, "errors": errors,
            "payload": payload, "delegator": delegator, "audience": payload.get("aud")}


# --- The delegation record --------------------------------------------------
# An active agent_delegations row parent -> child is what
# POST /credentials/verify-chain reads as "the parent delegated to the child".
# POST /credentials/issue writes it for the child, so it needs something only
# the parent can obtain: a token minted with the parent's key, for this child,
# that names the record. A token for any other purpose is no consent to it.
# Guard: docs/invariants/c-delegation-row-needs-parent-proof.yaml.
RECORD_RESOURCE = "moltrust:delegation"
RECORD_ABILITY = "delegation/record"
RECORD_HINT = (
    "The parent mints the token with its own key: POST /delegation/create with "
    f"audience_did = subject_did and the capability {RECORD_ABILITY} on {RECORD_RESOURCE}, "
    "without caveats ([{}]). Send it as delegation_proof.")


@dataclass(frozen=True)
class ProvenDelegation:
    """A delegation parent -> child the parent has signed. Built by prove_parent only."""
    parent_did: str
    child_did: str
    hop_depth: int


class DelegationRefused(Exception):
    """The request names a parent it does not prove. Nothing was signed or stored."""

    def __init__(self, status: int, error: str, detail: str):
        super().__init__(detail)
        self.status, self.error, self.detail = status, error, detail


class DelegationNotRecorded(Exception):
    """The row could not be written; the transaction around it was rolled back."""


def _hops(payload: dict) -> int:
    return 1 + max((_hops(_decode_token(p)[1]) for p in payload.get("prf") or []), default=0)


def prove_parent(chain: list[str], subject_did: str, proof: str | None) -> ProvenDelegation | None:
    """The proven delegation behind `chain`, or None when it names no parent.

    The parent is the DID before the subject. Raises DelegationRefused when the
    chain does not end at the subject, or the parent's proof is missing or does
    not hold. Hops further up are not recorded; hop_depth counts the proofs.
    """
    if len(chain) < 2:
        if proof is not None:
            raise DelegationRefused(400, "delegation_chain_missing",
                                    "delegation_proof needs a delegation_chain that names the parent")
        return None
    if chain[-1] != subject_did:
        raise DelegationRefused(400, "delegation_chain_subject_mismatch",
                                "delegation_chain has to end at subject_did")
    parent = chain[-2]

    def refusal(why: str) -> DelegationRefused:
        return DelegationRefused(403, "delegation_not_proven", why)

    if proof is None:
        raise refusal("delegation_chain names a parent, but the request carries no proof that "
                      "the parent delegated to subject_did")
    # Signature first: verify_ucan reads the fields of a payload whatever its
    # signature says, and only what mint_ucan built is sure to have their types.
    try:
        _header, _payload, sig, signing_input = _decode_token(proof)
    except (ValueError, RecursionError):
        raise refusal("delegation_proof is not a token of this registry") from None
    if not _verify_sig(signing_input, sig):
        raise refusal("delegation_proof is not signed by this registry")
    result = verify_ucan(proof, expected_audience=subject_did)
    if not result["valid"]:
        raise refusal("delegation_proof is not valid: " + "; ".join(result["errors"])[:300])
    if result["delegator"] != parent:
        raise refusal("delegation_proof was not issued by the parent in delegation_chain")
    abilities = result["payload"]["cap"].get(RECORD_RESOURCE)
    # Unconditional only: a caveat is a condition nobody here can check.
    if not isinstance(abilities, dict) or abilities.get(RECORD_ABILITY) != [{}]:
        raise refusal(f"delegation_proof does not carry the capability {RECORD_ABILITY} "
                      f"on {RECORD_RESOURCE}")
    return ProvenDelegation(parent, subject_did, _hops(result["payload"]))
