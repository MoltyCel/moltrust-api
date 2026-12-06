"""The issuer DID document of did:web:api.moltrust.ch.

Moved out of app/main.py in ops PQC-LIVE-W2 so that the credential verifier
(app/credentials.py) reads the ML-DSA key from the same document the issuer
publishes at /.well-known/did.json, instead of from its own environment.
"""
from app.crypto import dilithium

_DID_BASE = "did:web:api.moltrust.ch"


def build_issuer_did_document() -> dict:
    """Build the issuer DID document, adding the ML-DSA-65 key if configured.

    Describes the platform issuer (api.moltrust.ch); served at
    /.well-known/did.json (app/main.py, which also has the per-agent
    _build_did_document(row)). The ML-DSA key is published as soon as its
    public half is configured; the private half is a signing matter only.
    """

    contexts = [
        "https://www.w3.org/ns/did/v1",
        "https://w3id.org/security/suites/ed25519-2020/v1",
    ]
    # Primary Ed25519 key (new canonical id) + legacy #key-1 alias for
    # verifiers that still resolve the old id.
    verification_methods = [
        {
            "id": f"{_DID_BASE}#key-ed25519",
            "type": "Ed25519VerificationKey2020",
            "controller": _DID_BASE,
            "publicKeyMultibase": "z6MktwcfvxeKmXstWpyEr9wJkJE2xzzkpBkdCSghdvCzrqDC",
        },
        {
            "id": f"{_DID_BASE}#key-1",
            "type": "Ed25519VerificationKey2020",
            "controller": _DID_BASE,
            "publicKeyMultibase": "z6MktwcfvxeKmXstWpyEr9wJkJE2xzzkpBkdCSghdvCzrqDC",
        },
    ]
    auth_methods = [f"{_DID_BASE}#key-ed25519", f"{_DID_BASE}#key-1"]
    assertion_methods = [f"{_DID_BASE}#key-ed25519", f"{_DID_BASE}#key-1"]

    dil_pk = dilithium.public_key_hex_from_env()
    if dil_pk:
        # No @context entry for the ML-DSA key: the URL used here until
        # 06.12.2026 (w3id.org/security/suites/dilithium-2026/v1) answers 404,
        # and a JSON-LD processor that fetches contexts would fail on the
        # whole document. A context URL is published before it is used.
        verification_methods.append({
            "id": f"{_DID_BASE}#key-dilithium",
            "type": "DilithiumVerificationKey2026",
            "controller": _DID_BASE,
            "publicKeyHex": dil_pk,
        })
        auth_methods.append(f"{_DID_BASE}#key-dilithium")
        assertion_methods.append(f"{_DID_BASE}#key-dilithium")

    return {
        "@context": contexts,
        "id": _DID_BASE,
        "controller": _DID_BASE,
        "verificationMethod": verification_methods,
        "authentication": auth_methods,
        "assertionMethod": assertion_methods,
        "service": [
            {
                "id": f"{_DID_BASE}#trust-api",
                "type": "TrustLayer",
                "serviceEndpoint": "https://api.moltrust.ch",
            },
            {
                "id": f"{_DID_BASE}#identity",
                "type": "AgentIdentity",
                "serviceEndpoint": "https://api.moltrust.ch/identity",
            },
            {
                "id": f"{_DID_BASE}#reputation",
                "type": "ReputationService",
                # Map form (DID Core §5.4), fixed URIs only. The bare
                # /reputation it named until 16.10.2026 is no route and drew
                # an hourly 404 from our own artefact check (ops AR-404-1);
                # /reputation/query/{did} is a template, not a URI.
                "serviceEndpoint": {
                    "rate": "https://api.moltrust.ch/reputation/rate",
                    "batchSync": "https://api.moltrust.ch/reputation/batch-sync",
                },
            },
        ],
    }
