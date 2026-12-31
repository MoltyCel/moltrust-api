"""MolTrust Verifiable Credentials - W3C VC Data Model v2.0

Issuance: emits W3C VC Data Model v2 only (validFrom/validUntil, v2 @context).
Verification: dual-accept — recognises v2 (validFrom/validUntil) AND legacy
v1 (issuanceDate/expirationDate) so previously-issued credentials still
verify until the dataset is fully rotated.

Signing: one W3C Data Integrity proof, cryptosuite eddsa-jcs-2022, which any
library that knows the suite verifies (ops FIX-NACHWEIS-FORMAT-1223). A dual
signature (Ed25519 + ML-DSA-65/Dilithium3) only when the caller asks for it
(`hybrid=True`, ops PQC-LIVE-W2, decision "Weg 2", Lars 06.12.2026); it keeps
the older proof format. JCS (RFC 8785) canonicalization.
See app/crypto/hybrid.py for the composite-signature verification contract.
"""
import os, json, datetime, hashlib, re
from nacl.signing import SigningKey
from app.crypto.kms_signer import get_decrypted_signing_key_hex
from app.crypto.hybrid import dual_sign, verify_proof
from app.crypto.data_integrity import PROOF_TYPE as DATA_INTEGRITY_PROOF
from app.crypto.issuer_did import build_issuer_did_document
from app.error_log import reference
from app.jsonld_contexts import TRUST_V2_URL

ISSUER_DID = "did:web:api.moltrust.ch"

#: The one accepted spelling of a proofValue in the older proof format: what
#: signature.hex() writes. For eddsa-jcs-2022: app/crypto/data_integrity.py.
_LOWER_HEX = re.compile(r"(?:[0-9a-f]{2})+")

VC_V2_CONTEXT = "https://www.w3.org/ns/credentials/v2"
VC_V1_CONTEXT = "https://www.w3.org/2018/credentials/v1"
#: trust/v1 cannot be read as JSON-LD beside a DataIntegrityProof
#: (app/jsonld_contexts.py). Only a hybrid credential, unchanged, still names it.
MOLTRUST_CONTEXT = TRUST_V2_URL
MOLTRUST_CONTEXT_HYBRID = "https://api.moltrust.ch/contexts/trust/v1"


def get_signing_key():
    hex_key = get_decrypted_signing_key_hex()
    return SigningKey(bytes.fromhex(hex_key))


def vc_valid_from(vc: dict) -> str:
    """Return the issuance instant — `validFrom` (v2), falling back to `issuanceDate` (v1)."""
    return vc.get("validFrom") or vc.get("issuanceDate", "") or ""


def vc_valid_until(vc: dict) -> str:
    """Return the expiry instant — `validUntil` (v2), falling back to `expirationDate` (v1)."""
    return vc.get("validUntil") or vc.get("expirationDate", "") or ""


def issue_credential(subject_did: str, credential_type: str, claims: dict,
                     *, hybrid: bool = False, credential_status: list | None = None) -> dict:
    """Sign a credential. `hybrid=True` only on the caller's explicit request;
    raises app.crypto.hybrid.HybridUnavailable if it cannot be honoured.

    `credential_status` is what app.status_list.reserve returned for this
    subject. Every caller in this repo that hands a credential out passes it
    (scripts/check_status_list.py --static); without it a verifier that does
    not ask us cannot see a revocation."""
    now = datetime.datetime.utcnow()
    credential = {
        "@context": [
            VC_V2_CONTEXT,
            MOLTRUST_CONTEXT_HYBRID if hybrid else MOLTRUST_CONTEXT,
        ],
        "type": ["VerifiableCredential", credential_type],
        "issuer": ISSUER_DID,
        "validFrom": now.isoformat() + "Z",
        "validUntil": (now + datetime.timedelta(days=365)).isoformat() + "Z",
        "credentialSubject": {
            "id": subject_did,
            **claims,
        },
    }
    if credential_status is not None:
        credential["credentialStatus"] = credential_status

    signing_key = get_signing_key()
    credential = dual_sign(credential, signing_key, hybrid=hybrid)
    return credential


#: Credential types an agent may have the registry sign for itself, through
#: POST /credentials/issue or a leak canary (ops CRED-2410, 25.10.2026). Until
#: then any alphanumeric name was signed: on 24.10.2026 three agents registered
#: minutes earlier issued themselves AdminTrustCredential, OperatorCredential
#: and RootCredential under did:web:api.moltrust.ch. A gate attestation lists
#: every type a DID holds, so a gate that requires a type could be met by a
#: credential the agent named itself. Every other type has its own route with
#: its own checks (track record, referral, conformity declaration).
SELF_ISSUABLE_TYPES = frozenset({"AgentTrustCredential"})

#: The admin key may also issue these. agents/auditor.py issues SecurityAudit.
ADMIN_ISSUABLE_TYPES = SELF_ISSUABLE_TYPES | {"SecurityAudit"}


