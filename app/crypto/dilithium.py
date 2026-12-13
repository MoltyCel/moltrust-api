"""
ML-DSA-65 (Dilithium3) post-quantum signing for MolTrust.

Uses liboqs-python (Open Quantum Safe) on top of a native liboqs that is
installed on the host beforehand (docs/pqc-liboqs-install.md). This module
never lets `import oqs` run while the native library is missing: liboqs-python
would otherwise download and compile liboqs at first import, unpinned, on the
API host (ops PQC-LIVE audit, K4). backend_available() checks for the shared
library first and imports oqs only when it is there.

Key storage:
  - Primary: AWS KMS-encrypted blob  (env: DILITHIUM_PRIVATE_KEY_ENCRYPTED).
    The KMS plaintext is the RAW secret key, exactly SECRET_KEY_BYTES (4032)
    bytes. Unlike the 32-byte Ed25519 key it is not stored as hex text: hex
    would be 8064 bytes, and KMS Encrypt takes at most 4096 bytes of
    plaintext. Any other length, and a 4032-byte plaintext that is hex text,
    is refused with a reason (ops PQC-KMS-RAW). There is no hex fallback on
    this path.
  - Fallback (dev only): hex env vars (DILITHIUM_PRIVATE_KEY_HEX +
    DILITHIUM_PUBLIC_KEY_HEX). Disabled when MOLTRUST_ENV=production, the same
    gate the Ed25519 signer uses, and never consulted when the KMS blob is
    set.
  - Public key: env DILITHIUM_PUBLIC_KEY_HEX, read only to PUBLISH it in the
    issuer DID document. Verifiers take the key from that document
    (app/crypto/hybrid.py), never from their own environment.

Since ops PQC-LIVE-W2 (decision "Weg 2", Lars 06.12.2026) the ML-DSA leg is
added only when the caller asks for a hybrid proof. If the caller asks and
signing is not possible, signing_unavailable_reason() says why and the route
answers 503 with that reason; it never falls back to an Ed25519-only credential.

The cached keypair is held in memory only for CACHE_TTL seconds, mirroring
the Ed25519 KMS cache. It is never written to disk or logs.
"""
import os
import logging
import base64
import binascii
import ctypes.util
import pathlib
import time

logger = logging.getLogger("moltrust.crypto.dilithium")

ALGORITHM = "ML-DSA-65"

#: FIPS 204 sizes for ML-DSA-65, used to reject a malformed key before liboqs
#: sees it.
PUBLIC_KEY_BYTES = 1952
SECRET_KEY_BYTES = 4032
SIGNATURE_BYTES = 3309

#: Largest plaintext AWS KMS Encrypt accepts with a symmetric key
#: (https://docs.aws.amazon.com/kms/latest/APIReference/API_Encrypt.html).
KMS_ENCRYPT_MAX_BYTES = 4096

_HEX_ALPHABET = frozenset(b"0123456789abcdefABCDEF")

_cached_keypair = None          # (secret_key_bytes, public_key_bytes) or None
_cache_expiry = 0
_CACHE_TTL = 300                # 5 minutes, matches kms_signer.CACHE_TTL
_load_error: str | None = None  # why the last load returned None; no key material


class SecretKeyFormatError(ValueError):
    """The decrypted secret key is not a raw ML-DSA-65 secret key."""


def _is_production() -> bool:
    return os.environ.get("MOLTRUST_ENV", "").lower() == "production"


def raw_secret_key(plaintext: bytes) -> bytes:
    """Accept a KMS plaintext only as the raw 4032-byte ML-DSA-65 secret key.

    Raises SecretKeyFormatError with a message that names the length and the
    likely cause, never the content. Hex text is refused, not decoded: the
    old flow encrypted the hex file, and a loader that decodes hex here would
    hide that the key in KMS is not the one this module documents.
    """
    if not isinstance(plaintext, (bytes, bytearray)):
        raise SecretKeyFormatError(
            f"KMS plaintext is {type(plaintext).__name__}, expected bytes")
    n = len(plaintext)
    stripped = bytes(plaintext).strip()
    if stripped and all(b in _HEX_ALPHABET for b in stripped):
        raise SecretKeyFormatError(
            f"KMS plaintext is hex text ({n} bytes), not the raw secret key; "
            f"encrypt the {SECRET_KEY_BYTES}-byte binary file "
            "(fileb://.../dilithium_secret_key.bin, scripts/generate_dilithium_keys.py)")
    if n != SECRET_KEY_BYTES:
        raise SecretKeyFormatError(
            f"KMS plaintext is {n} bytes, an ML-DSA-65 secret key is "
            f"{SECRET_KEY_BYTES} bytes")
    return bytes(plaintext)


