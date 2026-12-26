"""PQC-LIVE-W2: hybrid proof on request only, and every consumer takes both forms.

Decision "Weg 2", Lars 06.12.2026: Ed25519 stays the default proof; the hybrid
proof (Ed25519 + ML-DSA-65) is issued only when the caller asks for it. The
audit (docs/pqc-rollout-audit.md, K2) found six consumers that fail on a
hybrid credential and a verifier that needed the ML-DSA *private* key to check
one. This file holds the tests for the acceptance criteria:

- K5 Schweigeprobe: without the request the credential is the same whether or
  not ML-DSA keys are configured. Until ops FIX-NACHWEIS-FORMAT-1223 it was
  byte-identical to tests/vectors/pqc_w2_ed25519_default.json, generated from
  origin/main cc176dbe; since then it carries an eddsa-jcs-2022 proof, and the
  file stands for the credentials issued before, which keep verifying. With
  the request and no way to sign the ML-DSA leg: HybridUnavailable with a
  reason, never an Ed25519-only credential.
- K3 verify-only: the ML-DSA key comes from the issuer DID document. Audit
  configurations A (no DILITHIUM_* at all), B (public key only) and C
  (Ed25519-only verifier that drops the second proof).
- K4 consumers: verify_anchor.py, confirm-anchor.js, agent/ambassador.py,
  scripts/credentials_verify.py, each with an Ed25519-only and a hybrid
  credential. mt_endorse_agent and moltrust-sdk live in their own repositories
  (moltrust-mcp-server #35, moltrust-sdk #6).

The stubbed tests run everywhere. The `real_liboqs` tests sign and verify with
the native library and run where it is installed (OQS_INSTALL_PATH or the
system library path); CI has none and skips them.
"""
import copy
import importlib
import json
import os
import pathlib
import shutil
import subprocess
import sys

import pytest
from nacl.signing import SigningKey

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

GOLDEN = ROOT / "tests" / "vectors" / "pqc_w2_ed25519_default.json"
ISSUER = "did:web:api.moltrust.ch"
FAKE_PK_HEX = "ab" * 1952
FAKE_SIG = b"\x01" * 3309
_DIL_ENV = ("DILITHIUM_PRIVATE_KEY_HEX", "DILITHIUM_PUBLIC_KEY_HEX",
            "DILITHIUM_PRIVATE_KEY_ENCRYPTED")


@pytest.fixture(autouse=True)
def _fresh_crypto(monkeypatch):
    """Clean env and freshly loaded modules, so stubs never leak between tests."""
    for k in _DIL_ENV + ("PQC_ENFORCE", "MOLTRUST_ENV"):
        monkeypatch.delenv(k, raising=False)
    import app.crypto.dilithium as dilithium
    importlib.reload(dilithium)
    import app.crypto.hybrid as hybrid
    importlib.reload(hybrid)
    import app.crypto.issuer_did as issuer_did
    importlib.reload(issuer_did)
    yield
    importlib.reload(dilithium)
    importlib.reload(hybrid)
    importlib.reload(issuer_did)


def _golden_input():
    vc = json.loads(GOLDEN.read_text())
    vc.pop("proof")
    return vc


def _key():
    return SigningKey(bytes(range(32)))


def _doc(pk_hex=FAKE_PK_HEX, *, relative=False, in_assertion=True, vm_type=None):
    vm_id = "#key-dilithium" if relative else f"{ISSUER}#key-dilithium"
    doc = {"id": ISSUER, "verificationMethod": [], "assertionMethod": [f"{ISSUER}#key-ed25519"]}
    if pk_hex:
        doc["verificationMethod"].append({
            "id": vm_id, "type": vm_type or "DilithiumVerificationKey2026",
            "controller": ISSUER, "publicKeyHex": pk_hex})
        if in_assertion:
            doc["assertionMethod"].append(vm_id)
    return doc


