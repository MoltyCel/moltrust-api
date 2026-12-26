"""contexts/trust/v2, and the credential alone as application/vc.

Ops FIX-NACHWEIS-FORMAT-1223. trust/v1 protects `nonce`, which the W3C context
of a DataIntegrityProof defines too, so a credential with that proof could not
be read as JSON-LD. trust/v2 is trust/v1 with that term unprotected, and with a
default vocabulary for the types and claims trust/v1 does not list.
"""
import hashlib
import json
import os

import pytest

from app import jsonld_contexts as ctx

#: What https://api.moltrust.ch/contexts/trust/v1 serves (24.12.2026).
TRUST_V1_SHA256 = "b43ee706981253921ec5d2ab83f320c69f99ae110632b38f1a46d5f06d12b8ce"
#: A published context never changes. A correction is trust/v3, not a new hash here.
TRUST_V2_SHA256 = "7612595ece3c5328e0c7ce4a5e2046ba528ff3f4e74c5868965d37dac7c1cc98"


def test_the_published_context_does_not_change():
    assert hashlib.sha256(ctx.TRUST_V2).hexdigest() == TRUST_V2_SHA256


def test_v2_is_v1_with_nonce_unprotected_and_a_vocabulary_and_nothing_else():
    document = json.loads(ctx.TRUST_V2)
    assert document["@context"]["@protected"] is True
    assert document["@context"].pop("@vocab") == "https://api.moltrust.ch/contexts/trust/v1#"
    assert document["@context"]["nonce"].pop("@protected") is False
    as_v1 = (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode()
    assert hashlib.sha256(as_v1).hexdigest() == TRUST_V1_SHA256


@pytest.mark.parametrize("method", ["GET", "HEAD"])
async def test_the_context_is_served_as_json_ld_to_anyone(async_client, method):
    r = await async_client.request(method, ctx.TRUST_V2_PATH,
                                   headers={"Origin": "https://verifier.example"})
    assert r.status_code == 200
    assert r.headers["content-type"].split(";")[0] == "application/ld+json"
    assert r.headers["access-control-allow-origin"] == "*"
    if method == "GET":
        assert r.content == ctx.TRUST_V2


# ── POST /credentials/issue with Accept: application/vc ─────────────────────

@pytest.fixture
def _issuer(monkeypatch):
    import app.main as m
    monkeypatch.setenv("DID_PRIVATE_KEY_HEX", os.urandom(32).hex())
    monkeypatch.delenv("DID_PRIVATE_KEY_ENCRYPTED", raising=False)
    monkeypatch.setattr(m, "publish_to_ipfs", lambda vc: "bafyacceptvctestcid")
    monkeypatch.setattr(m.limiter, "enabled", False)


async def _issue(client, did, key, accept):
    r = await client.post("/credentials/issue", json={"subject_did": did},
                          headers={"X-API-Key": key, "Accept": accept})
    assert r.status_code == 200, r.text
    return r


@pytest.mark.parametrize("accept", ["application/vc", "Application/VC",
                                    "application/vc;q=0.9, application/json;q=0.5"])
async def test_accept_vc_gives_the_signed_credential_and_nothing_else(
        async_client, credit_test_agent, _issuer, accept):
    did, key = await credit_test_agent()
    r = await _issue(async_client, did, key, accept)
    assert r.headers["content-type"].split(";")[0] == "application/vc"
    vc = r.json()
    assert not {"renew_at", "ipfs_cid", "ipfs_url"} & set(vc)
    checked = await async_client.post("/credentials/verify", json={"credential": vc})
    assert checked.json()["valid"] is True, checked.text
    assert checked.json()["unsigned_fields"] == []


@pytest.mark.parametrize("accept", ["*/*", "application/json", "application/*",
                                    "application/vc;q=0", "application/vc+jwt"])
async def test_every_other_accept_gets_the_answer_as_before(
        async_client, credit_test_agent, _issuer, accept):
    did, key = await credit_test_agent()
    r = await _issue(async_client, did, key, accept)
    assert r.headers["content-type"].split(";")[0] == "application/json"
    assert {"renew_at", "ipfs_cid", "ipfs_url"} <= set(r.json())


async def test_a_refusal_stays_json(async_client, credit_test_agent, _issuer):
    did, key = await credit_test_agent()
    r = await async_client.post(
        "/credentials/issue", json={"subject_did": did, "credential_type": "RootCredential"},
        headers={"X-API-Key": key, "Accept": "application/vc"})
    assert r.status_code == 400
    assert r.headers["content-type"].split(";")[0] == "application/json"