def _kms_errors() -> tuple[type[BaseException], ...]:
    """The exceptions a KMS decrypt call is expected to raise."""
    errors: tuple[type[BaseException], ...] = (binascii.Error, KeyError, ImportError)
    try:
        from botocore.exceptions import BotoCoreError, ClientError
    except ImportError:
        return errors
    return errors + (BotoCoreError, ClientError)


def _decrypt_kms(encrypted: str) -> bytes:
    import boto3
    kms = boto3.client("kms", region_name=os.environ.get("AWS_REGION", "eu-central-1"))
    response = kms.decrypt(
        KeyId=os.environ.get("KMS_KEY_ID"),
        CiphertextBlob=base64.b64decode(encrypted, validate=True),
    )
    return response["Plaintext"]


def _fail(reason: str) -> None:
    global _load_error
    _load_error = reason
    logger.error("Dilithium key not loaded: %s", reason)
    return None


def load_error() -> str | None:
    """Why the last _load_keypair() returned None (no key material), or None."""
    return _load_error


def _load_keypair() -> tuple[bytes, bytes] | None:
    """Load the Dilithium keypair. Returns (secret_key, public_key) or None.

    None means "cannot sign the ML-DSA leg". A caller that was asked for a
    hybrid proof answers 503 with signing_unavailable_reason(); it never
    issues an Ed25519-only credential instead. A configured-but-broken state
    (KMS failure, wrong key format) is logged with its reason and kept in
    load_error().
    """
    global _cached_keypair, _cache_expiry, _load_error

    now = time.time()
    if _cached_keypair is not None and now < _cache_expiry:
        return _cached_keypair

    pk_hex = os.environ.get("DILITHIUM_PUBLIC_KEY_HEX", "").strip()
    if not pk_hex:
        # No public key configured -> PQC is simply off.
        _load_error = None
        return None
    try:
        pk = bytes.fromhex(pk_hex)
    except ValueError:
        return _fail("DILITHIUM_PUBLIC_KEY_HEX is not valid hex")

    encrypted = os.environ.get("DILITHIUM_PRIVATE_KEY_ENCRYPTED", "").strip()
    if encrypted:
        # KMS path: raw bytes only. No hex decoding, and no fall-through to
        # DILITHIUM_PRIVATE_KEY_HEX when this fails.
        try:
            plaintext = _decrypt_kms(encrypted)
        except _kms_errors() as e:
            return _fail(f"KMS decryption failed ({type(e).__name__})")
        try:
            sk = raw_secret_key(plaintext)
        except SecretKeyFormatError as e:
            return _fail(str(e))
        _cached_keypair = (sk, pk)
        _cache_expiry = now + _CACHE_TTL
        _load_error = None
        return _cached_keypair

    # Plaintext hex fallback — dev/local only, gated off in production.
    if _is_production():
        return _fail("DILITHIUM_PRIVATE_KEY_ENCRYPTED is not set; the plaintext "
                     "DILITHIUM_PRIVATE_KEY_HEX fallback is disabled in production")

    sk_hex = os.environ.get("DILITHIUM_PRIVATE_KEY_HEX", "").strip()
    if not sk_hex:
        return _fail("DILITHIUM_PUBLIC_KEY_HEX set but no private key configured")

    try:
        sk = bytes.fromhex(sk_hex)
    except ValueError:
        return _fail("DILITHIUM_PRIVATE_KEY_HEX is not valid hex")
    if len(sk) != SECRET_KEY_BYTES:
        return _fail(f"DILITHIUM_PRIVATE_KEY_HEX is {len(sk)} bytes, an ML-DSA-65 "
                     f"secret key is {SECRET_KEY_BYTES} bytes")
    _cached_keypair = (sk, pk)
    _cache_expiry = now + _CACHE_TTL
    _load_error = None
    return _cached_keypair


def _native_liboqs_paths() -> list[pathlib.Path]:
    """Where liboqs-python looks for the shared library, minus its installer."""
    found = []
    for name in ("oqs", "liboqs"):
        hit = ctypes.util.find_library(name)
        if hit:
            found.append(pathlib.Path(hit))
    base = pathlib.Path(os.environ.get("OQS_INSTALL_PATH") or (pathlib.Path.home() / "_oqs"))
    for sub in ("lib", "lib64"):
        for fname in ("liboqs.so", "liboqs.dylib"):
            candidate = base / sub / fname
            if candidate.exists():
                found.append(candidate)
    return found


def _native_liboqs_loadable() -> bool:
    for path in _native_liboqs_paths():
        try:
            ctypes.CDLL(str(path))
        except OSError:
            continue
        return True
    return False


