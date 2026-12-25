#!/usr/bin/env python3
"""A SPIFFE ID is bound only with an SVID that chains to its trust domain's
bundle (ops FIX-ASVS-8, ASVS V9.1.3).

Until 23.12.2026 POST /identity/spiffe/bind took any certificate that carried
the SPIFFE ID, including one the caller had signed itself.

  behaviour  app/spiffe_proof.py is asked with throwaway certificates: one
             issued by the configured CA is accepted, and one that signed
             itself, one from another CA, one with a weak key and one whose
             trust domain has no bundle are refused; a bundle without a CA in
             force is answered as our fault (503), a trust domain too long for
             a file name as one without a bundle (422)
  bundles    every file in config/spiffe_trust_bundles is named after a trust
             domain, can be used, and holds a CA that is valid today
  writers    every statement that inserts into spiffe_bindings stands in a
             function that calls verify_svid_proof

Reads the repository, no database and no network. Last line is
SPIFFE BINDINGS CHAIN, or the number of problems. Exit 0, 1, and 2 when the
check itself cannot run.

    python -m scripts.check_spiffe_trust_bundles
"""
from __future__ import annotations

import ast
import base64
import contextlib
import datetime
import pathlib
import re
import sys
import tempfile

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app import error_log, spiffe_proof

ROOT = pathlib.Path(__file__).resolve().parents[1]
FOLDERS = ("app", "agents", "scripts", "monitor")
WRITES = re.compile(r"\binsert\s+into\s+(?:public\.)?spiffe_bindings\b", re.I)
DOMAIN = "probe.invalid"
URI = f"spiffe://{DOMAIN}/workload"
DID = "did:moltrust:0000000000000000"
SECRET = "probe"  # signs nothing but the probe's own nonce


