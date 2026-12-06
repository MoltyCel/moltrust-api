"""
ML-DSA-65 (Dilithium3) post-quantum signing for MolTrust.

Uses liboqs-python (Open Quantum Safe) on top of a native liboqs that is
installed on the host beforehand (docs/pqc-liboqs-install.md). This module
never lets `import oqs` run while the native library is missing: liboqs-python
would otherwise download and compile liboqs at first import, unpinned, on the
API host (ops PQC-LIVE audit, K4). backend_available() checks for the shared
library first and imports oqs only when it is there.

Key storage mirrors the Ed25519 pattern in app/crypto/kms_signer.py:
  - Primary: AWS KMS-encrypted blob  (env: DILITHIUM_PRIVATE_KEY_ENCRYPTED;
    the KMS plaintext is the secret key as hex text, like the Ed25519 key)
  - Fallback (dev only): hex env vars (DILITHIUM_PRIVATE_KEY_HEX +
    DILITHIUM_PUBLIC_KEY_HEX). Disabled when MOLTRUST_ENV=production, the same
    gate the Ed25519 signer uses.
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
import ctypes.util
import pathlib
import time

logger = logging.getLogger("moltrust.crypto.dilithium")

ALGORITHM = "ML-DSA-65"

#: FIPS 204 sizes for ML-DSA-65, used to reject a malformed key before liboqs
#: sees it.
PUBLIC_KEY_BYTES = 1952
SIGNATURE_BYTES = 3309

_cached_keypair = None          # (secret_key_bytes, public_key_bytes) or None
_cache_expiry = 0
_CACHE_TTL = 300                # 5 minutes, matches kms_signer.CACHE_TTL


def _is_production() -> bool:
    return os.environ.get("MOLTRUST_ENV", "").lower() == "production"


def _load_keypair() -> tuple[bytes, bytes] | None:
    """Load the Dilithium keypair. Returns (secret_key, public_key) or None.

    None means "PQC not configured" -> caller falls back to Ed25519-only.
    A configured-but-broken state (e.g. KMS failure) is logged and also
    returns None so issuance degrades safely rather than crashing.
    """
    global _cached_keypair, _cache_expiry

    now = time.time()
    if _cached_keypair is not None and now < _cache_expiry:
        return _cached_keypair

    pk_hex = os.environ.get("DILITHIUM_PUBLIC_KEY_HEX", "").strip()
    if not pk_hex:
        # No public key configured -> PQC is simply off.
        return None

    encrypted = os.environ.get("DILITHIUM_PRIVATE_KEY_ENCRYPTED")
    if encrypted:
        try:
            import boto3
            kms = boto3.client("kms", region_name=os.environ.get("AWS_REGION", "eu-central-1"))
            response = kms.decrypt(
                KeyId=os.environ.get("KMS_KEY_ID"),
                CiphertextBlob=base64.b64decode(encrypted),
            )
            sk_hex = response["Plaintext"].decode("utf-8").strip()
            if not sk_hex:
                logger.error("KMS decrypted to an empty Dilithium secret key")
                return None
            _cached_keypair = (bytes.fromhex(sk_hex), bytes.fromhex(pk_hex))
            _cache_expiry = now + _CACHE_TTL
            return _cached_keypair
        except Exception as e:
            logger.error("Dilithium KMS decryption failed: %s", e)
            return None

    # Plaintext hex fallback — dev/local only, gated off in production.
    if _is_production():
        logger.error(
            "Plaintext DILITHIUM_PRIVATE_KEY_HEX fallback disabled in production"
        )
        return None

    sk_hex = os.environ.get("DILITHIUM_PRIVATE_KEY_HEX", "").strip()
    if not sk_hex:
        logger.error("DILITHIUM_PUBLIC_KEY_HEX set but no private key configured")
        return None

    try:
        _cached_keypair = (bytes.fromhex(sk_hex), bytes.fromhex(pk_hex))
    except ValueError as e:
        logger.error("Dilithium key hex parsing failed: %s", e)
        return None
    _cache_expiry = now + _CACHE_TTL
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
    global _cached_keypair, _cache_expiry
    _cached_keypair = None
    _cache_expiry = 0