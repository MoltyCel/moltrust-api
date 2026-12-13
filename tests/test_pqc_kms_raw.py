"""PQC-KMS-RAW: the ML-DSA-65 secret key goes through KMS as raw bytes.

Decision Lars 09.12.2026 ("Rohbytes"). The secret key is 4032 bytes
(liboqs 0.16.0, OQS_SIG_ml_dsa_65_length_secret_key); as hex text it is 8064
bytes, over the 4096-byte plaintext limit of KMS Encrypt. Before this change
the loader decoded the KMS plaintext as hex and the generator and the doc
encrypted the hex file, so no production key could ever be loaded.

What these tests hold:

- round trip: generate -> size check -> `aws kms encrypt fileb://...` (the
  aws call is mocked, everything before it is real) -> plaintext removed ->
  KMS decrypt (boto3 mocked) -> raw 4032 bytes loaded -> hybrid credential
  signed and verified against the issuer DID document;
- wrong length from KMS is refused with the length in the reason, and a
  hybrid request then fails with 503 instead of an Ed25519-only credential;
- a hex remnant (hex text in KMS, even at exactly 4032 bytes) is refused, not
  decoded, and production never falls back to DILITHIUM_PRIVATE_KEY_HEX;
- the generator checks the size before the aws call and removes the
  plaintext on every failure.

The ML-DSA backend is a deterministic stand-in by default (CI has no native
liboqs). Where liboqs is installed the round trip also runs against it.
"""
import base64
import importlib
import json
import os
import pathlib
import stat
import subprocess
import sys
import types

import pytest
from nacl.signing import SigningKey

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import generate_dilithium_keys as gen  # noqa: E402

GOLDEN = ROOT / "tests" / "vectors" / "pqc_w2_ed25519_default.json"
SK_BYTES = 4032
PK_BYTES = 1952
SIG_BYTES = 3309
_ENV = ("DILITHIUM_PRIVATE_KEY_HEX", "DILITHIUM_PUBLIC_KEY_HEX",
        "DILITHIUM_PRIVATE_KEY_ENCRYPTED", "PQC_ENFORCE", "MOLTRUST_ENV", "KMS_KEY_ID")


# ---------------------------------------------------------------------------
# fixtures and stand-ins
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    for k in _ENV:
        monkeypatch.delenv(k, raising=False)
    old_umask = os.umask(0o022)
    os.umask(old_umask)
    import app.crypto.dilithium as dilithium
    importlib.reload(dilithium)
    import app.crypto.hybrid as hybrid
    importlib.reload(hybrid)
    import app.crypto.issuer_did as issuer_did
    importlib.reload(issuer_did)
    yield
    os.umask(old_umask)
    importlib.reload(dilithium)
    importlib.reload(hybrid)
    importlib.reload(issuer_did)


def _fake_oqs_module():
    """Deterministic stand-in with liboqs' sizes. The secret key carries the
    public key in its first 1952 bytes so verify() needs only the public key."""
    import hashlib

    class Signature:
        def __init__(self, alg, secret_key=None):
            assert alg == "ML-DSA-65"
            self._sk = secret_key

        def generate_keypair(self):
            pk = os.urandom(PK_BYTES)
            self._sk = pk + os.urandom(SK_BYTES - PK_BYTES)
            return pk

        def export_secret_key(self):
            return self._sk

        @staticmethod
        def _sig(pk, msg):
            out = b""
            i = 0
            while len(out) < SIG_BYTES:
                out += hashlib.sha512(pk + msg + i.to_bytes(4, "big")).digest()
                i += 1
            return out[:SIG_BYTES]

        def sign(self, msg):
            assert len(self._sk) == SK_BYTES
            return self._sig(self._sk[:PK_BYTES], msg)

        def verify(self, msg, sig, pk):
            return sig == self._sig(pk, msg)

    mod = types.ModuleType("oqs")
    mod.Signature = Signature
    return mod


def _real_backend():
    import app.crypto.dilithium as d
    return d.backend_available()


@pytest.fixture(params=["stub", "real_liboqs"])
def backend(request, monkeypatch):
    from app.crypto import dilithium
    if request.param == "real_liboqs":
        if not _real_backend():
            pytest.skip("native liboqs not installed here")
        return "real"
    monkeypatch.setitem(sys.modules, "oqs", _fake_oqs_module())
    monkeypatch.setattr(dilithium, "backend_available", lambda: True)
    return "stub"