def credential_type_refusal(credential_type: str, *, admin: bool) -> str | None:
    """None if this caller may have `credential_type` signed here, else why not."""
    allowed = ADMIN_ISSUABLE_TYPES if admin else SELF_ISSUABLE_TYPES
    if credential_type in allowed:
        return None
    return (f"credential_type {credential_type!r} cannot be issued through this route; "
            f"allowed: {', '.join(sorted(allowed))}. Other credential types have their "
            "own routes: https://api.moltrust.ch/docs")


#: Fields the answer of POST /credentials/issue carries next to the signed
#: credential, added after signing: `ipfs_cid`/`ipfs_url` by the IPFS publish
#: in issue_and_store_vc, `renew_at` by the renewal middleware. No proof covers
#: them (ops VC-1).
ISSUE_ANSWER_FIELDS = ("renew_at", "ipfs_cid", "ipfs_url")


def signed_part(answer: dict) -> dict:
    """The credential as signed, without the fields the issue answer adds."""
    return {k: v for k, v in answer.items() if k not in ISSUE_ANSWER_FIELDS}


def verify_credential(credential: dict) -> dict:
    """Verify a credential as presented, or as the issue answer handed it out.

    The credential is checked as it stands first. Only if that fails and it
    carries one of ISSUE_ANSWER_FIELDS is it checked once more without them;
    a pass then lists them under `unsigned_fields`, so nobody reads them as
    signed. A credential whose proof covers one of the fields verifies on the
    first check and keeps it signed. Any other added field still fails.
    """
    result = _verify_signed(credential)
    if result["valid"] or not isinstance(credential, dict):
        return {**result, "unsigned_fields": []}
    added = sorted(k for k in ISSUE_ANSWER_FIELDS if k in credential)
    if not added:
        return {**result, "unsigned_fields": []}
    retry = _verify_signed({k: v for k, v in credential.items() if k not in added})
    if not retry["valid"]:
        return {**result, "unsigned_fields": []}
    return {**retry, "unsigned_fields": added}


def _verify_signed(credential: dict) -> dict:
    # Input validation: malformed inputs must not raise (would cause 500).
    if not isinstance(credential, dict):
        return {"valid": False, "error": "credential is not a dict"}

    proof = credential.get("proof")
    if not proof:
        return {"valid": False, "error": "No proof found"}

    # Normalize proof to a list for uniform handling.
    if isinstance(proof, list):
        proofs = proof
    elif isinstance(proof, dict):
        proofs = [proof]
    else:
        return {"valid": False, "error": "proof is not a dict or list"}

    # Every proof's verificationMethod must belong to our issuer.
    for p in proofs:
        if not isinstance(p, dict):
            return {"valid": False, "error": "proof entry is not a dict"}
        vm = p.get("verificationMethod")
        if not isinstance(vm, str) or not vm.startswith(ISSUER_DID):
            return {"valid": False, "error": f"Unknown verification method: {vm!r}"}
        # One spelling per signature (ops DEFEKT-API-1222). bytes.fromhex also
        # reads upper case and whitespace, but revocation and the leak canary
        # look the presented text up in proof_value, which holds the lower-case
        # hex we issued. Anything else would be valid and found by neither. An
        # eddsa-jcs-2022 proof holds base58, checked in data_integrity.py.
        pv = p.get("proofValue")
        if (p.get("type") != DATA_INTEGRITY_PROOF and isinstance(pv, str) and pv
                and not _LOWER_HEX.fullmatch(pv)):
            return {"valid": False, "error": "proofValue is not lower-case hex, "
                                             "the form the credential was issued in"}

    try:
        signing_key = get_signing_key()
        verify_key = signing_key.verify_key

        # The ML-DSA key, if any, from the issuer DID document as published.
        result = verify_proof(credential, verify_key,
                              issuer_did_document=build_issuer_did_document())
        if not result["valid"]:
            # verify_proof may set an explicit error (e.g. PQC policy violation,
            # "No proof found", "credential is not a dict") without a checks
            # array. Prefer that error; fall back to aggregating check errors.
            if result.get("error"):
                error = result["error"]
            else:
                error = "; ".join(
                    c.get("error", "check failed")
                    for c in result.get("checks", []) if not c.get("valid")
                )
            out = {"valid": False, "error": error,
                   "checks": result.get("checks", []),
                   "pqc_policy": result.get("pqc_policy")}
            if result.get("unavailable"):
                out["unavailable"] = result["unavailable"]
            return out

        exp = vc_valid_until(credential)
        if exp:
            # An endorsement writes the offset as +00:00, everything else as Z.
            # Compared as a naive time, every endorsement was refused here
            # (ops DEFEKT-ENDORSEMENT-AUSSTELLER-1224). No offset means UTC.
            exp_dt = datetime.datetime.fromisoformat(exp.replace("Z", "+00:00"))
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=datetime.timezone.utc)
            if datetime.datetime.now(datetime.timezone.utc) > exp_dt:
                return {"valid": False, "error": "Credential expired"}

        return {
            "valid": True,
            "issuer": credential["issuer"],
            "subject": credential["credentialSubject"]["id"],
            "checks": result.get("checks", []),
            "pqc_policy": result.get("pqc_policy"),
        }
    except Exception as e:
        return {"valid": False,
                "error": f"the credential could not be checked. {reference('credential verification', e)}"}
