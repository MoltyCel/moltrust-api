"""Proof that the caller controls the key of an X.509-SVID (BIND-CHECK 4).

A SPIFFE binding maps a SPIFFE ID to a did:moltrust. It is accepted only
together with a signature, made with the SVID's private key, over a message
that names the SPIFFE ID, the DID and a nonce this service issued shortly
before. The SVID certificate travels with the request; its URI SAN must be the
SPIFFE ID being bound, and it must be inside its validity window.

The certificate must also chain to a CA of its own trust domain (ops
FIX-ASVS-8, ASVS V9.1.3). Until 23.12.2026 it did not have to: a certificate
the caller had signed itself was enough to bind any SPIFFE ID, of any domain.

Trust bundles
    config/spiffe_trust_bundles/<trust-domain>.crt holds the CA certificates
    of one trust domain, PEM, one after the other. Only that file counts for
    that domain; a CA of one domain never vouches for an ID of another.
    No file means no binding: 422 trust_bundle_missing. A file that cannot be
    used, or whose CAs are all outside their validity window, is 503
    trust_bundle_unreadable. To add a domain, take the CA
    certificates from its operator over a channel that proves who they are and
    commit the file; scripts/check_spiffe_trust_bundles.py reads every one.
    This repository is public, so only a domain whose name may be public goes
    in here.
    `svid` may carry intermediate certificates after the leaf.

Keys and algorithms
    Every certificate in the chain has a P-256, P-384 or RSA key of 2048, 3072
    or 4096 bits. The caller signs with ECDSA/SHA-256 (P-256), ECDSA/SHA-384
    (P-384) or RSA-PSS/SHA-256 with a 32 byte salt. Anything else is refused.

The nonce is an HMAC over (SPIFFE ID, DID, time) with NONCE_SECRET, valid for
NONCE_MAX_AGE seconds, so nothing is stored between challenge and bind.
"""
from __future__ import annotations

import base64
import binascii
import datetime
import errno
import hashlib
import hmac
import pathlib
import re
import time

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.x509.verification import (
    Criticality,
    ExtensionPolicy,
    PolicyBuilder,
    Store,
    VerificationError,
)

from app.error_log import reference

NONCE_MAX_AGE = 300
MAX_PEM_BYTES = 16 * 1024
BUNDLE_DIR = pathlib.Path(__file__).resolve().parents[1] / "config" / "spiffe_trust_bundles"
BUNDLE_SUFFIX = ".crt"

# Curve -> hash the caller signs with.
EC_HASHES = {"secp256r1": hashes.SHA256, "secp384r1": hashes.SHA384}
RSA_BITS = frozenset({2048, 3072, 4096})
SIGNATURE_HELP = ("base64 over the UTF-8 message; ECDSA P-256/SHA-256, ECDSA P-384/SHA-384 "
                  "or RSA-PSS/SHA-256 with a 32 byte salt (RSA 2048, 3072 or 4096)")

_TRUST_DOMAIN = re.compile(r"[a-z0-9][a-z0-9.-]{0,254}")


class SpiffeProofError(ValueError):
    """The proof does not hold. The message names the reason."""
    status = 403
    code = "svid_proof_invalid"


class ChainInvalid(SpiffeProofError):
    """The SVID does not chain to the bundle of its trust domain."""
    code = "svid_chain_invalid"


class TrustBundleMissing(SpiffeProofError):
    """No bundle is configured, so nothing can vouch for the SVID."""
    status = 422
    code = "trust_bundle_missing"


class TrustBundleUnreadable(SpiffeProofError):
    """There is a bundle and it cannot be used: ours to fix, not the caller's."""
    status = 503
    code = "trust_bundle_unreadable"


def binding_message(spiffe_uri: str, did: str, nonce: str) -> bytes:
    return (f"MolTrust SPIFFE Binding\nSPIFFE-ID: {spiffe_uri}\nDID: {did}\n"
            f"Nonce: {nonce}").encode("utf-8")


def _mac(secret: str, spiffe_uri: str, did: str, ts: int) -> str:
    payload = f"spiffe-bind\n{spiffe_uri}\n{did}\n{ts}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()[:32]


def issue_nonce(secret: str, spiffe_uri: str, did: str, now: float | None = None) -> str:
    ts = int(time.time() if now is None else now)
    return f"{ts}.{_mac(secret, spiffe_uri, did, ts)}"