def _stub_backend(monkeypatch, *, backend=True, keys=True, verify_result=True, seen=None):
    """Stub the ML-DSA backend. `seen` collects the public keys verify() got."""
    from app.crypto import dilithium
    monkeypatch.setattr(dilithium, "backend_available", lambda: backend)
    monkeypatch.setattr(dilithium, "_load_keypair",
                        lambda: (b"\x00" * 4032, bytes.fromhex(FAKE_PK_HEX)) if keys else None)
    if keys:
        monkeypatch.setenv("DILITHIUM_PUBLIC_KEY_HEX", FAKE_PK_HEX)
    monkeypatch.setattr(dilithium, "sign", lambda payload: FAKE_SIG if (backend and keys) else None)

    def _verify(payload, sig, pk):
        if seen is not None:
            seen.append(pk)
        return verify_result
    monkeypatch.setattr(dilithium, "verify", _verify)


def _hybrid_vc(monkeypatch):
    from app.crypto import hybrid
    _stub_backend(monkeypatch)
    return hybrid.dual_sign(_golden_input(), _key(), hybrid=True)


# ---------------------------------------------------------------------------
# K5: opt-in and Schweigeprobe
# ---------------------------------------------------------------------------

def test_default_is_the_same_with_and_without_keys_configured(monkeypatch):
    """Keys and backend present, no request: still the Ed25519 credential."""
    from app.crypto import hybrid
    without_keys = hybrid.dual_sign(_golden_input(), _key())
    assert without_keys["proof"]["cryptosuite"] == "eddsa-jcs-2022"
    _stub_backend(monkeypatch)
    assert hybrid.dual_sign(_golden_input(), _key()) == without_keys
    assert hybrid.dual_sign(_golden_input(), _key(), hybrid=False) == without_keys


def test_the_ed25519_leg_of_a_hybrid_credential_is_unchanged(monkeypatch):
    """Rebuilt here the way it was signed before FIX-NACHWEIS-FORMAT-1223."""
    import jcs
    vc = _hybrid_vc(monkeypatch)
    skeleton = {**vc, "proof": [{**p, "proofValue": ""} for p in vc["proof"]]}
    assert vc["proof"][0]["proofValue"] == _key().sign(jcs.canonicalize(skeleton)).signature.hex()


def test_hybrid_on_request_carries_both_proofs(monkeypatch):
    vc = _hybrid_vc(monkeypatch)
    assert [p["type"] for p in vc["proof"]] == ["Ed25519Signature2020", "DilithiumSignature2026"]
    assert vc["proof"][1]["verificationMethod"] == f"{ISSUER}#key-dilithium"
    assert vc["proof"][1]["proofValue"] == FAKE_SIG.hex()


@pytest.mark.parametrize("backend,keys,reason", [
    (False, True, "native liboqs is not installed"),
    (True, False, "ML-DSA key not configured"),
])
def test_hybrid_request_without_backend_or_key_is_refused_with_reason(monkeypatch, backend, keys, reason):
    from app.crypto import hybrid
    _stub_backend(monkeypatch, backend=backend, keys=keys)
    if not keys:
        monkeypatch.delenv("DILITHIUM_PUBLIC_KEY_HEX", raising=False)
    cred = _golden_input()
    with pytest.raises(hybrid.HybridUnavailable) as exc:
        hybrid.dual_sign(cred, _key(), hybrid=True)
    assert reason in exc.value.reason
    assert "proof" not in cred, "nothing may be signed when the request cannot be honoured"


def test_private_key_unloadable_is_refused(monkeypatch):
    from app.crypto import hybrid, dilithium
    _stub_backend(monkeypatch)
    monkeypatch.setattr(dilithium, "_load_keypair", lambda: None)
    with pytest.raises(hybrid.HybridUnavailable) as exc:
        hybrid.dual_sign(_golden_input(), _key(), hybrid=True)
    assert "private key could not be loaded" in exc.value.reason


def test_signing_failure_after_check_is_refused_not_downgraded(monkeypatch):
    from app.crypto import hybrid, dilithium
    _stub_backend(monkeypatch)
    monkeypatch.setattr(dilithium, "sign", lambda payload: None)
    with pytest.raises(hybrid.HybridUnavailable):
        hybrid.dual_sign(_golden_input(), _key(), hybrid=True)