def _cert(key, issuer_key, subject: str, issuer: str, uri: str, *, ca: bool, ended: bool = False) -> str:
    day = datetime.timedelta(days=1)
    now = datetime.datetime.now(datetime.UTC) - (3 * day if ended else 0 * day)

    def name(text):
        return x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, text)])

    cert = (
        x509.CertificateBuilder().subject_name(name(subject)).issuer_name(name(issuer))
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - day).not_valid_after(now + day)
        .add_extension(x509.BasicConstraints(ca, None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.UniformResourceIdentifier(uri)]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
                       critical=False)
        .add_extension(x509.KeyUsage(not ca, False, False, False, False, ca, ca, False, False), critical=True)
        .sign(issuer_key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def _answer(key, svid: str, uri: str = URI) -> str:
    """The code the route would answer, or "accepted"."""
    nonce = spiffe_proof.issue_nonce(SECRET, uri, DID)
    sig = key.sign(spiffe_proof.binding_message(uri, DID, nonce), ec.ECDSA(hashes.SHA256()))
    try:
        spiffe_proof.verify_svid_proof(spiffe_uri=uri, did=DID, nonce=nonce, svid_pem=svid,
                                       signature_b64=base64.b64encode(sig).decode(), secret=SECRET)
    except spiffe_proof.SpiffeProofError as exc:
        return f"{exc.status} {exc.code}"
    except Exception as exc:  # noqa: BLE001 - the route would answer 500
        return type(exc).__name__
    return "accepted"


@contextlib.contextmanager
def _bundle_dir(path: pathlib.Path):
    """The app reads its bundles from `path`. Its error log stays quiet: this
    check prints what it finds, and a probe that works is no error."""
    before, was_disabled = spiffe_proof.BUNDLE_DIR, error_log.logger.disabled
    spiffe_proof.BUNDLE_DIR, error_log.logger.disabled = path, True
    try:
        yield
    finally:
        spiffe_proof.BUNDLE_DIR, error_log.logger.disabled = before, was_disabled


def check_behaviour() -> list[str]:
    ca, other, leaf = (ec.generate_private_key(ec.SECP256R1()) for _ in range(3))
    weak = ec.generate_private_key(ec.SECP256K1())
    unknown = "spiffe://no-bundle.invalid/workload"
    expired = "spiffe://expired.invalid/workload"
    too_long = f"spiffe://{'a' * 255}/workload"
    with tempfile.TemporaryDirectory() as tmp, _bundle_dir(pathlib.Path(tmp)):
        (pathlib.Path(tmp) / f"{DOMAIN}{spiffe_proof.BUNDLE_SUFFIX}").write_text(
            _cert(ca, ca, "ca", "ca", f"spiffe://{DOMAIN}", ca=True))
        (pathlib.Path(tmp) / f"expired.invalid{spiffe_proof.BUNDLE_SUFFIX}").write_text(
            _cert(ca, ca, "ca", "ca", "spiffe://expired.invalid", ca=True, ended=True))
        cases = [
            ("an SVID issued by the configured CA", "accepted",
             _answer(leaf, _cert(leaf, ca, "w", "ca", URI, ca=False))),
            ("an SVID that signed itself", "403 svid_chain_invalid",
             _answer(leaf, _cert(leaf, leaf, "ca", "ca", URI, ca=False))),
            ("an SVID from another CA", "403 svid_chain_invalid",
             _answer(leaf, _cert(leaf, other, "w", "ca", URI, ca=False))),
            ("an SVID with a secp256k1 key", "403 svid_proof_invalid",
             _answer(weak, _cert(weak, ca, "w", "ca", URI, ca=False))),
            ("an SVID of a trust domain without a bundle", "422 trust_bundle_missing",
             _answer(leaf, _cert(leaf, ca, "w", "ca", unknown, ca=False), unknown)),
            ("an SVID whose bundle holds only an expired CA", "503 trust_bundle_unreadable",
             _answer(leaf, _cert(leaf, ca, "w", "ca", expired, ca=False), expired)),
            ("an SVID of a trust domain too long for a file name", "422 trust_bundle_missing",
             _answer(leaf, _cert(leaf, ca, "w", "ca", too_long, ca=False), too_long)),
        ]
    return [f"{what}: {got}, expected {want}" for what, want, got in cases if got != want]


def check_bundles(folder: pathlib.Path) -> list[str]:
    if not folder.is_dir():
        return [f"{folder.name}: directory not found"]
    problems = []
    now = datetime.datetime.now(datetime.UTC)
    with _bundle_dir(folder):
        for p in sorted(folder.iterdir()):
            if p.name == ".gitkeep":
                continue
            if p.suffix != spiffe_proof.BUNDLE_SUFFIX:
                problems.append(f"{p.name}: not a {spiffe_proof.BUNDLE_SUFFIX} file, the app never reads it")
                continue
            try:
                certs = spiffe_proof.load_bundle(p.stem)
            except spiffe_proof.SpiffeProofError as exc:
                # The operator gets the reason; the error's own message is the API's answer.
                problems.append(f"{p.name}: {exc.__cause__ or exc}")
                continue
            if not any(spiffe_proof.in_force(c, now) for c in certs):
                problems.append(f"{p.name}: no CA in it is valid today")
    return problems


def check_writers(rel: str, source: str) -> list[str]:
    tree = ast.parse(source)
    proved = set()
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            calls = {getattr(c.func, "attr", getattr(c.func, "id", ""))
                     for c in ast.walk(fn) if isinstance(c, ast.Call)}
            if "verify_svid_proof" in calls:
                proved |= {id(n) for n in ast.walk(fn)}
    return [f"{rel}:{n.lineno}: writes spiffe_bindings without verify_svid_proof"
            for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and WRITES.search(n.value) and id(n) not in proved]


def check_tree(root: pathlib.Path) -> list[str]:
    problems, writers = [], 0
    for folder in FOLDERS:
        for p in sorted((root / folder).rglob("*.py")):
            source = p.read_text(encoding="utf-8")
            if WRITES.search(source):
                writers += 1
                problems += check_writers(p.relative_to(root).as_posix(), source)
    if not writers:
        problems.append("no statement writes spiffe_bindings; the search is blind")
    return problems


def main() -> int:
    try:
        problems = check_behaviour() + check_bundles(spiffe_proof.BUNDLE_DIR) + check_tree(ROOT)
    except (OSError, SyntaxError, ValueError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    for p in problems:
        print(f"  {p}")
    print(len(problems) if problems else "SPIFFE BINDINGS CHAIN")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