def check_nonce(secret: str, spiffe_uri: str, did: str, nonce: str,
                now: float | None = None) -> None:
    now = time.time() if now is None else now
    try:
        ts_s, mac = nonce.split(".", 1)
        ts = int(ts_s)
    except (AttributeError, ValueError):
        raise SpiffeProofError("nonce is malformed; request one from POST /identity/spiffe/challenge")
    if ts > now + 30 or now - ts > NONCE_MAX_AGE:
        raise SpiffeProofError(f"nonce is expired (valid {NONCE_MAX_AGE} seconds)")
    if not hmac.compare_digest(mac, _mac(secret, spiffe_uri, did, ts)):
        raise SpiffeProofError("nonce was not issued for this SPIFFE ID and DID")


def _uri_sans(cert: x509.Certificate) -> list[str]:
    try:
        ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
    except x509.ExtensionNotFound:
        return []
    return ext.value.get_values_for_type(x509.UniformResourceIdentifier)


def trust_domain_of(spiffe_uri: str) -> str:
    """The trust domain of a workload's SPIFFE ID, which always has a path."""
    domain, slash, path = spiffe_uri.removeprefix("spiffe://").partition("/")
    if not spiffe_uri.startswith("spiffe://") or not _TRUST_DOMAIN.fullmatch(domain):
        raise SpiffeProofError("spiffe_uri has no valid trust domain")
    if not slash or not path:
        raise SpiffeProofError("spiffe_uri has no path; the ID of a trust domain itself cannot be bound")
    return domain


def _check_key(cert: x509.Certificate, what: str) -> None:
    """The certificate's own key is on the list. Refuses what it cannot read."""
    try:
        key = cert.public_key()
    except (UnsupportedAlgorithm, ValueError):
        key = None
    if isinstance(key, ec.EllipticCurvePublicKey):
        found = None if key.curve.name in EC_HASHES else key.curve.name
    elif isinstance(key, rsa.RSAPublicKey):
        ok = key.key_size in RSA_BITS and key.public_numbers().e == 65537
        found = None if ok else f"RSA {key.key_size}, exponent {key.public_numbers().e}"
    else:
        found = "neither EC nor RSA"
    if found:
        raise SpiffeProofError(f"{what} key is not accepted ({found}); use P-256, P-384 or "
                               "RSA 2048, 3072 or 4096 with exponent 65537")


def _is_ca(cert: x509.Certificate) -> bool:
    try:
        return cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    except x509.ExtensionNotFound:
        return False


def in_force(cert: x509.Certificate, at: datetime.datetime) -> bool:
    return cert.not_valid_before_utc <= at <= cert.not_valid_after_utc


def _unusable(trust_domain: str, ref: str) -> TrustBundleUnreadable:
    """The route sends this message: the reason is in the log, under `ref`."""
    return TrustBundleUnreadable(f"the trust bundle for {trust_domain} cannot be used. {ref}")


def load_bundle(trust_domain: str) -> list[x509.Certificate]:
    """The CA certificates of one trust domain. Raises rather than return none."""
    if not _TRUST_DOMAIN.fullmatch(trust_domain):
        raise SpiffeProofError("spiffe_uri has no valid trust domain")
    try:
        pem = (BUNDLE_DIR / f"{trust_domain}{BUNDLE_SUFFIX}").read_bytes()
    except OSError as exc:
        # A trust domain may have 255 characters; with the suffix that is too
        # long for a file name, so there is no bundle under it either.
        if exc.errno in (errno.ENOENT, errno.ENAMETOOLONG):
            raise TrustBundleMissing(
                f"no trust bundle is configured for trust domain {trust_domain}; "
                "an SVID is accepted only if it chains to a configured bundle")
        raise TrustBundleUnreadable(
            f"the trust bundle for {trust_domain} cannot be read ({type(exc).__name__})")
    try:
        certs = x509.load_pem_x509_certificates(pem)
        for cert in certs:
            if not _is_ca(cert):
                raise ValueError("a certificate in it is not a CA")
            if _uri_sans(cert) not in ([], [f"spiffe://{trust_domain}"]):
                raise ValueError("a certificate in it belongs to another trust domain")
            _check_key(cert, "bundle")
    except ValueError as exc:
        # The cause is what scripts/check_spiffe_trust_bundles.py prints.
        raise _unusable(trust_domain, reference("spiffe/load_bundle", exc)) from exc
    return certs


def _leaf_key_usage(_policy, _cert, ku: x509.KeyUsage) -> None:
    if not ku.digital_signature or ku.key_cert_sign or ku.crl_sign:
        raise ValueError("not a leaf: key usage")


def _leaf_basic_constraints(_policy, _cert, bc: x509.BasicConstraints | None) -> None:
    if bc is not None and bc.ca:
        raise ValueError("not a leaf: CA")