class FakeKms:
    """Stands in for KMS on both sides: the aws CLI (Encrypt) and boto3 (Decrypt).

    The 'ciphertext' is an opaque token; the plaintext is kept here, as KMS
    would. Records what the CLI was given."""

    def __init__(self, decrypt_plaintext=None):
        self.store = {}
        self.cli_calls = []
        self.seen_file = None
        self.decrypt_plaintext = decrypt_plaintext

    def runner(self, cmd, **kw):
        self.cli_calls.append(cmd)
        assert cmd[:3] == ["aws", "kms", "encrypt"]
        src = cmd[cmd.index("--plaintext") + 1]
        assert src.startswith("fileb://"), "the binary file must go as fileb://"
        path = src[len("fileb://"):]
        st = os.stat(path)
        self.seen_file = {"size": st.st_size, "mode": stat.S_IMODE(st.st_mode)}
        data = pathlib.Path(path).read_bytes()
        if len(data) > 4096:
            return subprocess.CompletedProcess(cmd, 254, "", "ValidationException: Plaintext too long")
        token = base64.b64encode(os.urandom(48)).decode()
        self.store[token] = data
        return subprocess.CompletedProcess(cmd, 0, token + "\n", "")

    def boto3_module(self):
        kms = self

        class Client:
            def decrypt(self, KeyId=None, CiphertextBlob=None):
                if kms.decrypt_plaintext is not None:
                    return {"Plaintext": kms.decrypt_plaintext}
                token = base64.b64encode(CiphertextBlob).decode()
                return {"Plaintext": kms.store[token]}

        mod = types.ModuleType("boto3")
        mod.client = lambda name, region_name=None: Client()
        return mod


def _golden_input():
    vc = json.loads(GOLDEN.read_text())
    vc.pop("proof")
    return vc


def _ed_key():
    return SigningKey(bytes(range(32)))


def _configure_kms_env(monkeypatch, kms, blob, pk_hex):
    monkeypatch.setitem(sys.modules, "boto3", kms.boto3_module())
    monkeypatch.setenv("MOLTRUST_ENV", "production")
    monkeypatch.setenv("KMS_KEY_ID", "alias/test-only")
    monkeypatch.setenv("DILITHIUM_PUBLIC_KEY_HEX", pk_hex)
    monkeypatch.setenv("DILITHIUM_PRIVATE_KEY_ENCRYPTED", blob)


# ---------------------------------------------------------------------------
# K4 round trip: generate, encrypt (mocked at the aws call), load, sign
# ---------------------------------------------------------------------------

def test_round_trip_generate_encrypt_load_sign(backend, tmp_path, monkeypatch, capsys):
    from app.crypto import dilithium, hybrid, issuer_did
    kms = FakeKms()
    out = tmp_path / "keys"

    rc = gen.main(["--out-dir", str(out), "--kms-key-id", "alias/test-only"], runner=kms.runner)
    assert rc == 0, capsys.readouterr().err

    # what went into KMS: the raw binary file, 4032 bytes, 0600, via fileb://
    assert len(kms.cli_calls) == 1
    assert kms.seen_file == {"size": SK_BYTES, "mode": 0o600}
    # plaintext gone, ciphertext there
    assert not (out / gen.SECRET_FILE).exists()
    blob = (out / gen.ENCRYPTED_FILE).read_text().strip()
    assert stat.S_IMODE((out / gen.ENCRYPTED_FILE).stat().st_mode) == 0o600
    pk_hex = capsys.readouterr().out.strip().split("DILITHIUM_PUBLIC_KEY_HEX=")[1]
    assert len(bytes.fromhex(pk_hex)) == PK_BYTES

    # load in production through KMS: raw bytes, no hex
    _configure_kms_env(monkeypatch, kms, blob, pk_hex)
    dilithium.clear_cache()
    keypair = dilithium._load_keypair()
    assert keypair is not None, dilithium.load_error()
    assert len(keypair[0]) == SK_BYTES
    assert dilithium.signing_unavailable_reason() is None

    # sign a hybrid credential and verify it against the published DID document
    vc = hybrid.dual_sign(_golden_input(), _ed_key(), hybrid=True)
    assert isinstance(vc["proof"], list) and len(vc["proof"]) == 2
    doc = issuer_did.build_issuer_did_document()
    result = hybrid.verify_proof(vc, _ed_key().verify_key, issuer_did_document=doc)
    assert result["valid"] is True, result


# ---------------------------------------------------------------------------
# K2 loader: exactly 4032 raw bytes, anything else is an error with a reason
# ---------------------------------------------------------------------------

def _load_with_plaintext(monkeypatch, plaintext):
    from app.crypto import dilithium
    kms = FakeKms(decrypt_plaintext=plaintext)
    _configure_kms_env(monkeypatch, kms, base64.b64encode(b"opaque").decode(), "ab" * PK_BYTES)
    dilithium.clear_cache()
    return dilithium._load_keypair()


