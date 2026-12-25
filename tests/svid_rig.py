"""Certificates for the SPIFFE tests: a CA per trust domain, SVIDs issued by it,
and SVIDs that sign themselves. Nothing here reads or writes the repository's
own bundles; `configure` points the app at a temporary directory.
"""
import base64
import datetime

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
from cryptography.x509.oid import NameOID

from app import spiffe_proof

TRUST_DOMAIN = "test.local"


def _name(text):
    return x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, text)])


def _hash_for(key):
    return None if isinstance(key, ed25519.Ed25519PrivateKey) else hashes.SHA256()


def _build(*, key, issuer_key, subject, issuer, ca, uri, days, start_days, key_usage=True, uris=None):
    now = datetime.datetime.now(datetime.UTC)
    uris = [uri] if uris is None else uris
    b = (
        x509.CertificateBuilder()
        .subject_name(_name(subject))
        .issuer_name(_name(issuer))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now + datetime.timedelta(days=start_days))
        .not_valid_after(now + datetime.timedelta(days=start_days + days + 1))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
                       critical=False)
    )
    if uris:
        b = b.add_extension(x509.SubjectAlternativeName(
            [x509.UniformResourceIdentifier(u) for u in uris]), critical=False)
    if key_usage:
        b = b.add_extension(x509.KeyUsage(
            digital_signature=not ca, content_commitment=False, key_encipherment=False,
            data_encipherment=False, key_agreement=False, key_cert_sign=ca, crl_sign=ca,
            encipher_only=False, decipher_only=False), critical=True)
    return b.sign(issuer_key, _hash_for(issuer_key))


class CA:
    """A signing certificate of a trust domain, self-signed or under a parent."""

    def __init__(self, trust_domain=TRUST_DOMAIN, *, name="test-ca", key=None, parent=None,
                 days=30, start_days=-1):
        self.name = name
        self.key = key or ec.generate_private_key(ec.SECP256R1())
        self.cert = _build(key=self.key, issuer_key=parent.key if parent else self.key,
                           subject=name, issuer=parent.name if parent else name, ca=True,
                           uri=f"spiffe://{trust_domain}", days=days, start_days=start_days)

    @property
    def pem(self):
        return to_pem(self.cert)


def to_pem(cert):
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def make_svid(uri, key=None, *, ca=None, days=1, start_days=-1, **kw):
    """(key, PEM). Without `ca` the certificate is signed by its own key."""
    key = key or ec.generate_private_key(ec.SECP256R1())
    cert = _build(key=key, issuer_key=ca.key if ca else key, subject="test",
                  issuer=ca.name if ca else "test-ca", uri=uri, days=days, start_days=start_days,
                  **{"ca": False, **kw})
    return key, to_pem(cert)


def sign(key, message: bytes) -> str:
    """The signature the bind route asks for, by key type."""
    if isinstance(key, ed25519.Ed25519PrivateKey):
        sig = key.sign(message)
    elif isinstance(key, rsa.RSAPrivateKey):
        sig = key.sign(message, padding.PSS(padding.MGF1(hashes.SHA256()), hashes.SHA256.digest_size),
                       hashes.SHA256())
    else:
        h = hashes.SHA384() if isinstance(key.curve, ec.SECP384R1) else hashes.SHA256()
        sig = key.sign(message, ec.ECDSA(h))
    return base64.b64encode(sig).decode()


def sign_pkcs1v15(key, message: bytes) -> str:
    return base64.b64encode(key.sign(message, padding.PKCS1v15(), hashes.SHA256())).decode()


def configure(monkeypatch, directory, bundles):
    """Point the app at `directory`, holding one PEM bundle per trust domain."""
    for trust_domain, cas in bundles.items():
        (directory / f"{trust_domain}.crt").write_text("".join(c.pem for c in cas))
    monkeypatch.setattr(spiffe_proof, "BUNDLE_DIR", directory, raising=False)