# X.509-SVID, sections 4 and 5: a leaf signs messages and issues nothing. The
# extended key usage is a SHOULD there and is not asked for.
_LEAF_POLICY = (
    ExtensionPolicy.permit_all()
    .require_present(x509.SubjectAlternativeName, Criticality.AGNOSTIC, None)
    .require_present(x509.KeyUsage, Criticality.AGNOSTIC, _leaf_key_usage)
    .may_be_present(x509.BasicConstraints, Criticality.AGNOSTIC, _leaf_basic_constraints)
)


def verify_chain(leaf: x509.Certificate, intermediates: list[x509.Certificate],
                 trust_domain: str, at: datetime.datetime) -> x509.Certificate:
    """The bundle certificate the leaf chains to. Raises when there is none."""
    bundle = load_bundle(trust_domain)
    # Without a CA in force no SVID can chain, whoever issued it: ours to renew.
    if not any(in_force(cert, at) for cert in bundle):
        raise _unusable(trust_domain, reference(
            "spiffe/verify_chain", ValueError(f"no CA in it is valid at {at:%Y-%m-%dT%H:%M:%SZ}")))
    verifier = (
        PolicyBuilder().store(Store(bundle)).time(at)
        .extension_policies(ca_policy=ExtensionPolicy.webpki_defaults_ca(), ee_policy=_LEAF_POLICY)
        .build_client_verifier()
    )
    try:
        chain = verifier.verify(leaf, intermediates).chain
    except VerificationError:
        raise ChainInvalid(f"svid does not chain to the trust bundle of {trust_domain}")
    # The verifier looks at the keys that sign certificates, not at the leaf's.
    _check_key(leaf, "svid")
    for cert in chain[1:]:
        _check_key(cert, "svid issuer")
    return chain[-1]


def _verify_signature(key, sig: bytes, msg: bytes) -> None:
    if isinstance(key, ec.EllipticCurvePublicKey):
        key.verify(sig, msg, ec.ECDSA(EC_HASHES[key.curve.name]()))
    else:
        key.verify(sig, msg, padding.PSS(padding.MGF1(hashes.SHA256()), hashes.SHA256.digest_size),
                   hashes.SHA256())


def _fingerprint(cert: x509.Certificate) -> str:
    return hashlib.sha256(cert.public_bytes(Encoding.DER)).hexdigest()


def verify_svid_proof(*, spiffe_uri: str, did: str, nonce: str, svid_pem: str,
                      signature_b64: str, secret: str,
                      now: float | None = None) -> dict:
    """Check nonce, certificate, chain and signature. Returns facts for the
    binding record.

    Raises SpiffeProofError with the reason on any failure; its `status` and
    `code` are what the route answers.
    """
    check_nonce(secret, spiffe_uri, did, nonce, now)
    trust_domain = trust_domain_of(spiffe_uri)
    if not isinstance(svid_pem, str) or not svid_pem.strip():
        raise SpiffeProofError("svid (PEM X.509-SVID certificate) is required")
    if len(svid_pem.encode("utf-8")) > MAX_PEM_BYTES:
        raise SpiffeProofError("svid is too large")
    try:
        cert, *intermediates = x509.load_pem_x509_certificates(svid_pem.encode("utf-8"))
        sans = _uri_sans(cert)
    except ValueError:
        raise SpiffeProofError("svid is not a PEM X.509 certificate")
    # SPIFFE X.509-SVID: exactly one URI SAN, and it is the SPIFFE ID.
    if len(sans) != 1:
        raise SpiffeProofError("svid must carry exactly one URI SAN")
    if sans[0] != spiffe_uri:
        raise SpiffeProofError("svid URI SAN does not match spiffe_uri")
    at = datetime.datetime.fromtimestamp(time.time() if now is None else now, datetime.UTC)
    if at < cert.not_valid_before_utc or at > cert.not_valid_after_utc:
        raise SpiffeProofError("svid is outside its validity window")
    try:
        sig = base64.b64decode(signature_b64 or "", validate=True)
    except (binascii.Error, ValueError):
        raise SpiffeProofError("signature must be base64")
    if not sig:
        raise SpiffeProofError("signature is required")
    root = verify_chain(cert, intermediates, trust_domain, at)
    try:
        _verify_signature(cert.public_key(), sig, binding_message(spiffe_uri, did, nonce))
    except InvalidSignature:
        raise SpiffeProofError("signature does not verify against the svid key")
    return {
        "svid_sha256": _fingerprint(cert),
        "svid_not_after": cert.not_valid_after_utc.isoformat(),
        "trust_root_sha256": _fingerprint(root),
    }