def backend_available() -> bool:
    """True iff liboqs-python imports against an installed native liboqs.

    Never triggers liboqs-python's build-at-first-import: without a loadable
    shared library this returns False before `import oqs` is attempted.
    """
    if not _native_liboqs_loadable():
        return False
    try:
        import oqs  # noqa: F401
    except (ImportError, OSError, RuntimeError, SystemExit):
        # SystemExit: liboqs-python raises it when it cannot load the library.
        return False
    return True


def is_available() -> bool:
    """True iff the ML-DSA backend works AND a keypair is configured."""
    return backend_available() and _load_keypair() is not None


def signing_unavailable_reason() -> str | None:
    """None if a hybrid proof can be signed now, else the reason it cannot.

    The reason goes into the 503 answer of an issuance route that was asked
    for a hybrid proof. It names what is missing, never a key value.
    """
    if not backend_available():
        return "ML-DSA backend unavailable: native liboqs is not installed on the issuer"
    if not public_key_hex_from_env():
        return "ML-DSA key not configured on the issuer"
    if _load_keypair() is None:
        detail = load_error()
        if detail:
            return f"ML-DSA private key could not be loaded on the issuer: {detail}"
        return "ML-DSA private key could not be loaded on the issuer"
    return None


def public_key_hex_from_env() -> str | None:
    """The issuer's own ML-DSA public key, for publishing in its DID document.

    Not a verification input: verifiers read the key from the DID document.
    Returns None when unset or not a well-formed ML-DSA-65 public key.
    """
    pk_hex = os.environ.get("DILITHIUM_PUBLIC_KEY_HEX", "").strip().lower()
    if not pk_hex:
        return None
    try:
        raw = bytes.fromhex(pk_hex)
    except ValueError:
        logger.error("DILITHIUM_PUBLIC_KEY_HEX is not valid hex")
        return None
    if len(raw) != PUBLIC_KEY_BYTES:
        logger.error("DILITHIUM_PUBLIC_KEY_HEX is %d bytes, ML-DSA-65 needs %d",
                     len(raw), PUBLIC_KEY_BYTES)
        return None
    return pk_hex


def public_key_configured() -> bool:
    """True iff the Dilithium public key is configured (env var set).

    Used by the verify policy to determine whether the issuer is PQC-capable.
    Does NOT require the private key (which is only needed for signing) or
    even a working liboqs install — the policy fires whenever the issuer has
    declared a PQC key, independent of KMS availability. Verification of the
    Dilithium leg itself still depends on liboqs being importable.
    """
    return bool(os.environ.get("DILITHIUM_PUBLIC_KEY_HEX", "").strip())


def sign(payload: bytes) -> bytes | None:
    """Sign payload with ML-DSA-65. Returns signature bytes or None.

    None means PQC is not available; the caller MUST then keep the credential
    Ed25519-only (never emit a Dilithium proof that has no real signature).
    """
    keypair = _load_keypair()
    if not keypair:
        return None
    if not backend_available():
        return None
    try:
        import oqs
        sk, _pk = keypair
        signer = oqs.Signature(ALGORITHM, secret_key=sk)
        return signer.sign(payload)
    except Exception as e:
        logger.error("Dilithium signing failed: %s", e)
        return None


def verify(payload: bytes, signature: bytes, public_key: bytes) -> bool:
    """Verify an ML-DSA-65 signature. Returns True/False, never raises.

    The caller checks backend_available() first: without the backend this
    returns False, which a caller must not report as a forged signature.
    """
    if not backend_available():
        return False
    try:
        import oqs
        verifier = oqs.Signature(ALGORITHM)
        return verifier.verify(payload, signature, public_key)
    except Exception as e:
        logger.error("Dilithium verification failed: %s", e)
        return False


def get_public_key_hex() -> str | None:
    """Return the public key of the loaded signing keypair, or None.

    Signing side only. For publishing use public_key_hex_from_env(); for
    verifying use the issuer DID document (app/crypto/hybrid.py).
    """
    keypair = _load_keypair()
    if not keypair:
        return None
    return keypair[1].hex()


def generate_keypair() -> tuple[bytes, bytes]:
    """Generate a fresh ML-DSA-65 keypair. Returns (secret_key, public_key).

    Utility for one-time key generation. The caller is responsible for
    writing the secret key to a secure location (chmod 600 file or KMS);
    it must NEVER be printed to stdout/stderr/logs (security review blocker).
    """
    if not backend_available():
        raise RuntimeError("native liboqs is not installed; see docs/pqc-liboqs-install.md")
    import oqs
    signer = oqs.Signature(ALGORITHM)
    pk = signer.generate_keypair()
    sk = signer.export_secret_key()
    return sk, pk


def clear_cache() -> None:
    """Drop the cached keypair (used during key rotation)."""
    global _cached_keypair, _cache_expiry, _load_error
    _cached_keypair = None
    _cache_expiry = 0
    _load_error = None