@pytest.mark.parametrize("n", [0, 1, 2016, 4031, 4033, 4096])
def test_wrong_length_is_refused_with_reason(monkeypatch, n):
    from app.crypto import dilithium, hybrid
    # bytes 0x80.. are never hex text, so only the length can be the reason
    plaintext = bytes([0x80 + (i % 0x7f) for i in range(n)])
    assert _load_with_plaintext(monkeypatch, plaintext) is None
    err = dilithium.load_error()
    assert f"is {n} bytes" in err and "4032" in err, err
    # opt-in set: 503 with that reason, never an Ed25519-only credential
    monkeypatch.setattr(dilithium, "backend_available", lambda: True)
    assert f"is {n} bytes" in dilithium.signing_unavailable_reason()
    cred = _golden_input()
    with pytest.raises(hybrid.HybridUnavailable) as exc:
        hybrid.dual_sign(cred, _ed_key(), hybrid=True)
    assert f"is {n} bytes" in exc.value.reason
    assert "proof" not in cred


def test_exact_length_raw_is_accepted(monkeypatch):
    from app.crypto import dilithium
    raw = bytes([0x80 + (i % 0x7f) for i in range(SK_BYTES)])
    keypair = _load_with_plaintext(monkeypatch, raw)
    assert keypair is not None and keypair[0] == raw
    assert dilithium.load_error() is None


@pytest.mark.parametrize("plaintext", [
    # hex text that happens to be exactly 4032 bytes (hex of 2016 bytes):
    # a length check alone would take it as a key
    ("cd" * 2016).encode(),
    ("CD" * 2016).encode(),
    # the old flow's file: hex of the full key plus newline (8065 bytes)
    (("ab" * SK_BYTES) + "\n").encode(),
    # a truncated hex remnant
    ("0f" * 100).encode(),
], ids=["hex-4032", "HEX-4032", "hex-8065-newline", "hex-remnant-200"])
def test_hex_remnant_is_refused_not_decoded(monkeypatch, plaintext):
    from app.crypto import dilithium
    assert _load_with_plaintext(monkeypatch, plaintext) is None
    assert "hex text" in dilithium.load_error(), dilithium.load_error()


def test_production_never_falls_back_to_hex_env(monkeypatch):
    """KMS returns a bad key and a valid hex key sits in the environment:
    the KMS path fails and the hex variable is not read."""
    from app.crypto import dilithium
    monkeypatch.setenv("DILITHIUM_PRIVATE_KEY_HEX", "11" * SK_BYTES)
    assert _load_with_plaintext(monkeypatch, b"\x80" * 10) is None
    assert "is 10 bytes" in dilithium.load_error()


def test_kms_unset_in_production_refuses_hex_env(monkeypatch):
    from app.crypto import dilithium
    monkeypatch.setenv("MOLTRUST_ENV", "production")
    monkeypatch.setenv("DILITHIUM_PUBLIC_KEY_HEX", "ab" * PK_BYTES)
    monkeypatch.setenv("DILITHIUM_PRIVATE_KEY_HEX", "11" * SK_BYTES)
    assert dilithium._load_keypair() is None
    assert "disabled in production" in dilithium.load_error()


def test_kms_error_is_refused_without_fallback(monkeypatch):
    from app.crypto import dilithium
    try:
        from botocore.exceptions import ClientError
    except ImportError:
        exc_mod = types.ModuleType("botocore.exceptions")

        class ClientError(Exception):
            def __init__(self, *a, **kw):
                super().__init__("AccessDenied")

        class BotoCoreError(Exception):
            pass
        exc_mod.ClientError, exc_mod.BotoCoreError = ClientError, BotoCoreError
        monkeypatch.setitem(sys.modules, "botocore", types.ModuleType("botocore"))
        monkeypatch.setitem(sys.modules, "botocore.exceptions", exc_mod)

    class Client:
        def decrypt(self, **kw):
            raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": "x"}}, "Decrypt")

    boto3 = types.ModuleType("boto3")
    boto3.client = lambda *a, **kw: Client()
    monkeypatch.setitem(sys.modules, "boto3", boto3)
    monkeypatch.setenv("DILITHIUM_PUBLIC_KEY_HEX", "ab" * PK_BYTES)
    monkeypatch.setenv("DILITHIUM_PRIVATE_KEY_ENCRYPTED", base64.b64encode(b"opaque").decode())
    monkeypatch.setenv("DILITHIUM_PRIVATE_KEY_HEX", "11" * SK_BYTES)  # dev env, still not read
    assert dilithium._load_keypair() is None
    assert "KMS decryption failed (ClientError)" in dilithium.load_error()