def test_issue_credential_threads_the_request(monkeypatch):
    import app.credentials as credentials
    importlib.reload(credentials)
    monkeypatch.setattr(credentials, "get_signing_key", _key)
    _stub_backend(monkeypatch)
    plain = credentials.issue_credential("did:moltrust:0123456789abcdef", "AgentTrustCredential", {})
    assert isinstance(plain["proof"], dict)
    assert plain["@context"][1].endswith("/contexts/trust/v2")
    both = credentials.issue_credential("did:moltrust:0123456789abcdef", "AgentTrustCredential", {},
                                        hybrid=True)
    assert isinstance(both["proof"], list) and len(both["proof"]) == 2
    assert both["@context"][1].endswith("/contexts/trust/v1")


def test_backend_check_never_imports_oqs_without_native_library(monkeypatch):
    """liboqs-python builds liboqs at first import when the library is missing
    (audit K4). The guard must stop before `import oqs`."""
    from app.crypto import dilithium
    import builtins
    monkeypatch.setattr(dilithium, "_native_liboqs_loadable", lambda: False)
    real_import = builtins.__import__

    def guarded(name, *a, **kw):
        if name == "oqs" or name.startswith("oqs."):
            raise AssertionError("import oqs attempted without native liboqs")
        return real_import(name, *a, **kw)
    monkeypatch.setattr(builtins, "__import__", guarded)
    monkeypatch.delitem(sys.modules, "oqs", raising=False)
    assert dilithium.backend_available() is False
    assert dilithium.is_available() is False
    assert dilithium.sign(b"x") is None
    assert dilithium.verify(b"x", b"y", b"z") is False
    assert "native liboqs" in dilithium.signing_unavailable_reason()


# ---------------------------------------------------------------------------
# K3: the ML-DSA key comes from the issuer DID document
# ---------------------------------------------------------------------------

def test_key_from_did_document_absolute_and_relative():
    from app.crypto import hybrid
    vm = f"{ISSUER}#key-dilithium"
    assert hybrid.ml_dsa_public_key_from_did_document(_doc(), vm) == bytes.fromhex(FAKE_PK_HEX)
    assert hybrid.ml_dsa_public_key_from_did_document(_doc(relative=True), vm) == bytes.fromhex(FAKE_PK_HEX)


@pytest.mark.parametrize("doc", [
    None, {}, _doc(None), _doc(in_assertion=False), _doc(vm_type="Ed25519VerificationKey2020"),
    _doc("ab" * 32), _doc("zz" * 1952), {**_doc(), "id": "did:web:attacker.example"},
])
def test_key_from_did_document_refuses_anything_else(doc):
    from app.crypto import hybrid
    assert hybrid.ml_dsa_public_key_from_did_document(doc, f"{ISSUER}#key-dilithium") is None


def test_config_a_no_dilithium_env_verifies_with_did_document_key(monkeypatch):
    """A: the verifying process has no DILITHIUM_* variable at all."""
    from app.crypto import hybrid
    vc = _hybrid_vc(monkeypatch)
    for k in _DIL_ENV:
        monkeypatch.delenv(k, raising=False)
    seen = []
    _stub_backend(monkeypatch, keys=False, seen=seen)
    result = hybrid.verify_proof(vc, _key().verify_key, issuer_did_document=_doc())
    assert result["valid"] is True, result
    assert result["pqc_policy"] == "satisfied"
    assert seen == [bytes.fromhex(FAKE_PK_HEX)]


def test_config_b_public_key_in_env_is_not_what_verifies(monkeypatch):
    """B: public key only, no private key. The DID document decides, also when
    the environment names a different key."""
    from app.crypto import hybrid
    vc = _hybrid_vc(monkeypatch)
    seen = []
    _stub_backend(monkeypatch, keys=False, seen=seen)
    monkeypatch.setenv("DILITHIUM_PUBLIC_KEY_HEX", "cd" * 1952)
    result = hybrid.verify_proof(vc, _key().verify_key, issuer_did_document=_doc())
    assert result["valid"] is True, result
    assert seen == [bytes.fromhex(FAKE_PK_HEX)]


