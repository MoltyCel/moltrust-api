"""AER receipts from the service: POST /enforce/check-with-evidence (job BELEG-ENDPUNKT).

The caller brings mandate, transaction and the evidence as DSSE envelopes that
their sources signed (courier pattern). This module fetches nothing, holds no
state and writes nothing; the route in app/main.py counts an ads verdict
against the key's plan before it gets here. It sets the decision timestamp from its own clock, to
the second, builds the evidence bundle with `build_bundle`, decides with `f_ext`
from the SDK (no third copy of the kernel) and returns a receipt in the shape of
the Coinbase adapter receipts:

    {"record": ..., "bundle": ..., "mandate": ..., "transaction": ...,
     "moltrust_receipt": {format, issuer, trust_list, signature: {alg, kid, sig}}}

`moltrust-verify --input receipt.json --trust-list trust.json` reads it as it is
and ignores `moltrust_receipt`. V1 to V4 need no MolTrust key at all: V2 checks
the evidence signatures against the verifier's trust list, to which the verifier
adds the sources of the caller. The list at GET /enforce/trust-list names only
MolTrust.

Who signs what:

- Evidence items: the source that knows the fact (shop, ERP, block list). The
  service does not authenticate them; it does not know which sources the
  verifier trusts. That is V2 at the verifier.
- The mandate: its issuer, if the caller sends the envelope (`aae_jws`). The service
  verifies it (envelope_proof.py) and says so in `authenticity`; V5 at the verifier
  repeats that. A bare mandate is `not_checked`, in every receipt about one.
- The verdict record: nobody. Its value is V4, everyone recomputes it.
- The issuer proof `moltrust_receipt.signature`: the receipt key, its own key
  (MOLTRUST_RECEIPT_PRIVATE_KEY, kid moltrust-receipt-2026-v1), never the
  registry key. Message: `aae:aer-receipt:v1` 0x00 || JCS(receipt with
  `moltrust_receipt.signature.sig` removed), so `alg` and `kid` are signed too.
  Hex, like `app.leak_canary.sign_event`. It shows that the service issued this
  receipt; it is outside V1 to V4.

No fallback in the permitting direction: without a usable receipt key the
endpoint answers 503 and issues nothing, neither an unsigned receipt nor one
signed by another key.

Key agility (aligned with KEY-AGILITY, PR #1072): the signature block carries
`alg` and `kid`, the trust-list entry carries `algorithm`, and signing and
verifying select by alg. Ed25519 is enabled. ES256 (P-256, raw r||s, SHA-256)
is implemented but not in ENABLED_ALGS; switching it on is a key decision
(human-gated) plus one line here.
"""
from __future__ import annotations

import base64
import datetime
import os
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.enforcement import envelope_proof

RECEIPT_FORMAT = "moltrust-aer-receipt/v1"
ISSUER = "did:web:api.moltrust.ch#enforce"
# The source id under which MolTrust would sign facts the service knows itself
# (for example "DID not revoked" from its own registry). This version signs no
# evidence; the entry keeps the published list in the form moltrust-verify loads.
SOURCE_ID = ISSUER
TRUST_LIST_URL = "https://api.moltrust.ch/enforce/trust-list"
RECEIPT_TAG = b"aae:aer-receipt:v1\x00"
RECEIPT_KID = "moltrust-receipt-2026-v1"
KEY_VAR = "MOLTRUST_RECEIPT_PRIVATE_KEY"
ALG_VAR = "MOLTRUST_RECEIPT_KEY_ALG"

ED25519 = "Ed25519"
ES256 = "ES256"
# signature `alg` -> trust-list `algorithm`
TRUST_LIST_ALGORITHM = {ED25519: "ed25519", ES256: "es256"}
ENABLED_ALGS = frozenset({ED25519})

