"""W3C Data Integrity proofs, cryptosuite eddsa-jcs-2022 (VC-DI-EDDSA 3.3).

The one proof format of everything this registry signs with the issuer key and
hands to a stranger: credentials (app/crypto/hybrid.py, dual_sign) and status
lists (app/status_list.py). Any W3C library that knows the suite can check it.

Until ops FIX-NACHWEIS-FORMAT-1223 a credential carried `Ed25519Signature2020`,
a suite that canonicalizes with RDF, over JCS bytes and with a hex signature,
and no standard verifier accepted it. hybrid.verify_proof still checks those.

Signed are SHA-256 over the JCS form of the proof options followed by SHA-256
over the JCS form of the document without its proof.

A signature has one accepted spelling, the one it was issued in (ops
DEFEKT-API-1222): multibase base58btc of 64 bytes. Revocation and the leak
canary look up the text of `proofValue`, so a second spelling that verifies
would be a revoked credential nobody finds.

Test vector by a third party: tests/vectors/eddsa_jcs_2022_vector.json.
"""
from __future__ import annotations

import hashlib

from app.foreign_proof.common import b58decode, b58encode
from app.safe_integers import require_safe_integers

PROOF_TYPE = "DataIntegrityProof"
CRYPTOSUITE = "eddsa-jcs-2022"

#: "z" and base58btc of 64 bytes: at most 88 characters. Longer input is
#: refused unread; decoding base58 takes quadratic time.
MAX_PROOFVALUE_LEN = 1 + 88


def is_eddsa_jcs_2022(proof) -> bool:
    return (isinstance(proof, dict) and proof.get("type") == PROOF_TYPE
            and proof.get("cryptosuite") == CRYPTOSUITE)


def _jcs(document: dict) -> bytes:
    import jcs
    require_safe_integers(document)
    return jcs.canonicalize(document)


def _payload(document: dict, proof: dict) -> bytes:
    options = {k: v for k, v in proof.items() if k != "proofValue"}
    unsecured = {k: v for k, v in document.items() if k != "proof"}
    return hashlib.sha256(_jcs(options)).digest() + hashlib.sha256(_jcs(unsecured)).digest()


def eddsa_jcs_2022_proof(document: dict, signing_key, *, created: str,
                         verification_method: str) -> dict:
    """The proof for `document`. `signing_key` is a nacl.signing.SigningKey.

    `created` is left out if empty; the standard makes it optional.
    """
    proof = {"type": PROOF_TYPE, "cryptosuite": CRYPTOSUITE}
    if created:
        proof["created"] = created
    proof["verificationMethod"] = verification_method
    proof["proofPurpose"] = "assertionMethod"
    # The reference implementation writes the document's @context into the
    # proof, and its verifier expects it there.
    proof["@context"] = document["@context"]
    signature = signing_key.sign(_payload(document, proof)).signature
    proof["proofValue"] = "z" + b58encode(signature)
    return proof


def signature_bytes(proof_value) -> bytes:
    """The 64 bytes behind `proofValue`, or ValueError with the reason."""
    if not isinstance(proof_value, str) or not proof_value:
        raise ValueError("missing or non-string proofValue")
    if len(proof_value) > MAX_PROOFVALUE_LEN:
        raise ValueError(f"proofValue too long ({len(proof_value)} characters; "
                         f"max {MAX_PROOFVALUE_LEN})")
    try:
        raw = b58decode(proof_value[1:]) if proof_value[0] == "z" else b""
    except ValueError:
        raw = b""
    if len(raw) != 64 or "z" + b58encode(raw) != proof_value:
        raise ValueError("proofValue is not 64 bytes in multibase base58btc (z...), "
                         "the form the credential was issued in")
    return raw


def problem(document: dict, proof: dict, verify_key, key_ids) -> str | None:
    """Why the eddsa-jcs-2022 `proof` on `document` does not hold, or None.

    `verify_key` is a nacl.signing.VerifyKey, `key_ids` the verification
    methods it stands for. Compared by equality: a prefix match would take
    #key-ed25519-attacker for #key-ed25519.
    """
    vm = proof.get("verificationMethod")
    if not isinstance(vm, str) or vm not in key_ids:
        return f"Ed25519 proof verificationMethod does not match an issuer Ed25519 key: {vm}"
    if proof.get("proofPurpose") != "assertionMethod":
        return "proofPurpose is not assertionMethod"
    if "@context" not in document or proof.get("@context") != document["@context"]:
        return "the proof covers another @context than the credential names"
    try:
        signature = signature_bytes(proof.get("proofValue"))
        payload = _payload(document, proof)
    except ValueError as e:
        return str(e)
    try:
        verify_key.verify(payload, signature)
    except Exception:  # noqa: BLE001 - nacl raises BadSignatureError; anything else is no pass either
        return "Ed25519 signature does not verify"
    return None