def test_config_c_dropping_the_second_proof_fails(monkeypatch):
    """C: an Ed25519-only verifier that drops the ML-DSA proof. By design the
    Ed25519 leg was signed over the two-proof skeleton and fails alone."""
    from app.crypto import hybrid
    vc = _hybrid_vc(monkeypatch)
    stripped = copy.deepcopy(vc)
    stripped["proof"] = vc["proof"][0]
    result = hybrid.verify_proof(stripped, _key().verify_key, issuer_did_document=None)
    assert result["valid"] is False
    assert result["checks"][0]["type"] == "Ed25519" and result["checks"][0]["valid"] is False


def test_hybrid_without_did_document_or_key_fails(monkeypatch):
    from app.crypto import hybrid
    vc = _hybrid_vc(monkeypatch)
    for doc, msg in ((None, "not supplied"), (_doc(None), "publishes no ML-DSA-65 key")):
        result = hybrid.verify_proof(vc, _key().verify_key, issuer_did_document=doc)
        assert result["valid"] is False
        assert msg in result["error"]
        assert "unavailable" not in result


def test_verifier_without_backend_reports_unavailable_not_forged(monkeypatch):
    from app.crypto import hybrid
    vc = _hybrid_vc(monkeypatch)
    _stub_backend(monkeypatch, backend=False, keys=False)
    result = hybrid.verify_proof(vc, _key().verify_key, issuer_did_document=_doc())
    assert result["valid"] is False
    assert "native liboqs" in result["unavailable"]
    dil = [c for c in result["checks"] if c["type"] == "Dilithium"][0]
    assert dil["unavailable"] is True
    ed = [c for c in result["checks"] if c["type"] == "Ed25519"][0]
    assert ed["valid"] is True


def test_ed25519_only_from_issuer_with_published_key_is_plain_valid(monkeypatch):
    from app.crypto import hybrid
    vc = hybrid.dual_sign(_golden_input(), _key())
    result = hybrid.verify_proof(vc, _key().verify_key, issuer_did_document=_doc())
    assert result["valid"] is True
    assert result.get("pqc_policy") is None


def test_issuer_did_document_publishes_key_from_public_half_alone(monkeypatch):
    """Configuration B on the issuer side: the key is published without the
    private half (before: only when both were configured)."""
    from app.crypto import issuer_did, hybrid
    monkeypatch.setenv("DILITHIUM_PUBLIC_KEY_HEX", FAKE_PK_HEX)
    doc = issuer_did.build_issuer_did_document()
    assert hybrid.ml_dsa_public_key_from_did_document(doc, f"{ISSUER}#key-dilithium") \
        == bytes.fromhex(FAKE_PK_HEX)
    assert doc["@context"] == ["https://www.w3.org/ns/did/v1",
                               "https://w3id.org/security/suites/ed25519-2020/v1"]
    monkeypatch.setenv("DILITHIUM_PUBLIC_KEY_HEX", "ab" * 10)
    assert "#key-dilithium" not in json.dumps(issuer_did.build_issuer_did_document())
    monkeypatch.delenv("DILITHIUM_PUBLIC_KEY_HEX")
    assert "#key-dilithium" not in json.dumps(issuer_did.build_issuer_did_document())


def test_verify_credential_reads_the_published_document(monkeypatch):
    import app.credentials as credentials
    importlib.reload(credentials)
    monkeypatch.setattr(credentials, "get_signing_key", _key)
    vc = _hybrid_vc(monkeypatch)
    vc["validUntil"] = "2099-01-01T00:00:00Z"
    vc = _hybrid_vc_resigned(monkeypatch, vc)
    seen = []
    _stub_backend(monkeypatch, keys=False, seen=seen)
    monkeypatch.setenv("DILITHIUM_PUBLIC_KEY_HEX", FAKE_PK_HEX)  # published, no private half
    result = credentials.verify_credential(vc)
    assert result["valid"] is True, result
    assert seen == [bytes.fromhex(FAKE_PK_HEX)]
    _stub_backend(monkeypatch, backend=False, keys=False)
    monkeypatch.setenv("DILITHIUM_PUBLIC_KEY_HEX", FAKE_PK_HEX)
    result = credentials.verify_credential(vc)
    assert result["valid"] is False and "native liboqs" in result["unavailable"]


