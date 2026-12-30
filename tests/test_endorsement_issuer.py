"""A stranger with a W3C library can check an endorsement, and we can check the old ones.

Ops DEFEKT-ENDORSEMENT-AUSSTELLER-1224. The issuer of an endorsement was the
endorsing agent while the registry's key signed. @digitalbazaar/vc refused every
one of them ("Credential issuer must match the verification method controller").
POST /credentials/verify refused them as well: it compared `validUntil`, which an
endorsement writes with +00:00, as a time without an offset.

This file imports nothing the fix added, so it also ran against the code before
it and failed there. tests/vectors/endorsements_before_1224.json was signed by
the code of 24.12. and 28.12.2026 with KEY.
"""
import copy
import datetime
import json
import pathlib
import uuid

import pytest
from nacl.signing import SigningKey

from app.foreign_proof.common import b58encode
from scripts.check_status_list import signature_problem

ISSUER = "did:web:api.moltrust.ch"
VM = f"{ISSUER}#key-ed25519"
KEY = SigningKey(bytes(range(32)))
DID_DOCUMENT = {
    "id": ISSUER,
    "verificationMethod": [{
        "id": VM, "type": "Ed25519VerificationKey2020", "controller": ISSUER,
        "publicKeyMultibase": "z" + b58encode(b"\xed\x01" + KEY.verify_key.encode())}],
    "assertionMethod": [VM],
}
BEFORE = json.loads((pathlib.Path(__file__).parent / "vectors" / "endorsements_before_1224.json").read_text())


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    import app.credentials as credentials
    monkeypatch.setattr(credentials, "get_signing_key", lambda: KEY)


@pytest.fixture
async def endorsed(async_client, credit_test_agent, monkeypatch):
    """(endorser, endorsed, the answer of POST /skill/endorse)."""
    import app.main as m
    monkeypatch.setattr(m.limiter, "enabled", False)
    (a, key_a), (b, key_b) = await credit_test_agent(), await credit_test_agent()
    ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
    payload = {"type": "task", "agent_a": a, "agent_b": b, "timestamp": ts,
               "outcome": "success", "nonce": uuid.uuid4().hex}
    for key in (key_a, key_b):
        r = await async_client.post("/skill/interaction-proof", headers={"X-API-Key": key},
                                    json={"api_key": key, "interaction_payload": payload})
        assert r.status_code == 200, r.text
    r = await async_client.post("/skill/endorse", headers={"X-API-Key": key_a}, json={
        "api_key": key_a, "endorsed_did": b, "skill": "general", "vertical": "core",
        "evidence_hash": r.json()["evidence_hash"], "evidence_timestamp": ts})
    assert r.status_code == 200, r.text
    yield a, b, r.json()
    async with m.db_pool.acquire() as conn:
        await conn.execute("DELETE FROM endorsements WHERE endorser_did = $1", a)
        await conn.execute("DELETE FROM interaction_proof_parties WHERE party_did = ANY($1)", [a, b])


async def test_the_issuer_is_the_did_whose_key_signed(endorsed):
    _, _, vc = endorsed
    assert signature_problem(vc, DID_DOCUMENT) is None
    assert vc["issuer"] == vc["proof"]["verificationMethod"].split("#")[0] == ISSUER


async def test_the_endorsing_agent_is_in_the_signed_content(endorsed):
    a, b, vc = endorsed
    assert (vc["credentialSubject"]["endorser"], vc["credentialSubject"]["id"]) == (a, b)
    forged = copy.deepcopy(vc)
    forged["credentialSubject"]["endorser"] = b
    assert signature_problem(forged, DID_DOCUMENT) is not None


async def test_every_context_is_a_published_one(endorsed):
    _, _, vc = endorsed
    listed = (pathlib.Path(__file__).parents[1] / "config" / "published_contexts.txt").read_text().split()
    assert vc["@context"][0] == "https://www.w3.org/ns/credentials/v2"
    assert vc["@context"][1:] and set(vc["@context"][1:]) <= set(listed)


async def test_our_own_verifier_takes_a_new_endorsement(async_client, endorsed):
    _, _, vc = endorsed
    r = await async_client.post("/credentials/verify", json={"credential": vc})
    assert r.json()["valid"] is True, r.text


@pytest.mark.parametrize("name", sorted(BEFORE))
async def test_our_own_verifier_takes_an_endorsement_of_before(async_client, name):
    vc = BEFORE[name]
    assert vc["issuer"].startswith("did:moltrust:")
    r = await async_client.post("/credentials/verify", json={"credential": vc})
    assert r.json()["valid"] is True, r.text
    changed = copy.deepcopy(vc)
    changed["credentialSubject"]["skill"] = "security"
    r = await async_client.post("/credentials/verify", json={"credential": changed})
    assert r.json()["valid"] is False


@pytest.mark.parametrize("valid_until, error", [
    ("2020-01-01T00:00:00+00:00", "Credential expired"),
    ("2020-01-01T00:00:00Z", "Credential expired"),
    ("2020-01-01T00:00:00", "Credential expired"),
    ("2099-01-01T00:00:00+00:00", None),
    ("2099-01-01T00:00:00Z", None),
    ("2099-01-01T00:00:00", None),
])
def test_the_end_is_read_in_every_spelling_we_issued(valid_until, error):
    from app.credentials import verify_credential
    from app.crypto.hybrid import dual_sign
    vc = {k: v for k, v in BEFORE["eddsa-jcs-2022"].items() if k != "proof"}
    result = verify_credential(dual_sign({**vc, "validUntil": valid_until}, KEY))
    assert result.get("error") == error and result["valid"] is (error is None)
