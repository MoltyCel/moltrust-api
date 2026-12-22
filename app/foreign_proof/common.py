"""Shared pieces for checking foreign agent proofs offline.

Every check in this package runs without a network call. Where a format needs a
source the request does not carry (a DID document behind did:web, a status
list, a chain read), the check reports that source as missing and the verdict
cannot become VALID. Missing input never resolves in the permissive direction.

Verdicts (MolCheck evidence verdicts, distinct from the AAE verdicts of
draft-kroehl-agentic-trust-aae-03 Section 6.1):

  VALID       every check ran and held.
  INVALID     at least one check ran and failed.
  UNVERIFIED  no check failed, but at least one could not run offline.
"""
from __future__ import annotations

import base64
import binascii
import datetime as _dt
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Optional

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

VALID = "VALID"
INVALID = "INVALID"
UNVERIFIED = "UNVERIFIED"

PASS = "pass"
FAIL = "fail"
SKIP = "unverified"

MAX_INPUT_BYTES = 64 * 1024


class ProofError(ValueError):
    """Structural problem that stops a format check. The message is the reason."""


@dataclass
class Report:
    fmt: str
    checks: list = field(default_factory=list)
    facts: dict = field(default_factory=dict)

    def add(self, name: str, result: str, reason: str = "") -> None:
        self.checks.append({"check": name, "result": result, "reason": reason})

    def ok(self, name: str, reason: str = "") -> None:
        self.add(name, PASS, reason)

    def fail(self, name: str, reason: str) -> None:
        self.add(name, FAIL, reason)

    def skip(self, name: str, reason: str) -> None:
        self.add(name, SKIP, reason)

    def verdict(self) -> str:
        results = [c["result"] for c in self.checks]
        if not results:
            return INVALID  # nothing checked is never a pass
        if FAIL in results:
            return INVALID
        if SKIP in results:
            return UNVERIFIED
        return VALID


# ── encoding ────────────────────────────────────────────────────────────────

def b64url_decode(s: str) -> bytes:
    if not isinstance(s, str):
        raise ProofError("base64url value must be a string")
    if "=" in s or "+" in s or "/" in s:
        raise ProofError("base64url value must be unpadded base64url")
    try:
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    except (binascii.Error, ValueError):
        raise ProofError("base64url value does not decode")