# Up to 64 evidence items of up to 8 KiB each do not fit the 64 KiB of /enforce/check.
MAX_BODY_BYTES = 262144
REQUEST_KEYS = ("mandate", "transaction", "evidence", "prev_core_digest",
                "aae_jws", "ancestor_jws", "expected_issuer")


class ReceiptKeyUnavailable(RuntimeError):
    """No usable receipt key: the endpoint answers 503 and issues nothing."""


class ReceiptInputError(ValueError):
    """The request cannot become a receipt that verifies: 422."""


def _sdk():
    from app.leak_canary import _sdk as sdk
    return sdk()


def decision_time() -> datetime.datetime:
    """The service clock. Called once per request, at its entry."""
    return datetime.datetime.now(datetime.timezone.utc)


def _ts(dt: datetime.datetime) -> str:
    return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------ signing keys

@dataclass(frozen=True)
class ReceiptSigner:
    alg: str
    kid: str
    public_key: bytes          # Ed25519: 32 raw bytes; ES256: 65-byte SEC1 point
    _sign: Callable[[bytes], bytes]

    def sign(self, message: bytes) -> bytes:
        return self._sign(message)


def _ed25519_signer(raw: bytes) -> ReceiptSigner:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    if len(raw) != 32:
        raise ReceiptKeyUnavailable(f"{KEY_VAR}: expected a 32-byte Ed25519 key, got {len(raw)} bytes")
    key = Ed25519PrivateKey.from_private_bytes(raw)
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return ReceiptSigner(ED25519, RECEIPT_KID, pub, key.sign)


