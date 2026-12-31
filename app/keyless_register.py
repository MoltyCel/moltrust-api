"""Keyless agent registration via Ed25519 Proof-of-Possession (PoP).

Pure helpers — no app/db imports — so they unit-test in isolation. The HTTP
routes live in app.main and combine these with db_pool + issue_credential /
grant_credits (the same primitives /identity/register uses).

Flow:
  1. GET  /identity/register-challenge -> a stateless, HMAC-signed nonce.
  2. Agent generates an Ed25519 keypair locally, signs the exact challenge
     string, and POSTs {public_key, challenge, signature, display_name} to
  3. POST /identity/register-pop -> server checks the nonce HMAC + TTL and the
     Ed25519 signature (proof the caller holds the private key), then mints a
     DID + signed VC. No API key, no signup, and no spendable credits — see
     the note at the credits grant in main.py::register_agent_pop.

The challenge is stateless: `<rand>.<exp>.<hmac>` where hmac = HMAC-SHA256 over
`<rand>.<exp>` keyed by a server secret, written as hex. No challenge store /
DB round-trip.

Every part is hex or digits on purpose. Each JSON response passes
scrub_secrets() in app/main.py, and its AWS pattern replaces any run of exactly
40 base64 characters with "[REDACTED]". Until 2026-11-13 the tag was base64url,
43 characters that contain such a run about 1.9 % of the time; that challenge
left the server with "[REDACTED]" in it and came back as "bad challenge
signature" (ops REG-CHALLENGE, one of three parallel registrations on
06.11.2026). Hex cannot match that pattern or the "sk-" one.

What actually limits abuse here is the per-IP rate limit on the routes
(30/hour on register-pop), not the PoW below — see the note at
POW_DIFFICULTY_BITS. Trust starts at 0 and Sybil-resistance lives in the
endorsement graph, so there is deliberately no Sybil gate.
"""

from __future__ import annotations

import base64
import functools
import hashlib
import hmac
import os
import re
import secrets
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

CHALLENGE_TTL_SECONDS = 300  # 5 minutes


def _secret() -> bytes:
    """HMAC key for challenge integrity: POP_CHALLENGE_SECRET, own key.

    Until 2026-10-14 this derived from MOLTRUST_REGISTRY_PRIVATE_KEY when no
    explicit secret was set, "so no new secret is required". The derivation
    hides nothing — the HMAC output never reveals the key — but it gave the
    agent-card signing key a second job, and a key with two jobs cannot be
    rotated for one of them: a new card kid in January would silently
    invalidate every challenge in flight (ops job S5).

    In production the secret is required. Outside it, a per-process random key
    keeps the tests and a dev run working without a configured secret: a
    challenge is issued and verified in the same process, so a key that dies
    with the process is enough there and worthless to anyone else.
    """
    explicit = os.environ.get("POP_CHALLENGE_SECRET")
    if explicit:
        # Label stays in: it keeps this nonce space separate from the AAE
        # subject-binding one even when both variables are set to the same
        # string, which is what a careless rotation does.
        return hashlib.sha256(b"pop-challenge-v1|" + explicit.encode()).digest()
    if os.environ.get("MOLTRUST_ENV") == "production":
        raise RuntimeError(
            "POP_CHALLENGE_SECRET is not set. No derivation from the signing key: "
            "one key, one purpose (ops job S5).")
    return _ephemeral_secret()


@functools.lru_cache(maxsize=1)
def _ephemeral_secret() -> bytes:
    """Random HMAC key for this process. Non-production only, see _secret."""
    return hashlib.sha256(b"pop-challenge-v1|" + secrets.token_bytes(32)).digest()


