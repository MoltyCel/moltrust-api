"""
Hybrid (dual) signature module for MolTrust.

Issues credentials Ed25519-only by default. A credential carries a second,
ML-DSA-65 (Dilithium3) proof only when the caller asks for it with
`hybrid=True` (ops PQC-LIVE-W2, decision "Weg 2", Lars 06.12.2026). Without
that request it carries one W3C `eddsa-jcs-2022` proof, whether or not ML-DSA
keys are configured (ops FIX-NACHWEIS-FORMAT-1223; app/crypto/data_integrity.py).
Until then the single proof was labelled `Ed25519Signature2020`, and no
standard verifier accepted it; those credentials keep verifying here. With the
request and no way to sign the ML-DSA leg, dual_sign raises HybridUnavailable
and the route answers 503; it never hands out an Ed25519-only credential
instead.

Verifiers take the ML-DSA public key from the issuer's DID document
(`#key-dilithium`, publicKeyHex), passed in as `issuer_did_document`, never
from their own environment. A process that holds no ML-DSA private key can
therefore verify a hybrid credential (audit K2, configuration B).

A hybrid credential keeps the older format, because no W3C cryptosuite binds an
ML-DSA signature to an Ed25519 one. For it, and for every credential issued in
that format, verification enforces the composite-signature contract the review
required (IETF composite-sigs, BSI TR-02102-1):

  * The signed payload is the credential body PLUS the proof skeleton —
    i.e. every proof dict with its `proofValue` stripped. Binding the proof
    structure into the signed bytes means an attacker CANNOT strip a leg
    after the fact: removing the Dilithium proof changes the skeleton, which
    invalidates the Ed25519 signature too. This is the fix for the review's
    downgrade/stripping blocker.
  * Every proof in the credential MUST be present and MUST verify. There is
    no OR-downgrade path: a credential from a PQC-enabled issuer that is
    missing its Dilithium leg is invalid, because the surviving Ed25519
    signature was made over a skeleton that included the Dilithium proof.
  * PQC POLICY: under Weg 2 an Ed25519-only credential is the normal case,
    also from an issuer that publishes an ML-DSA key. Stripping the ML-DSA leg
    from a hybrid credential is still caught by the skeleton binding above.
    Only an operator who sets PQC_ENFORCE rejects Ed25519-only JCS
    credentials from an issuer whose DID document lists an ML-DSA key.

Threat model:
  - Phase-1 migration: legacy Ed25519-only credentials (sort_keys, no JCS)
    remain valid until the dataset is fully rotated. These are NOT subject
    to the dual-signature policy.
  - Strict policy (PQC_ENFORCE only): any JCS credential from an issuer
    with a published ML-DSA key must be dual-signed.

Canonicalization is RFC 8785 JCS. If the `jcs` library is not importable at
sign time we FAIL CLOSED (raise) rather than emit a proof whose
`canonicalizationAlgorithm` says "JCS" but was actually produced with
`json.dumps(sort_keys=True)` — that mismatch was flagged as a DoS /
false-negative vector in the review.

Legacy credentials (single Ed25519 proof, no canonicalizationAlgorithm, or
canonicalizationAlgorithm other than JCS) still verify with the original
`json.dumps(sort_keys=True)` path so already-issued VCs remain valid. Those
legacy credentials sign the body WITHOUT the proof field (the original
behaviour) and carry no skeleton, so they are not protected against leg
stripping — but they only ever had one leg, so there was nothing to strip.
"""
import copy
import json
import logging
import os

from app.crypto import data_integrity, dilithium
from app.crypto.proof_utils import (
    ED25519_PROOF_TYPE,
    DILITHIUM_PROOF_TYPE,
    get_proofs,
    has_dual_signature,
)
from app.error_log import reference
from app.safe_integers import require_safe_integers

logger = logging.getLogger("moltrust.crypto.hybrid")