def _es256_signer(raw: bytes) -> ReceiptSigner:
    """Prepared, not enabled. Same key form as app/es256_keys.py in PR #1072:
    a 32-byte P-256 scalar in hex. Signature is raw r||s (64 bytes), as in JWS."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    if len(raw) != 32:
        raise ReceiptKeyUnavailable(f"{KEY_VAR}: expected a 32-byte P-256 scalar, got {len(raw)} bytes")
    try:
        key = ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())
    except ValueError as exc:
        raise ReceiptKeyUnavailable(f"{KEY_VAR} is not a valid P-256 scalar") from exc
    pub = key.public_key().public_bytes(serialization.Encoding.X962,
                                        serialization.PublicFormat.UncompressedPoint)

    def sign(message: bytes) -> bytes:
        r, s = decode_dss_signature(key.sign(message, ec.ECDSA(hashes.SHA256())))
        return r.to_bytes(32, "big") + s.to_bytes(32, "big")

    return ReceiptSigner(ES256, RECEIPT_KID, pub, sign)


_LOADERS: Dict[str, Callable[[bytes], ReceiptSigner]] = {ED25519: _ed25519_signer, ES256: _es256_signer}


def get_signer() -> ReceiptSigner:
    """The receipt key, or ReceiptKeyUnavailable. Reads MOLTRUST_RECEIPT_PRIVATE_KEY
    and nothing else: there is no fallback to MOLTRUST_REGISTRY_PRIVATE_KEY."""
    alg = os.environ.get("MOLTRUST_RECEIPT_KEY_ALG", "").strip() or ED25519
    if alg not in _LOADERS:
        raise ReceiptKeyUnavailable(f"{ALG_VAR}={alg!r} is not a receipt signature algorithm")
    if alg not in ENABLED_ALGS:
        raise ReceiptKeyUnavailable(f"{alg} receipt signing is prepared, not enabled")
    hex_key = os.environ.get("MOLTRUST_RECEIPT_PRIVATE_KEY", "").strip()
    if not hex_key:
        raise ReceiptKeyUnavailable(f"{KEY_VAR} not set")
    try:
        raw = bytes.fromhex(hex_key)
    except ValueError as exc:
        raise ReceiptKeyUnavailable(f"{KEY_VAR} is not hex") from exc
    return _LOADERS[alg](raw)


# ------------------------------------------------------------- receipt signature

def signing_input(receipt: dict) -> bytes:
    """`aae:aer-receipt:v1` 0x00 || JCS(receipt without moltrust_receipt.signature.sig)."""
    _sdk()  # puts moltrust_enforce on the path if it is not installed
    from moltrust_enforce._jcs import canonicalize  # same JCS the verifier has from PyPI
    body = dict(receipt)
    meta = dict(body.get("moltrust_receipt") or {})
    sig_block = {k: v for k, v in (meta.get("signature") or {}).items() if k != "sig"}
    meta["signature"] = sig_block
    body["moltrust_receipt"] = meta
    return RECEIPT_TAG + canonicalize(body)


def sign_receipt(receipt: dict, signer: ReceiptSigner) -> dict:
    meta = dict(receipt["moltrust_receipt"])
    meta["signature"] = {"alg": signer.alg, "kid": signer.kid}
    unsigned = {**receipt, "moltrust_receipt": meta}
    sig = signer.sign(signing_input(unsigned))
    meta["signature"] = {"alg": signer.alg, "kid": signer.kid, "sig": sig.hex()}
    return {**receipt, "moltrust_receipt": meta}


def _verify_ed25519(public_key: bytes, sig: bytes, message: bytes) -> bool:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    Ed25519PublicKey.from_public_bytes(public_key).verify(sig, message)
    return True


def _verify_es256(public_key: bytes, sig: bytes, message: bytes) -> bool:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
    if len(sig) != 64:
        return False
    der = encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big"))
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), public_key).verify(
        der, message, ec.ECDSA(hashes.SHA256()))
    return True


_VERIFIERS = {ED25519: _verify_ed25519, ES256: _verify_es256}


def verify_receipt_signature(receipt: Any, public_key: bytes, alg: str = ED25519) -> bool:
    """Fail-closed: True only if `moltrust_receipt.signature` names `alg` and verifies
    against `public_key` over the signing input."""
    try:
        block = receipt["moltrust_receipt"]["signature"]
        if block.get("alg") != alg or alg not in _VERIFIERS:
            return False
        return _VERIFIERS[alg](public_key, bytes.fromhex(block["sig"]), signing_input(receipt))
    except Exception:  # any decode or verify failure is False
        return False


# --------------------------------------------------------------------- trust list

def trust_list() -> dict:
    """GET /enforce/trust-list. `sources` in the form moltrust-verify loads
    (`trust_list_problem`, verify.py), `receipt_keys` beside it: the verifier only
    reads `trust_list_version` and `sources`, so extra members do not disturb it.
    The caller's sources are added by the verifier to their own copy."""
    from app.registry_keys import REGISTRY_KID, get_public_key_bytes
    signer = get_signer()
    return {
        "trust_list_version": 1,
        "sources": {SOURCE_ID: {"keys": [{
            "algorithm": "ed25519",
            "public_key": base64.b64encode(get_public_key_bytes()).decode("ascii"),
            "keyid": REGISTRY_KID}]}},
        "receipt_keys": [{
            "issuer": ISSUER,
            "format": RECEIPT_FORMAT,
            "keyid": signer.kid,
            "algorithm": TRUST_LIST_ALGORITHM[signer.alg],
            "public_key": base64.b64encode(signer.public_key).decode("ascii"),
            "public_key_hex": signer.public_key.hex(),
            "signature_input": "aae:aer-receipt:v1 0x00 || JCS(receipt without "
                               "moltrust_receipt.signature.sig); sig is hex",
        }],
        "note": ("sources names MolTrust only. Add the sources that signed the evidence "
                 "in your receipts to your own copy before running moltrust-verify; the "
                 "trust list belongs to the verifier, not to the decider. receipt_keys "
                 "verifies moltrust_receipt.signature, which is outside V1 to V4."),
    }


# ------------------------------------------------------------------------ receipt