def b64url_encode(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_INDEX = {c: i for i, c in enumerate(_B58)}


def b58decode(s: str) -> bytes:
    n = 0
    for ch in s:
        if ch not in _B58_INDEX:
            raise ProofError("base58btc value contains a character outside the alphabet")
        n = n * 58 + _B58_INDEX[ch]
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    pad = len(s) - len(s.lstrip("1"))
    return b"\x00" * pad + raw


def b58encode(b: bytes) -> str:
    n = int.from_bytes(b, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = _B58[r] + out
    pad = len(b) - len(b.lstrip(b"\x00"))
    return "1" * pad + out


def canonical_json(obj: Any) -> bytes:
    """Sorted keys, no whitespace, UTF-8. Used only for the evidence hash."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_hex(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def parse_time(value: Any) -> Optional[_dt.datetime]:
    """RFC 3339 / ISO 8601 date-time or a Unix timestamp. None if not parseable."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return _dt.datetime.fromtimestamp(value, _dt.timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str) or not value:
        return None
    v = value.strip()
    if v.endswith("Z") or v.endswith("z"):
        v = v[:-1] + "+00:00"
    try:
        t = _dt.datetime.fromisoformat(v)
    except ValueError:
        return None
    if t.tzinfo is None:
        return None  # a time without offset is ambiguous; treat as unparseable
    return t.astimezone(_dt.timezone.utc)


def now_utc(now: Optional[float] = None) -> _dt.datetime:
    if now is None:
        return _dt.datetime.now(_dt.timezone.utc)
    return _dt.datetime.fromtimestamp(now, _dt.timezone.utc)


def printable(value: Any) -> Any:
    """A value of the proof, fit for a JSON answer. What the presenter sent may be a
    lone surrogate, NaN, a huge number or a nested document; none of it may stop the
    answer or blow it up."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value if abs(value) <= 2 ** 53 - 1 else "<integer out of range>"
    if isinstance(value, float):
        return value if value == value and abs(value) != float("inf") else "<not a number>"
    if isinstance(value, str):
        text = value.encode("utf-8", "backslashreplace").decode("utf-8")
        return text if len(text) <= 500 else text[:500] + "..."
    if isinstance(value, (list, tuple)) and len(value) <= 50 and all(
            v is None or isinstance(v, (str, int, float)) for v in value):
        return [printable(v) for v in value]
    return f"<{type(value).__name__}>"


# ── keys ────────────────────────────────────────────────────────────────────

# multicodec prefixes (varint-encoded) for did:key
_MC_ED25519 = b"\xed\x01"
_MC_SECP256K1 = b"\xe7\x01"
_MC_P256 = b"\x80\x24"


def key_from_did_key(did: str):
    """Public key of a did:key (Ed25519, secp256k1 or P-256), or ProofError."""
    if not isinstance(did, str) or not did.startswith("did:key:z"):
        raise ProofError("not a did:key with base58btc multibase")
    ident = did[len("did:key:"):].split("#", 1)[0]
    raw = b58decode(ident[1:])
    if raw.startswith(_MC_ED25519) and len(raw) == 34:
        return ed25519.Ed25519PublicKey.from_public_bytes(raw[2:])
    if raw.startswith(_MC_SECP256K1) and len(raw) == 35:
        return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256K1(), raw[2:])
    if raw.startswith(_MC_P256) and len(raw) == 35:
        return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw[2:])
    raise ProofError("did:key carries a key type this check does not support")


def did_key_for(public_key) -> str:
    """did:key for a public key (inverse of key_from_did_key). Used by fixtures."""
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    if isinstance(public_key, ed25519.Ed25519PublicKey):
        raw = _MC_ED25519 + public_key.public_bytes(Encoding.Raw, PublicFormat.Raw)
    elif isinstance(public_key, ec.EllipticCurvePublicKey):
        pt = public_key.public_bytes(Encoding.X962, PublicFormat.CompressedPoint)
        if isinstance(public_key.curve, ec.SECP256K1):
            raw = _MC_SECP256K1 + pt
        elif isinstance(public_key.curve, ec.SECP256R1):
            raw = _MC_P256 + pt
        else:
            raise ProofError("unsupported curve")
    else:
        raise ProofError("unsupported key type")
    return "did:key:z" + b58encode(raw)


def key_from_jwk(jwk: Any):
    if not isinstance(jwk, dict):
        raise ProofError("jwk must be an object")
    kty, crv = jwk.get("kty"), jwk.get("crv")
    if "d" in jwk:
        raise ProofError("jwk carries a private key member")
    if kty == "OKP" and crv == "Ed25519":
        return ed25519.Ed25519PublicKey.from_public_bytes(b64url_decode(jwk.get("x", "")))
    if kty == "EC" and crv in ("P-256", "secp256k1"):
        curve = ec.SECP256R1() if crv == "P-256" else ec.SECP256K1()
        x, y = b64url_decode(jwk.get("x", "")), b64url_decode(jwk.get("y", ""))
        if len(x) != 32 or len(y) != 32:
            raise ProofError("EC jwk coordinates must be 32 bytes")
        return ec.EllipticCurvePublicNumbers(int.from_bytes(x, "big"), int.from_bytes(y, "big"),
                                             curve).public_key()
    raise ProofError("jwk key type is not supported (OKP/Ed25519, EC/P-256, EC/secp256k1)")


def key_from_did_jwk(did: str):
    if not isinstance(did, str) or not did.startswith("did:jwk:"):
        raise ProofError("not a did:jwk")
    ident = did[len("did:jwk:"):].split("#", 1)[0]
    try:
        jwk = json.loads(b64url_decode(ident))
    except ValueError:
        raise ProofError("did:jwk does not decode to JSON")
    return key_from_jwk(jwk)


def key_from_offline_did(did: str):
    """Key for a DID whose document is derived from the identifier itself.

    Returns None for every other method: those need resolution, which this
    package does not do.
    """
    if isinstance(did, str) and did.startswith("did:key:"):
        return key_from_did_key(did)
    if isinstance(did, str) and did.startswith("did:jwk:"):
        return key_from_did_jwk(did)
    return None


def key_thumbprint(key) -> str:
    """RFC 7638 JWK thumbprint (SHA-256) of a public key, hex."""
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    kind = _key_kind(key)
    if kind == "ed25519":
        jwk = {"crv": "Ed25519", "kty": "OKP",
               "x": b64url_encode(key.public_bytes(Encoding.Raw, PublicFormat.Raw))}
    elif kind in ("p256", "secp256k1"):
        n = key.public_numbers()
        jwk = {"crv": "P-256" if kind == "p256" else "secp256k1", "kty": "EC",
               "x": b64url_encode(n.x.to_bytes(32, "big")),
               "y": b64url_encode(n.y.to_bytes(32, "big"))}
    else:
        raise ProofError("unsupported key type")
    return sha256_hex(canonical_json(jwk))


JKT_URN = "urn:ietf:params:oauth:jwk-thumbprint:sha-256:"  # RFC 9278


def check_agent(report: Report, context: dict, *, did: Optional[str] = None, key=None) -> None:
    """Does the proof belong to the agent the verifier is dealing with?

    `context.agent` names that agent: its DID, or its key as an RFC 9278
    thumbprint URN. The format hands over what the proof established, a DID
    (ACK-ID) or a key (AP2). No `context.agent`: no check is recorded, as for
    every caller of /molcheck/foreign/verify until now; the decision endpoint
    always sets it and refuses a proof without this check.
    """
    if "agent" not in context:
        return
    agent = context["agent"]
    if not isinstance(agent, str) or not agent:
        report.fail("agent", "the requesting agent is not named")
        return
    if did is not None and agent == did:
        report.ok("agent", "the proof is about the requesting agent")
        return
    if key is not None:
        try:
            if agent.startswith(JKT_URN):
                named = b64url_decode(agent[len(JKT_URN):]).hex()
            else:
                offline = key_from_offline_did(agent)
                named = key_thumbprint(offline) if offline is not None else None
        except ValueError:
            named = None
        if named is None:
            report.fail("agent", "the agent must be named by did:key, did:jwk or a "
                                 "jwk-thumbprint URN; this format binds a key, not a DID")
            return
        if named == key_thumbprint(key):
            report.ok("agent", "the requesting agent holds the key the proof names")
            return
    report.fail("agent", "the proof belongs to a different agent")


# ── JWS ─────────────────────────────────────────────────────────────────────

_ALG_FOR_KEY = {
    "EdDSA": "ed25519",
    "Ed25519": "ed25519",
    "ES256": "p256",
    "ES256K": "secp256k1",
}


def _key_kind(key) -> str:
    if isinstance(key, ed25519.Ed25519PublicKey):
        return "ed25519"
    if isinstance(key, ec.EllipticCurvePublicKey):
        if isinstance(key.curve, ec.SECP256R1):
            return "p256"
        if isinstance(key.curve, ec.SECP256K1):
            return "secp256k1"
    return "other"


@dataclass
class Jws:
    header: dict
    payload: Any
    signing_input: bytes
    signature: bytes


def parse_jws(token: Any) -> Jws:
    if not isinstance(token, str) or token.count(".") != 2:
        raise ProofError("not a JWS in compact serialization")
    if len(token) > MAX_INPUT_BYTES:
        raise ProofError("JWS is too large")
    h, p, s = token.split(".")
    try:
        header = json.loads(b64url_decode(h))
        payload = json.loads(b64url_decode(p))
    except ValueError:
        raise ProofError("JWS header or payload is not JSON")
    if not isinstance(header, dict):
        raise ProofError("JWS header is not an object")
    if header.get("b64") is False or "crit" in header:
        raise ProofError("JWS uses a crit/b64 extension this check does not support")
    return Jws(header, payload, f"{h}.{p}".encode("ascii"), b64url_decode(s))


def verify_jws_signature(jws: Jws, key) -> None:
    """Raise ProofError unless the signature holds and alg matches the key type."""
    alg = jws.header.get("alg")
    want = _ALG_FOR_KEY.get(alg)
    if want is None:
        raise ProofError(f"alg {alg!r} is not supported (EdDSA, ES256, ES256K)")
    if _key_kind(key) != want:
        raise ProofError(f"alg {alg} does not match the key type")
    try:
        if want == "ed25519":
            key.verify(jws.signature, jws.signing_input)
        else:
            if len(jws.signature) != 64:
                raise ProofError("ECDSA JWS signature must be 64 bytes (r||s)")
            r = int.from_bytes(jws.signature[:32], "big")
            s = int.from_bytes(jws.signature[32:], "big")
            key.verify(encode_dss_signature(r, s), jws.signing_input, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        raise ProofError("signature does not verify")


def sign_jws(header: dict, payload: Any, private_key) -> str:
    """Compact JWS. Used by the fixture generator, never by a request path."""
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    h = b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p = b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    msg = f"{h}.{p}".encode("ascii")
    if isinstance(private_key, ed25519.Ed25519PrivateKey):
        sig = private_key.sign(msg)
    else:
        r, s = decode_dss_signature(private_key.sign(msg, ec.ECDSA(hashes.SHA256())))
        sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"{h}.{p}.{b64url_encode(sig)}"


def check_not_future(report: Report, name: str, claims: dict, at: _dt.datetime,
                     skew_seconds: int = 60) -> None:
    """`iat` and `nbf` of claims that need not state an expiry: readable if there,
    and not ahead of the decision time."""
    for claim in ("iat", "nbf"):
        if claim not in claims:
            continue
        t = parse_time(claims[claim])
        if t is None:
            report.fail(name, f"{claim} is not a readable time")
        elif (t - at).total_seconds() > skew_seconds:
            report.fail(name, f"{claim} {t.isoformat()} is ahead of the decision time")


def check_window(report: Report, name: str, not_before: Optional[_dt.datetime],
                 not_after: Optional[_dt.datetime], at: _dt.datetime,
                 skew_seconds: int = 60) -> None:
    """Validity window. A missing end is reported, never read as unlimited:
    the check stays unverified, so the verdict cannot become VALID."""
    skew = _dt.timedelta(seconds=skew_seconds)
    if not_after is None:
        if not_before is not None and at + skew < not_before:
            report.fail(name, f"not valid before {not_before.isoformat()}")
            return
        report.skip(name, "no expiry stated; an open-ended proof is not accepted as valid")
        return
    if not_before is not None and at + skew < not_before:
        report.fail(name, f"not valid before {not_before.isoformat()}")
        return
    if at - skew > not_after:
        report.fail(name, f"expired at {not_after.isoformat()}")
        return
    report.ok(name, f"valid until {not_after.isoformat()}")