def _hybrid_vc_resigned(monkeypatch, vc):
    from app.crypto import hybrid
    body = {k: v for k, v in vc.items() if k != "proof"}
    _stub_backend(monkeypatch)
    return hybrid.dual_sign(body, _key(), hybrid=True)


# ---------------------------------------------------------------------------
# K3 with the real library: verify-only process, configurations A, B, C
# ---------------------------------------------------------------------------

def _real_backend():
    import app.crypto.dilithium as d
    return d.backend_available()


real_liboqs = pytest.mark.skipif(not _real_backend(), reason="native liboqs not installed here")


@pytest.fixture
def real_hybrid(monkeypatch):
    """A hybrid credential signed with a throwaway ML-DSA-65 key (in memory,
    never written), plus the DID document that publishes its public half."""
    import oqs
    signer = oqs.Signature("ML-DSA-65")
    pk = signer.generate_keypair()
    sk = signer.export_secret_key()
    monkeypatch.setenv("DILITHIUM_PUBLIC_KEY_HEX", pk.hex())
    monkeypatch.setenv("DILITHIUM_PRIVATE_KEY_HEX", sk.hex())
    from app.crypto import hybrid, dilithium, issuer_did
    dilithium.clear_cache()
    vc = hybrid.dual_sign(_golden_input(), _key(), hybrid=True)
    doc = issuer_did.build_issuer_did_document()
    dilithium.clear_cache()
    for k in _DIL_ENV:
        monkeypatch.delenv(k, raising=False)
    return vc, doc, pk


@real_liboqs
def test_real_config_a_and_c(real_hybrid):
    from app.crypto import hybrid
    vc, doc, _pk = real_hybrid
    assert len(vc["proof"][1]["proofValue"]) == 6618
    result = hybrid.verify_proof(vc, _key().verify_key, issuer_did_document=doc)
    assert result["valid"] is True, result
    stripped = {**vc, "proof": vc["proof"][0]}
    assert hybrid.verify_proof(stripped, _key().verify_key, issuer_did_document=doc)["valid"] is False
    tampered = copy.deepcopy(vc)
    tampered["credentialSubject"]["verified"] = False
    assert hybrid.verify_proof(tampered, _key().verify_key, issuer_did_document=doc)["valid"] is False


@real_liboqs
def test_real_config_b_public_key_only(real_hybrid, monkeypatch):
    from app.crypto import hybrid
    vc, doc, pk = real_hybrid
    monkeypatch.setenv("DILITHIUM_PUBLIC_KEY_HEX", pk.hex())
    result = hybrid.verify_proof(vc, _key().verify_key, issuer_did_document=doc)
    assert result["valid"] is True, result


@real_liboqs
def test_real_verify_only_process(real_hybrid, tmp_path):
    """A separate process with only the DID document (public key) verifies."""
    vc, doc, _pk = real_hybrid
    (tmp_path / "vc.json").write_text(json.dumps(vc))
    (tmp_path / "did.json").write_text(json.dumps(doc))
    env = {k: v for k, v in os.environ.items() if not k.startswith("DILITHIUM_")}
    code = (
        "import json,sys; from nacl.signing import VerifyKey;"
        "from app.crypto import hybrid;"
        "vc=json.load(open(sys.argv[1])); doc=json.load(open(sys.argv[2]));"
        "r=hybrid.verify_proof(vc, VerifyKey(bytes.fromhex(sys.argv[3])), issuer_did_document=doc);"
        "print(json.dumps(r))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "vc.json"), str(tmp_path / "did.json"),
         bytes(_key().verify_key).hex()],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    result = json.loads(out.stdout.strip().splitlines()[-1])
    assert result["valid"] is True, result
    assert {c["type"] for c in result["checks"]} == {"Ed25519", "Dilithium"}


# ---------------------------------------------------------------------------
# K4: consumers, each with both forms
# ---------------------------------------------------------------------------