def parse_request(body: Any) -> dict:
    """Shape checks that keep a receipt verifiable. The kernel still decides
    fail-closed on mandate and transaction, as on /enforce/check."""
    import re
    if not isinstance(body, dict):
        raise ReceiptInputError("body must be a JSON object")
    if "ancestors" in body:
        raise ReceiptInputError(
            "ancestors are not supported here: f_ext and moltrust-verify do not check grant "
            "attenuation, so a receipt could not show it. Use POST /enforce/check for a "
            "delegated mandate.")
    extra = sorted(set(body) - set(REQUEST_KEYS))
    if extra:
        raise ReceiptInputError(f"unknown request fields {extra}; allowed: {list(REQUEST_KEYS)}")
    prev = body.get("prev_core_digest")
    if prev is not None and not (isinstance(prev, str) and re.match(r"^sha256:[a-f0-9]{64}$", prev)):
        raise ReceiptInputError("prev_core_digest must be 'sha256:<64 hex>'")
    evidence = body.get("evidence", [])
    sdk = _sdk()
    if not isinstance(evidence, list):
        raise ReceiptInputError("evidence must be an array of DSSE envelopes")
    if len(evidence) > sdk.evidence.MAX_EVIDENCE_ITEMS:
        raise ReceiptInputError(f"evidence exceeds {sdk.evidence.MAX_EVIDENCE_ITEMS} items")
    statements = []
    for i, envelope in enumerate(evidence):
        statement, problem = sdk.evidence.envelope_statement(envelope)
        if problem is not None:
            raise ReceiptInputError(f"evidence[{i}]: {problem}")
        statements.append(statement)
    try:
        envelope = envelope_proof.envelope_request(body)
    except ValueError as e:
        raise ReceiptInputError(str(e))
    # With an envelope the mandate is the verified one, set by the route together with
    # `authenticity`; until then there is none.
    return {"mandate": body.get("mandate") if envelope is None else None,
            "transaction": body.get("transaction"), "envelope": envelope,
            "authenticity": envelope_proof.bare_statement() if envelope is None else None,
            "evidence": evidence, "statements": statements, "prev_core_digest": prev}


def _partition(req: dict, decision_ts: str) -> Tuple[List[dict], List[dict]]:
    """Evidence whose window covers the decision second goes into the bundle. The rest
    is reported and left out: in the bundle it would fail V3 for the whole receipt.
    A constraint that needed it finds no evidence and fails, so the verdict is
    still the one f_ext gives (fail-closed)."""
    sdk = _sdk()
    epoch = sdk.evidence.parse_timestamp(decision_ts)
    kept, excluded, seen = [], [], set()
    for i, (envelope, st) in enumerate(zip(req["evidence"], req["statements"])):
        start = sdk.evidence.parse_timestamp(st["valid_from"])
        end = sdk.evidence.parse_timestamp(st["valid_until"])
        if not (start <= epoch <= end):
            excluded.append({"index": i, "source_id": st["source_id"], "query": st["query"],
                             "valid_from": st["valid_from"], "valid_until": st["valid_until"],
                             "reason": "window does not cover the decision timestamp"})
            continue
        key = sdk.evidence.query_key(st["query"])
        if key in seen:
            raise ReceiptInputError(f"evidence[{i}] answers a query another item already answers")
        seen.add(key)
        kept.append(envelope)
    return kept, excluded