def test_dev_hex_fallback_checks_length_too(monkeypatch):
    from app.crypto import dilithium
    monkeypatch.setenv("DILITHIUM_PUBLIC_KEY_HEX", "ab" * PK_BYTES)
    monkeypatch.setenv("DILITHIUM_PRIVATE_KEY_HEX", "11" * 100)
    assert dilithium._load_keypair() is None
    assert "is 100 bytes" in dilithium.load_error()
    monkeypatch.setenv("DILITHIUM_PRIVATE_KEY_HEX", "11" * SK_BYTES)
    dilithium.clear_cache()
    assert dilithium._load_keypair() is not None


# ---------------------------------------------------------------------------
# K3 generator: binary file, umask 077, size check before the call, cleanup
# ---------------------------------------------------------------------------

def _plant_secret(out, size):
    out.mkdir(mode=0o700, exist_ok=True)
    gen.write_secret_file(str(out / gen.SECRET_FILE), b"\x80" * size)


@pytest.mark.parametrize("size", [4031, 4033, 8064])
def test_size_check_runs_before_kms_and_removes_plaintext(tmp_path, size):
    kms = FakeKms()
    _plant_secret(tmp_path, size)
    with pytest.raises(gen.SizeCheckError):
        gen.encrypt_and_shred("alias/test-only", str(tmp_path), runner=kms.runner)
    assert kms.cli_calls == [], "aws must not be called when the size is wrong"
    assert not (tmp_path / gen.SECRET_FILE).exists()
    assert not (tmp_path / gen.ENCRYPTED_FILE).exists()


@pytest.mark.parametrize("failure", ["exit-code", "empty-output", "missing-cli", "interrupt"])
def test_kms_failure_removes_plaintext(tmp_path, failure):
    _plant_secret(tmp_path, SK_BYTES)

    def runner(cmd, **kw):
        if failure == "exit-code":
            return subprocess.CompletedProcess(cmd, 255, "", "AccessDeniedException")
        if failure == "empty-output":
            return subprocess.CompletedProcess(cmd, 0, "None\n", "")
        if failure == "missing-cli":
            raise FileNotFoundError("aws")
        raise KeyboardInterrupt

    expected = KeyboardInterrupt if failure == "interrupt" else (gen.KmsEncryptError, OSError)
    with pytest.raises(expected):
        gen.encrypt_and_shred("alias/test-only", str(tmp_path), runner=runner)
    assert not (tmp_path / gen.SECRET_FILE).exists()
    assert not (tmp_path / gen.ENCRYPTED_FILE).exists()


def test_main_exit_code_on_kms_failure(backend, tmp_path, capsys):
    def runner(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 255, "", "AccessDeniedException")
    out = tmp_path / "keys"
    rc = gen.main(["--out-dir", str(out), "--kms-key-id", "alias/test-only"], runner=runner)
    assert rc == gen.EXIT_KMS
    assert "plaintext removed" in capsys.readouterr().err
    assert not (out / gen.SECRET_FILE).exists()


def test_without_kms_writes_binary_0600_under_umask_077(backend, tmp_path, capsys):
    out = tmp_path / "keys"
    assert gen.main(["--out-dir", str(out)]) == 0
    sk_file = out / gen.SECRET_FILE
    assert sk_file.stat().st_size == SK_BYTES
    assert stat.S_IMODE(sk_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(out.stat().st_mode) == 0o700
    # umask 077 holds for every file the run created, the public one too
    assert stat.S_IMODE((out / gen.PUBLIC_FILE).stat().st_mode) == 0o600
    # never on stdout or stderr, in any encoding. The head of an ML-DSA secret
    # key repeats public material (rho is the first 32 bytes of both halves,
    # and the stub carries the whole public key), so the probe windows start
    # past the public key's length.
    captured = capsys.readouterr()
    sk = sk_file.read_bytes()
    printed = captured.out + captured.err
    assert sk[PK_BYTES:PK_BYTES + 32].hex() not in printed
    b64 = base64.b64encode(sk).decode()
    start = (PK_BYTES // 3) * 4 + 4
    assert b64[start:start + 64] not in printed
    # a second run must not overwrite the key
    assert gen.main(["--out-dir", str(out)]) == gen.EXIT_SETUP
    assert sk_file.read_bytes() == sk


def test_generator_without_native_liboqs_writes_nothing(tmp_path, monkeypatch):
    from app.crypto import dilithium
    monkeypatch.setattr(dilithium, "backend_available", lambda: False)
    out = tmp_path / "keys"
    assert gen.main(["--out-dir", str(out), "--kms-key-id", "alias/x"],
                    runner=lambda *a, **k: pytest.fail("aws called")) == gen.EXIT_SETUP
    assert not (out / gen.SECRET_FILE).exists()