def _anchorable(vc):
    vc = copy.deepcopy(vc)
    vc["evidence"] = [{"credentialId": 4711, "merkleProof": [], "txHash": "0x00"}]
    return vc


def _both_forms(monkeypatch):
    from app.crypto import hybrid
    ed = hybrid.dual_sign(_golden_input(), _key())
    both = _hybrid_vc(monkeypatch)
    return ed, both


def test_verify_anchor_takes_both_forms(monkeypatch):
    from scripts import verify_anchor
    ed, both = _both_forms(monkeypatch)
    pre_ed = verify_anchor.leaf_preimage(_anchorable(ed))
    pre_both = verify_anchor.leaf_preimage(_anchorable(both))
    assert pre_ed.endswith("|" + ed["proof"]["proofValue"])
    assert pre_both.endswith("|" + both["proof"][0]["proofValue"])
    assert pre_ed.split("|")[3] == "2026-12-06T12:00:00.000000"
    bad = _anchorable(both)
    bad["proof"] = [both["proof"][1]]
    with pytest.raises(ValueError):
        verify_anchor.leaf_preimage(bad)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_confirm_anchor_js_takes_both_forms(monkeypatch, tmp_path):
    from scripts import verify_anchor
    ed, both = _both_forms(monkeypatch)
    docs = {"ed": _anchorable(ed), "both": _anchorable(both),
            "dil_only": {**_anchorable(both), "proof": [both["proof"][1]]}}
    (tmp_path / "docs.json").write_text(json.dumps(docs))
    script = ROOT / "examples" / "gate-without-an-account" / "confirm-anchor.js"
    code = (
        f"const m=require({json.dumps(str(script))});"
        f"const d=require({json.dumps(str(tmp_path / 'docs.json'))});"
        "const out={ed:m.leafPreimage(d.ed),both:m.leafPreimage(d.both)};"
        "try{m.leafPreimage(d.dil_only);out.dil_only='accepted'}catch(e){out.dil_only='refused'}"
        "console.log(JSON.stringify(out));"
    )
    out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    result = json.loads(out.stdout)
    assert result["ed"] == verify_anchor.leaf_preimage(docs["ed"])
    assert result["both"] == verify_anchor.leaf_preimage(docs["both"])
    assert result["dil_only"] == "refused"


class _Conn:
    def __init__(self):
        self.executed = []

    async def fetchrow(self, *a):
        return None

    async def execute(self, sql, *args):
        self.executed.append(args)


class _Pool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self):
        pool = self

        class _Ctx:
            async def __aenter__(self):
                return pool.conn

            async def __aexit__(self, *a):
                return False
        return _Ctx()


@pytest.mark.parametrize("form", ["ed25519", "hybrid"])
def test_ambassador_self_registration_takes_both_forms(monkeypatch, status_position, form):
    import asyncio
    import agent.ambassador as amb
    ed, both = _both_forms(monkeypatch)
    vc = ed if form == "ed25519" else both
    conn = _Conn()
    monkeypatch.setattr(amb, "db_pool", _Pool(conn))
    monkeypatch.setattr(amb, "issue_credential", lambda *a, **k: copy.deepcopy(vc))
    asyncio.run(amb.ensure_self_registered())
    stored = conn.executed[-1]
    expected = ed["proof"]["proofValue"] if form == "ed25519" else both["proof"][0]["proofValue"]
    assert stored[5] == expected
    assert json.loads(stored[6])["proof"] == vc["proof"]


def test_credentials_verify_invariant_takes_both_forms(monkeypatch):
    """Invariant C1 (scripts/credentials_verify.py) verifies a stored hybrid
    credential with the key from the fetched DID document."""
    from scripts import credentials_verify as cv
    ed, both = _both_forms(monkeypatch)
    keys = {f"{ISSUER}#key-ed25519": bytes(_key().verify_key)}
    _stub_backend(monkeypatch, keys=False)
    assert cv.verifies(ed, keys, _doc()) is True
    assert cv.verifies(both, keys, _doc()) is True
    assert cv.verifies(both, keys, _doc(None)) is False
    assert cv.failing_ids([(1, ed), (2, both)], keys, frozenset(), _doc()) == []