def issue(req: dict, signer: ReceiptSigner, now: datetime.datetime) -> dict:
    """The response of POST /enforce/check-with-evidence. Pure apart from the signature."""
    sdk = _sdk()
    authenticity = req["authenticity"]
    if authenticity is None:
        raise RuntimeError("the envelope was not verified before issuing")
    decision_ts = _ts(now)
    kept, excluded = _partition(req, decision_ts)
    mandate, transaction = req["mandate"], req["transaction"]
    bundle = sdk.build_bundle(kept, mandate, transaction, decision_ts)
    result = sdk.f_ext(mandate, transaction, bundle, prev_core_digest=req["prev_core_digest"])
    record = {"core": result["core"], "core_digest": result["core_digest"]}

    # Never hand out a receipt that fails V1, V3 or V4. V2 needs the verifier's trust
    # list and is theirs; here the bundle only has to be structurally sound for it.
    check = sdk.verify_record(record, bundle, mandate, transaction,
                              {"trust_list_version": 1, "sources": {SOURCE_ID: {"keys": [
                                  {"algorithm": "ed25519",
                                   "public_key": base64.b64encode(bytes(32)).decode("ascii")}]}}})
    failed = [f"{name}: {check.checks[name]['reason']}" for name in ("V1", "V3", "V4")
              if check.checks.get(name, {}).get("result") != "PASS"]
    if failed:
        raise ReceiptInputError("the inputs do not give a verifiable receipt: " + "; ".join(failed))

    receipt = {
        "record": record,
        "bundle": bundle,
        "mandate": mandate,
        "transaction": transaction,
        # Whether the mandate's signature was checked; V5 of moltrust-verify repeats it.
        "authenticity": envelope_proof.receipt_statement(authenticity, req["envelope"]),
        "moltrust_receipt": {
            "format": RECEIPT_FORMAT,
            "issuer": ISSUER,
            "trust_list": TRUST_LIST_URL,
            "signature": {"alg": signer.alg, "kid": signer.kid},
        },
    }
    return {
        "verdict": result["verdict"],
        "reason": authenticity.get("reason") or result["reason"],
        "grant_index": result["grant_index"],
        "trace": result["trace"],
        "authenticity": authenticity,
        "decision_timestamp": decision_ts,
        "evidence_excluded": excluded,
        "receipt": sign_receipt(receipt, signer),
    }


# OpenAPI documentation for the handler, which reads the raw body.
OPENAPI_EXTRA: Dict[str, Any] = {
    "requestBody": {"required": True, "content": {"application/json": {
        "schema": {"type": "object", "properties": {
            "aae_jws": {"type": "string", "description": "the signed envelope as a compact JWS; signature, issuer, chain, window and revocation are verified and the mandate is taken from it"},
            "ancestor_jws": {"type": "array", "items": {"type": "string"}, "description": "the signed parents of a delegated envelope, in any order"},
            "expected_issuer": {"type": "string", "description": "DID that must stand at the root of the chain; anything else is DENY"},
            "mandate": {"type": "object", "description": "bare AAE mandate with grants, as for /enforce/check; its origin is not verified, and authenticity.status says not_checked"},
            "transaction": {"type": "object", "description": "the intended action; transaction.action carries exactly the type_fields of the grant"},
            "evidence": {"type": "array", "items": {"type": "object"},
                         "description": "DSSE envelopes (payloadType application/vnd.moltrust.aer-evidence+json), signed by their sources; brought by the caller"},
            "prev_core_digest": {"type": "string", "pattern": "^sha256:[a-f0-9]{64}$"},
        }},
        "example": {
            "mandate": {"grants": [{"action_binding": "sha256:<action_digest({'verb': 'credit.issue'})>",
                                    "disposition": "allow", "type_fields": ["verb"],
                                    "constraints": [
                                        {"type": "evidence_bool", "expect": True,
                                         "query": {"kind": "return_window_open", "order": "A-1001"}},
                                        {"type": "range", "field": "amount_minor", "lo": 0, "hi": 10000}]}]},
            "transaction": {"action": {"verb": "credit.issue"}, "order": "A-1001", "amount_minor": 4500},
            "evidence": [{"payload": "<base64 JCS statement>",
                          "payloadType": "application/vnd.moltrust.aer-evidence+json",
                          "signatures": [{"keyid": "shop-2026", "sig": "<base64 Ed25519>"}]}],
        }}}},
    "responses": {
        "200": {"description": "verdict and receipt; `receipt` is the input of moltrust-verify"},
        "422": {"description": "malformed request, or inputs that would not give a verifiable receipt"},
        "503": {"description": "receipt key unavailable; no receipt is issued"},
    },
}