def _pqc_enforce() -> bool:
    """Hard-enforce the dual-signature PQC policy (reject) when truthy;
    otherwise the policy is advisory: it is checked and surfaced, but a
    missing Dilithium leg does not fail verification. Default OFF. Central
    switch, evaluated at verify time (no restart needed to flip).
    """
    return os.environ.get("PQC_ENFORCE", "").strip().lower() in (
        "1", "true", "yes", "on")

ISSUER_DID = "did:web:api.moltrust.ch"

# Allowed verificationMethod ids per proof type. Exact equality only —
# startswith is too permissive (e.g. #key-ed25519-attacker would match).
ED25519_KEY_IDS = {
    f"{ISSUER_DID}#key-ed25519",
    f"{ISSUER_DID}#key-1",
}
DILITHIUM_KEY_IDS = {
    f"{ISSUER_DID}#key-dilithium",
}

#: verificationMethod type under which the issuer DID document publishes the
#: ML-DSA-65 key (app/crypto/issuer_did.py).
DILITHIUM_VM_TYPE = "DilithiumVerificationKey2026"


class HybridUnavailable(RuntimeError):
    """A hybrid proof was requested and cannot be produced. `reason` is safe
    to return to the caller (it names what is missing, no key material)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def require_hybrid_available() -> None:
    """Raise HybridUnavailable unless a hybrid proof can be signed now.

    Routes call this before any side effect (database row, charge), so a
    refused hybrid request leaves nothing behind.
    """
    reason = dilithium.signing_unavailable_reason()
    if reason:
        raise HybridUnavailable(reason)


def ml_dsa_public_key_from_did_document(did_document, verification_method: str) -> bytes | None:
    """The ML-DSA-65 public key the issuer DID document publishes under
    `verification_method`, or None if it publishes none (or a malformed one).

    Accepts the absolute id and the document-relative form ("#key-dilithium").
    The method must also be listed under assertionMethod, the purpose every
    credential proof declares.
    """
    if not isinstance(did_document, dict) or not isinstance(verification_method, str):
        return None
    doc_id = did_document.get("id")
    if not isinstance(doc_id, str) or not verification_method.startswith(doc_id + "#"):
        return None
    fragment = verification_method[len(doc_id):]

    def _same(ref) -> bool:
        return isinstance(ref, str) and ref in (verification_method, fragment)

    assertion = did_document.get("assertionMethod") or []
    if not isinstance(assertion, list) or not any(
            _same(a) or (isinstance(a, dict) and _same(a.get("id"))) for a in assertion):
        return None
    methods = did_document.get("verificationMethod") or []
    if not isinstance(methods, list):
        return None
    for vm in methods:
        if not isinstance(vm, dict) or not _same(vm.get("id")):
            continue
        if vm.get("type") != DILITHIUM_VM_TYPE:
            return None
        pk_hex = vm.get("publicKeyHex")
        if not isinstance(pk_hex, str):
            return None
        try:
            raw = bytes.fromhex(pk_hex)
        except ValueError:
            return None
        return raw if len(raw) == dilithium.PUBLIC_KEY_BYTES else None
    return None


def issuer_publishes_ml_dsa_key(did_document) -> bool:
    return any(ml_dsa_public_key_from_did_document(did_document, vm) is not None
               for vm in DILITHIUM_KEY_IDS)

# Maximum hex length we will accept for a proofValue. Ed25519 sig = 64 bytes
# (128 hex chars); ML-DSA-65 sig = 3309 bytes (6618 hex chars). Allow a
# generous margin for future algorithms, but cap to prevent memory-DoS from
# a multi-megabyte hex string.
_MAX_PROOFVALUE_HEX_LEN = 20000


# Marker used in the proof skeleton (the placeholder for the real proofValue)
# while signing. The actual signatures are computed over the canonical bytes
# of the credential with proofValue set to this sentinel, then replaced.
_PROOF_VALUE_SENTINEL = ""


def _canonicalize(payload: dict, algorithm: str) -> bytes:
    """Canonicalize `payload` per `algorithm`. Fail closed for JCS without jcs.

    `algorithm` is the value that will be written into the proof's
    `canonicalizationAlgorithm` field. We refuse to emit a JCS-labelled
    proof unless JCS actually ran.
    """
    if algorithm == "JCS":
        try:
            import jcs
        except ImportError as e:
            raise RuntimeError(
                "canonicalizationAlgorithm=JCS but the jcs library is not "
                "installed; refusing to emit a mismatched proof"
            ) from e
        # jcs rounds integers beyond +-(2**53-1) through a double; refuse them
        # rather than sign or verify a neighbour value (app/safe_integers.py).
        require_safe_integers(payload)
        return jcs.canonicalize(payload)

    # Legacy path — used only for verifying old credentials.
    if algorithm in (None, "", "JSON-SORT-KEYS"):
        return json.dumps(payload, sort_keys=True).encode()

    raise ValueError(f"Unsupported canonicalizationAlgorithm: {algorithm!r}")


def _proof_algorithm(proof: dict) -> str:
    """Return the canonicalization algorithm declared by a proof.

    Legacy Ed25519 proofs have no `canonicalizationAlgorithm` field; treat
    that as the original sort_keys behaviour so they still verify.
    """
    return proof.get("canonicalizationAlgorithm") or "JSON-SORT-KEYS"


def _has_skeleton(proofs: list[dict]) -> bool:
    """True iff these proofs were produced with the skeleton-binding scheme.

    New (JCS) proofs bind the proof skeleton into the signed payload; legacy
    (sort_keys, no canonicalizationAlgorithm) proofs do not. We detect the
    difference by the presence of `canonicalizationAlgorithm == "JCS"`.
    """
    return any(_proof_algorithm(p) == "JCS" for p in proofs)


def _build_skeleton(credential: dict, proofs: list[dict]) -> dict:
    """Return a credential copy with `proof` = proofs minus their proofValue.

    This is the structure both legs sign. Stripping proofValue (not the whole
    proof) means the signature binds the proof *metadata* (type,
    verificationMethod, created, canonicalizationAlgorithm) without the
    signature having to sign itself. An attacker who removes or alters a
    proof changes this skeleton and invalidates every remaining signature.
    """
    skeleton_proofs = []
    for p in proofs:
        sp = {k: v for k, v in p.items() if k != "proofValue"}
        sp["proofValue"] = _PROOF_VALUE_SENTINEL
        skeleton_proofs.append(sp)
    skeleton = copy.deepcopy(credential)
    skeleton["proof"] = skeleton_proofs if len(skeleton_proofs) != 1 else skeleton_proofs[0]
    return skeleton


def _signed_payload(credential: dict, proof: dict, all_proofs: list[dict]) -> bytes:
    """Compute the bytes a given proof's signature must cover.

    - JCS (new) proofs: the canonicalized credential WITH the proof skeleton
      (all proofs present, proofValue blanked). This binds every leg into
      every signature.
    - Legacy (sort_keys) proofs: the canonicalized credential WITHOUT the
      proof field — the original behaviour, so already-issued VCs verify.
    """
    algo = _proof_algorithm(proof)
    if algo == "JCS":
        skeleton = _build_skeleton(credential, all_proofs)
        return _canonicalize(skeleton, "JCS")
    # Legacy: body only, no proof field.
    body = {k: v for k, v in credential.items() if k != "proof"}
    return _canonicalize(body, algo)


def dual_sign(credential: dict, ed25519_key, *, hybrid: bool = False) -> dict:
    """Sign a credential with Ed25519 and, only if asked, also ML-DSA-65.

    Without `hybrid` the credential gets one W3C eddsa-jcs-2022 proof.

    With it, both legs sign the credential body PLUS the proof skeleton (the
    proofs with proofValue blanked), so the proof structure is bound into every
    signature. Stripping a leg after issuance breaks the remaining signatures.

    Args:
        credential: the VC dict without a `proof` field.
        ed25519_key: a nacl.signing.SigningKey.
        hybrid: True only when the caller explicitly requested a hybrid
            proof. False (default) gives the Ed25519-only credential,
            regardless of any configured ML-DSA key.

    Returns:
        The credential with `proof` set to a single proof dict (Ed25519-only)
        or a list of two proof dicts (Ed25519 + Dilithium).

    Raises:
        HybridUnavailable if hybrid=True and the ML-DSA leg cannot be signed.
        RuntimeError if JCS is required but the jcs library is missing.
    """
    now_str = (
        credential.get("validFrom")
        or credential.get("issuanceDate")
        or ""
    )

    if not hybrid:
        # `created` is validFrom, not the signing time: the leaf of the Base
        # anchor is taken over it (scripts/verify_anchor.py, confirm-anchor.js).
        credential["proof"] = data_integrity.eddsa_jcs_2022_proof(
            credential, ed25519_key, created=now_str,
            verification_method=f"{ISSUER_DID}#key-ed25519")
        return credential

    # Build the proof metadata first (no proofValue yet).
    ed_meta = {
        "type": ED25519_PROOF_TYPE,
        "created": now_str,
        "verificationMethod": f"{ISSUER_DID}#key-ed25519",
        "proofPurpose": "assertionMethod",
        "canonicalizationAlgorithm": "JCS",
    }
    dil_meta = {
        "type": DILITHIUM_PROOF_TYPE,
        "created": now_str,
        "verificationMethod": f"{ISSUER_DID}#key-dilithium",
        "proofPurpose": "assertionMethod",
        "canonicalizationAlgorithm": "JCS",
    }

    require_hybrid_available()

    # The skeleton both legs will sign: all intended proofs, proofValue blank.
    skeleton = _build_skeleton(credential, [ed_meta, dil_meta])
    payload = _canonicalize(skeleton, "JCS")

    # Ed25519 leg.
    ed_signed = ed25519_key.sign(payload)
    ed_meta["proofValue"] = ed_signed.signature.hex()

    # Dilithium leg — signs the SAME payload (same skeleton) as Ed25519.
    dil_sig_bytes = dilithium.sign(payload)
    if dil_sig_bytes is None:
        # Requested but signing failed: never fall back to a single-proof
        # credential. The caller asked for hybrid and gets 503 with a reason.
        raise HybridUnavailable("ML-DSA signing failed on the issuer")
    dil_meta["proofValue"] = dil_sig_bytes.hex()

    credential["proof"] = [ed_meta, dil_meta]
    logger.info("Credential dual-signed (Ed25519 + ML-DSA-65)")
    return credential


def verify_proof(credential: dict, ed25519_verify_key, issuer_did_document: dict | None = None) -> dict:
    """Verify a credential's proof(s) with composite-signature semantics.

    An eddsa-jcs-2022 proof is checked by the W3C standard and has to be the
    only proof: this issuer never puts another one beside it.

    Contract for the older format (fixes the review's downgrade/stripping blocker):

      * For JCS (new) credentials, each proof signs the credential body PLUS
        the proof skeleton (all proofs present, proofValue blanked). If a
        leg is missing, the skeleton the issuer signed differs from the
        skeleton the verifier reconstructs, so EVERY remaining signature
        fails. An attacker cannot strip a leg and keep a valid Ed25519.
      * Every proof present MUST verify (AND-logic). One bad leg fails the
        whole credential.
      * Legacy (sort_keys, no skeleton) credentials verify over the body
        only, preserving backward compatibility.

    The ML-DSA leg is checked against the key that `issuer_did_document`
    publishes for the proof's verificationMethod. Without a document, or
    without that key in it, the leg fails. Without a working ML-DSA backend on
    this verifier the leg cannot be checked at all: it fails with
    `"unavailable": True` on the check, and `results["unavailable"]` carries
    the reason, so a route can answer 503 instead of calling a credential
    forged that it could not examine.

    Input validation: malformed credentials (non-dict, missing proof, wrong
    types) are returned as {"valid": False, "error": ...} rather than raising,
    so a malformed input cannot trigger a 500-error DoS.

    Returns: {"valid": bool, "checks": [{"type","valid"[,"error"]}], "error"?,
              "unavailable"?}
    """
    # --- Input validation ---
    if not isinstance(credential, dict):
        return {"valid": False, "error": "credential is not a dict"}

    proofs = get_proofs(credential)
    if not proofs:
        return {"valid": False, "error": "No proof found"}

    results = {"valid": True, "checks": []}

    # --- PQC dual-signature policy (Weg 2) ---
    # Ed25519-only is the default proof, also from an issuer that publishes an
    # ML-DSA key, so an Ed25519-only credential is not flagged. A stripped
    # hybrid credential fails anyway: its Ed25519 leg was signed over a
    # two-proof skeleton. PQC_ENFORCE remains as an explicit operator choice.
    standard = any(p.get("type") == data_integrity.PROOF_TYPE for p in proofs)
    if (standard or _has_skeleton(proofs)) and issuer_publishes_ml_dsa_key(issuer_did_document):
        if has_dual_signature(credential):
            results["pqc_policy"] = "satisfied"
        elif _pqc_enforce():
            return {
                "valid": False,
                "error": "PQC policy violation (PQC_ENFORCE): JCS credential from an "
                         "issuer with a published ML-DSA key must carry a dual "
                         "signature (Ed25519 + Dilithium), but only an Ed25519 "
                         "proof is present",
                "pqc_policy": "rejected",
            }

    if standard:
        presented = credential["proof"]
        if isinstance(presented, list) and len(presented) != 1:
            error = "a DataIntegrityProof has to be the only proof"
        elif not data_integrity.is_eddsa_jcs_2022(proofs[0]):
            error = f"Unknown cryptosuite: {proofs[0].get('cryptosuite')!r}"
        else:
            try:
                error = data_integrity.problem(credential, proofs[0], ed25519_verify_key,
                                               ED25519_KEY_IDS)
            except Exception as e:
                error = f"signed payload could not be rebuilt. {reference('proof verification', e)}"
        check = {"type": "Ed25519", "cryptosuite": data_integrity.CRYPTOSUITE, "valid": error is None}
        if error is not None:
            check["error"] = results["error"] = error
            results["valid"] = False
        results["checks"].append(check)
        return results

    for p in proofs:
        if not isinstance(p, dict):
            results["checks"].append({
                "type": str(type(p).__name__),
                "valid": False,
                "error": "proof entry is not a dict",
            })
            results["valid"] = False
            continue

        ptype = p.get("type", "")
        ptype_str = ptype if isinstance(ptype, str) else ""

        # Cross-check verificationMethod against the key being used to verify.
        # Defense-in-depth: a valid signature over a valid body is not enough
        # if the proof claims to be from a key we are not using.
        vm = p.get("verificationMethod", "")
        if not isinstance(vm, str) or not vm:
            results["checks"].append({
                "type": ptype_str, "valid": False,
                "error": "missing or invalid verificationMethod",
            })
            results["valid"] = False
            continue

        # Re-derive the signed payload. JCS proofs require the jcs library;
        # legacy proofs fall back to sort_keys. A JCS-labelled proof with no
        # jcs library is a hard fail (the issuer could not have produced it).
        try:
            payload = _signed_payload(credential, p, proofs)
        except ValueError as e:
            # The credential as presented: algorithm unknown, number outside the
            # safe range, not serialisable. The words are ours or those of jcs.
            results["checks"].append({"type": ptype_str, "valid": False, "error": str(e)})
            results["valid"] = False
            continue
        except Exception as e:
            results["checks"].append({
                "type": ptype_str, "valid": False,
                "error": f"signed payload could not be rebuilt. {reference('proof verification', e)}",
            })
            results["valid"] = False
            continue

        # Validate proofValue is a hex string of reasonable length.
        pv = p.get("proofValue", "")
        if not isinstance(pv, str) or not pv:
            results["checks"].append({
                "type": ptype_str, "valid": False,
                "error": "missing or non-string proofValue",
            })
            results["valid"] = False
            continue
        if len(pv) > _MAX_PROOFVALUE_HEX_LEN:
            results["checks"].append({
                "type": ptype_str, "valid": False,
                "error": f"proofValue too long ({len(pv)} hex chars; max "
                         f"{_MAX_PROOFVALUE_HEX_LEN})",
            })
            results["valid"] = False
            continue
        try:
            signature = bytes.fromhex(pv)
        except ValueError:
            results["checks"].append({
                "type": ptype_str, "valid": False,
                "error": "proofValue is not valid hex",
            })
            results["valid"] = False
            continue

        # Exact-match dispatch (not substring) to prevent type confusion.
        # "EvilEd25519NotReally" must NOT be treated as Ed25519.
        #
        # verificationMethod is also checked by exact equality against the
        # allowed key ids. startswith would let an attacker append a suffix
        # such as #key-ed25519-attacker and still pass this defense-in-depth
        # check (they still cannot forge a signature without the key, but we
        # keep the type field trustworthy).
        if ptype_str == ED25519_PROOF_TYPE:
            if vm not in ED25519_KEY_IDS:
                results["checks"].append({
                    "type": "Ed25519", "valid": False,
                    "error": f"Ed25519 proof verificationMethod does not "
                             f"match an issuer Ed25519 key: {vm}",
                })
                results["valid"] = False
                continue
            try:
                ed25519_verify_key.verify(payload, signature)
                results["checks"].append({"type": "Ed25519", "valid": True})
            except Exception:
                results["checks"].append({"type": "Ed25519", "valid": False,
                                          "error": "Ed25519 signature does not verify"})
                results["valid"] = False

        elif ptype_str == DILITHIUM_PROOF_TYPE:
            if vm not in DILITHIUM_KEY_IDS:
                results["checks"].append({
                    "type": "Dilithium", "valid": False,
                    "error": f"Dilithium proof verificationMethod does not "
                             f"match the issuer Dilithium key: {vm}",
                })
                results["valid"] = False
                continue
            # The key comes from the issuer DID document, never from this
            # process's environment (audit K2, finding B).
            public_key = ml_dsa_public_key_from_did_document(issuer_did_document, vm)
            if issuer_did_document is None:
                results["checks"].append({
                    "type": "Dilithium", "valid": False,
                    "error": "issuer DID document not supplied; the ML-DSA key is "
                             "read from it only",
                })
                results["valid"] = False
            elif public_key is None:
                results["checks"].append({
                    "type": "Dilithium", "valid": False,
                    "error": f"issuer DID document publishes no ML-DSA-65 key for {vm}",
                })
                results["valid"] = False
            elif not dilithium.backend_available():
                reason = ("ML-DSA verification unavailable: native liboqs is not "
                          "installed on this verifier")
                results["checks"].append({
                    "type": "Dilithium", "valid": False, "unavailable": True,
                    "error": reason,
                })
                results["valid"] = False
                results["unavailable"] = reason
            else:
                ok = dilithium.verify(payload, signature, public_key)
                results["checks"].append({"type": "Dilithium", "valid": ok})
                if not ok:
                    results["valid"] = False
        else:
            results["checks"].append({
                "type": ptype_str, "valid": False,
                "error": f"Unknown proof type: {ptype_str!r}",
            })
            results["valid"] = False

    if not results["valid"]:
        errors = [c.get("error", "check failed")
                  for c in results["checks"] if not c.get("valid")]
        results["error"] = "; ".join(errors)

    return results