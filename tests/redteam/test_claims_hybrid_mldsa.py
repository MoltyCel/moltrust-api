"""Attack tests for the hybrid (Ed25519 + ML-DSA-65) credential path
(claims C155, C156): POST /credentials/issue with proof_format hybrid and
POST /credentials/verify.

Handlers alone, unchanged (tests/redteam/lab.py). This process has no native
liboqs; factory_b4.install_mldsa puts a stand-in for the `oqs` module in its
place, and app/crypto/dilithium.py and app/crypto/hybrid.py run unchanged on
top of it. The Ed25519 issuer key and the ML-DSA keypair are made for the test.
"""
import base64
import builtins
import copy
import json
import logging
import os
import time
import traceback

import pytest

from tests.redteam import factory, factory_b4 as f4, lab
from tests.redteam.factory_b2 import issuer_key  # noqa: F401  fixture

ISSUE = "/credentials/issue"
VERIFY = "/credentials/verify"


def _log_text(caplog):
    out = []
    for rec in caplog.records:
        out.append(rec.getMessage())
        if rec.exc_info:
            out.append("".join(traceback.format_exception(*rec.exc_info)))
    return "\n".join(out)


def _forms(sk: bytes):
    return [sk.hex(), sk.hex().upper(), base64.b64encode(sk).decode(), sk.hex()[:64]]


@pytest.mark.asyncio
async def test_c155_mldsa_private_key_not_on_disk_or_in_logs(issuer_key, pool, caplog, monkeypatch):
    """C155: issuing hybrid credentials, and loading a malformed private key, writes the ML-DSA private key into no file opened for writing, no log record and no answer; silence: the key is held in memory for at most CACHE_TTL seconds and the credential carries a verifying ML-DSA proof."""
    from app.crypto import dilithium
    caplog.set_level(logging.DEBUG)
    sk, _pk = f4.install_mldsa(monkeypatch)
    written = []
    real_open = builtins.open

    def spy_open(file, mode="r", *a, **kw):
        if any(c in mode for c in "wax+"):
            written.append(str(file))
        return real_open(file, mode, *a, **kw)
    monkeypatch.setattr(builtins, "open", spy_open)
    real_os_open = os.open

    def spy_os_open(path, flags, *a, **kw):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND):
            written.append(str(path))
        return real_os_open(path, flags, *a, **kw)
    monkeypatch.setattr(os, "open", spy_os_open)

    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        key = await factory.key_for(conn, did)
    app = lab.isolated_app("issue_vc", "verify_vc")
    answers = []
    async with lab.client(app) as c:
        for _ in range(2):
            r = await c.post(ISSUE, json={"subject_did": did, "proof_format": "hybrid"}, headers={"X-API-Key": key})
            assert r.status_code == 200, r.text[:300]
            answers.append(r.text)
        vc = json.loads(answers[0])
        v = await c.post(VERIFY, json={"credential": vc})
    assert v.json()["valid"] is True
    assert {ch["type"] for ch in v.json()["checks"]} == {"Ed25519", "Dilithium"}

    left = dilithium._cache_expiry - time.time()
    assert 0 < left <= dilithium._CACHE_TTL

    monkeypatch.setenv("DILITHIUM_PRIVATE_KEY_HEX", sk.hex()[:-2] + "zz")
    dilithium.clear_cache()
    assert dilithium._load_keypair() is None
    dilithium.clear_cache()

    monkeypatch.setattr(builtins, "open", real_open)
    monkeypatch.setattr(os, "open", real_os_open)
    text = _log_text(caplog) + "\n".join(answers)
    for form in _forms(sk):
        assert form not in text
    for path in set(written):
        try:
            with real_open(path, "rb") as fh:
                data = fh.read()
        except OSError:
            continue
        for form in _forms(sk):
            assert form.encode() not in data, path
        assert sk not in data, path


async def _verify(vc):
    app = lab.isolated_app("verify_vc")
    async with lab.client(app) as c:
        return (await c.post(VERIFY, json={"credential": vc})).json()


@pytest.mark.asyncio
async def test_c156_stripped_or_swapped_mldsa_leg_fails(issuer_key, pool, monkeypatch):
    """C156: a hybrid credential with its ML-DSA leg stripped, its Ed25519 leg stripped, its ML-DSA proofValue removed, or its ML-DSA leg re-signed under another ML-DSA key is not valid, the ML-DSA key is the one the issuer DID document publishes, not one in the verifier's environment, and without that document the ML-DSA leg fails; silence: the unmodified hybrid credential verifies."""
    from app.credentials import issue_credential
    from app.crypto import hybrid
    from app.crypto.issuer_did import build_issuer_did_document
    from app.crypto.hybrid import _signed_payload
    f4.install_mldsa(monkeypatch)
    did = factory.new_did()
    vc = issue_credential(did, "AgentTrustCredential", {"trustProvider": "MolTrust", "verified": True},
                          hybrid=True)
    assert isinstance(vc["proof"], list) and len(vc["proof"]) == 2
    assert (await _verify(vc))["valid"] is True

    ed, dil = vc["proof"]
    no_mldsa = {**copy.deepcopy(vc), "proof": copy.deepcopy(ed)}
    no_mldsa_list = {**copy.deepcopy(vc), "proof": [copy.deepcopy(ed)]}
    no_ed = {**copy.deepcopy(vc), "proof": [copy.deepcopy(dil)]}
    empty_pv = copy.deepcopy(vc)
    empty_pv["proof"][1]["proofValue"] = ""
    swapped = copy.deepcopy(vc)
    other_sk = os.urandom(f4.MLDSA_SK_BYTES)
    payload = _signed_payload(swapped, swapped["proof"][1], swapped["proof"])
    swapped["proof"][1]["proofValue"] = f4.mldsa_sig(f4.mldsa_pk(other_sk), payload).hex()
    for name, bad in (("no_mldsa", no_mldsa), ("no_mldsa_list", no_mldsa_list), ("no_ed", no_ed),
                      ("empty_pv", empty_pv), ("swapped", swapped)):
        r = await _verify(bad)
        assert r["valid"] is False, name

    doc_k1 = build_issuer_did_document()
    from app.credentials import get_signing_key
    vk = get_signing_key().verify_key
    monkeypatch.setenv("DILITHIUM_PUBLIC_KEY_HEX", f4.mldsa_pk(other_sk).hex())
    monkeypatch.setenv("DILITHIUM_PRIVATE_KEY_HEX", other_sk.hex())
    assert hybrid.verify_proof(swapped, vk, issuer_did_document=doc_k1)["valid"] is False
    assert hybrid.verify_proof(vc, vk, issuer_did_document=doc_k1)["valid"] is True
    res = hybrid.verify_proof(vc, vk, issuer_did_document=None)
    assert res["valid"] is False
    assert any(ch["type"] == "Dilithium" and not ch["valid"] for ch in res["checks"])