def _b64url_decode(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _tag(body: str) -> str:
    """HMAC of `<rand>.<exp>`, hex. Not base64url: see the module docstring."""
    return hmac.new(_secret(), body.encode("ascii"), hashlib.sha256).hexdigest()


def make_challenge(now: int | None = None) -> dict:
    """Return {'challenge': '<rand>.<exp>.<hmac>', 'expires_at': <ts>}."""
    now = int(time.time()) if now is None else now
    exp = now + CHALLENGE_TTL_SECONDS
    body = f"{secrets.token_hex(16)}.{exp}"
    return {"challenge": f"{body}.{_tag(body)}", "expires_at": exp}


def verify_challenge(challenge: str, now: int | None = None) -> tuple[bool, str]:
    """Validate a challenge's HMAC and TTL. Returns (ok, error)."""
    now = int(time.time()) if now is None else now
    parts = challenge.split(".")
    # An issued challenge is hex, digits and dots. _tag and compare_digest both
    # raise on anything outside ASCII, which was a 500 for the caller until
    # 2026-12-25 (ops FIX-CHALLENGE-ASCII-1225).
    if len(parts) != 3 or not challenge.isascii():
        return False, "malformed challenge"
    body = f"{parts[0]}.{parts[1]}"
    if not hmac.compare_digest(_tag(body), parts[2]):
        return False, "bad challenge signature"
    try:
        exp = int(parts[1])
    except ValueError:
        return False, "bad expiry"
    if now > exp:
        return False, "challenge expired"
    return True, ""


PUBLIC_KEY_ENCODING = (
    "public_key must be an Ed25519 public key as 64 hex characters "
    "(32 bytes, e.g. 469c5b9f...), not base64, base58 or multibase. "
    "Upper case is accepted and stored lower case."
)


def normalise_public_key(value: str) -> str:
    """Canonical form of a presented Ed25519 public key.

    One message for every way of getting this wrong. Pydantic's own
    `min_length` answer is "String should have at least 64 characters", which
    tells a caller who sent 44 characters of base64 nothing about what the 64
    should be — reported as a defect on 2026-09-21 and paid as a bounty.
    """
    v = (value or "").strip()
    if len(v) != 64:
        raise ValueError(PUBLIC_KEY_ENCODING + f" Got {len(v)} characters.")
    try:
        raw = bytes.fromhex(v)
    except ValueError:
        raise ValueError(PUBLIC_KEY_ENCODING + " Got a non-hex character.") from None
    if len(raw) != 32:  # pragma: no cover - 64 hex chars are always 32 bytes
        raise ValueError(PUBLIC_KEY_ENCODING)
    return v.lower()


_HEX_SIGNATURE = re.compile(r"(?:0x)?[0-9a-f]{128}", re.IGNORECASE)


def hex_signature_problem(signature: str) -> str | None:
    """Why a signature sent in hex cannot verify, or None for any other.

    128 hex characters are valid base64url as well: they decode to 96 bytes, and
    the caller read "signature does not verify". All six model runs of the
    discovery test of 2026-12-23 that used their own key went that way, because
    public_key is hex, and looked for the mistake in the key. A signature in
    base64url has 86 characters, so no valid one is refused here.
    """
    if _HEX_SIGNATURE.fullmatch((signature or "").strip()):
        return ("signature is in hex; send the same 64 bytes as base64url without padding "
                "(86 characters). Only public_key is hex.")
    return None


def verify_pop(public_key_hex: str, challenge: str, signature_b64url: str) -> tuple[bool, str]:
    """Verify an Ed25519 signature over `challenge` by `public_key_hex`.

    Returns (ok, error). This is the proof-of-possession: a valid signature
    proves the caller holds the private key for the presented public key.
    """
    try:
        pk_raw = bytes.fromhex(public_key_hex.strip())
    except ValueError:
        return False, "public_key must be hex"
    if len(pk_raw) != 32:
        return False, "public_key must be a 32-byte Ed25519 key (64 hex chars)"
    problem = hex_signature_problem(signature_b64url)
    if problem:
        return False, problem
    try:
        sig = _b64url_decode(signature_b64url.strip())
    except Exception:
        return False, "signature must be base64url"
    try:
        Ed25519PublicKey.from_public_bytes(pk_raw).verify(sig, challenge.encode("ascii"))
    except InvalidSignature:
        return False, "signature does not verify for this challenge + public_key"
    except Exception as exc:  # pragma: no cover - defensive
        return False, f"verify error: {type(exc).__name__}"
    return True, ""


# --- Proof-of-Work (currently decorative — read before relying on it) --------
# Difficulty calibrated on the prod host (pure-python single-thread, n=15):
#   N=18 -> median 67.8 ms (p90 260 ms), N=20 -> median 355 ms. N=18 keeps a real
# agent under the ~100 ms one-time target. PoW is probabilistic, so an individual
# solve varies (worst observed ~360 ms); optimized solvers are faster.
#
# What this PoW does NOT do, despite the section title it used to carry:
#
# The challenge carries no used-flag and the PoW seed is the challenge's random
# component, not the public key. One solved PoW therefore covers every
# registration made with that challenge until its 300 s TTL expires — sign the
# same challenge with as many fresh keypairs as you like, each yields a DID.
# Per-registration cost after the first solve is an Ed25519 keygen plus a
# signature, i.e. microseconds.
#
# An earlier version of this comment claimed "~1.9 CPU-hours per 100k" mints.
# That figure assumed one solve per registration and does not hold: 100k mints
# need roughly one solve per 300 s window, well under a second of CPU in total.
#
# The real ceiling is the per-IP rate limit on the routes — 30/hour on
# register-pop. Against that limit the PoW is already negligible: 30 solves cost
# about two seconds of CPU per hour. It would only start to matter for a caller
# spread across many IPs, and that is exactly the case the replay defeats.
#
# Keeping it is defensible while the limit is the binding constraint and the
# funnel grants no credits. Before raising the rate limit, or if multi-IP mints
# show up, it needs to be sharpened (used-flag + bind the PoW to the public key)
# or removed. Tracked in docs/BACKLOG.md.
POW_DIFFICULTY_BITS = 18


def pow_seed(challenge: str) -> str:
    """PoW seed = the challenge's random component.

    It is the first field of the HMAC-signed challenge, so it is unique per
    challenge and cannot be forged. It is NOT unique per registration: the seed
    does not include the public key, and the challenge is never marked used, so
    one solution serves every registration made with that challenge inside its
    TTL. Binding the seed to the public key is half of what sharpening this PoW
    would take — the other half is a used-flag on the challenge.
    """
    return challenge.split(".", 1)[0]


def _leading_zero_bits(digest: bytes) -> int:
    n = 0
    for byte in digest:
        if byte == 0:
            n += 8
            continue
        n += 8 - byte.bit_length()
        break
    return n


def verify_pow(seed: str, nonce: str, bits: int = POW_DIFFICULTY_BITS) -> tuple[bool, str]:
    """True iff sha256(seed || nonce) has >= `bits` leading zero bits."""
    if not isinstance(nonce, str) or not nonce or len(nonce) > 64 or not nonce.isascii():
        return False, "pow_nonce must be a string of 1-64 ASCII characters"
    digest = hashlib.sha256(f"{seed}{nonce}".encode("ascii")).digest()
    if _leading_zero_bits(digest) >= bits:
        return True, ""
    return False, f"pow: sha256(seed||nonce) needs {bits} leading zero bits"


def solve_pow(seed: str, bits: int = POW_DIFFICULTY_BITS) -> str:
    """Reference solver for clients/tests. Returns a hex nonce meeting difficulty."""
    i = 0
    while True:
        nonce = format(i, "x")
        if _leading_zero_bits(hashlib.sha256(f"{seed}{nonce}".encode("ascii")).digest()) >= bits:
            return nonce
        i += 1
