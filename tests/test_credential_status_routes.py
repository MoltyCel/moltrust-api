"""A verifier that never asks POST /credentials/verify sees a revocation.

Ops STATUSLISTE-1223. Until then a credential ran for 365 days without a word
about its status: revoked or not, whoever checked signature and dates accepted
it. These tests take the place of that verifier. They read the credential, fetch
what it names and decode it here, with nothing imported from app/status_list.py,
so they also ran against the code from before the lists and failed there.

Runs against the sandbox database, like tests/test_issue_verify_roundtrip.py.
"""
import base64
import datetime
import gzip
import json
import os
from urllib.parse import urlsplit

import pytest

ADMIN = "status-list-test-admin-key"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    import app.main as m
    monkeypatch.setenv("DID_PRIVATE_KEY_HEX", os.urandom(32).hex())
    monkeypatch.delenv("DID_PRIVATE_KEY_ENCRYPTED", raising=False)
    monkeypatch.setenv("ADMIN_KEY", ADMIN)
    monkeypatch.setattr(m, "publish_to_ipfs", lambda vc: None)
    monkeypatch.setattr(m.limiter, "enabled", False)


async def _issue(client, key, did):
    r = await client.post("/credentials/issue", json={"subject_did": did},
                          headers={"X-API-Key": key})
    assert r.status_code == 200, r.text
    return {k: v for k, v in r.json().items() if k != "renew_at"}


async def _bits(client, credential) -> dict:
    """{purpose: bit} as a stranger reads them, by the standard's section 3.2."""
    status = credential.get("credentialStatus")
    assert status, "the credential names no status list, so a revocation cannot be seen"
    out = {}
    for entry in status:
        assert entry["type"] == "BitstringStatusListEntry"
        assert entry["id"] != entry["statusListCredential"]
        r = await client.get(urlsplit(entry["statusListCredential"]).path)
        assert r.status_code == 200, r.text
        vc = r.json()
        assert vc["id"] == entry["statusListCredential"]
        assert "BitstringStatusListCredential" in vc["type"]
        assert vc["issuer"] == credential["issuer"]
        subject = vc["credentialSubject"]
        assert subject["type"] == "BitstringStatusList"
        assert subject["statusPurpose"] == entry["statusPurpose"]
        encoded = subject["encodedList"]
        assert encoded[0] == "u" and "=" not in encoded
        bits = gzip.decompress(base64.urlsafe_b64decode(encoded[1:] + "=" * (-len(encoded[1:]) % 4)))
        assert len(bits) * 8 >= 131072
        idx = int(entry["statusListIndex"])
        out[entry["statusPurpose"]] = bits[idx // 8] >> (7 - idx % 8) & 1
    return out


async def test_revoking_the_did_shows_and_taking_it_back_clears(async_client, credit_test_agent):
    did, key = await credit_test_agent()
    vc = await _issue(async_client, key, did)
    assert await _bits(async_client, vc) == {"revocation": 0, "suspension": 0}

    r = await async_client.post("/identity/revoke", json={"did": did, "reason": "test"},
                                headers={"X-API-Key": key})
    assert r.status_code == 200, r.text
    assert await _bits(async_client, vc) == {"revocation": 0, "suspension": 1}

    r = await async_client.post(f"/identity/unrevoke/{did}",
                                headers={"X-API-Key": key, "X-Admin-Key": ADMIN})
    assert r.status_code == 200, r.text
    assert await _bits(async_client, vc) == {"revocation": 0, "suspension": 0}


async def test_revoking_the_credential_shows_and_leaves_its_neighbour(async_client, credit_test_agent):
    from app.main import db_pool
    did, key = await credit_test_agent()
    revoked, kept = await _issue(async_client, key, did), await _issue(async_client, key, did)
    async with db_pool.acquire() as conn:
        done = await conn.execute(
            "UPDATE credentials SET revoked = TRUE, revoked_at = now() WHERE proof_value = $1",
            revoked["proof"]["proofValue"])
    assert done == "UPDATE 1"
    assert await _bits(async_client, revoked) == {"revocation": 1, "suspension": 0}
    assert await _bits(async_client, kept) == {"revocation": 0, "suspension": 0}


async def test_the_status_is_signed_with_the_credential(async_client, credit_test_agent):
    did, key = await credit_test_agent()
    vc = await _issue(async_client, key, did)
    assert vc["credentialStatus"]
    r = await async_client.post("/credentials/verify", json={"credential": vc})
    assert r.json()["valid"] is True, r.text
    stripped = {k: v for k, v in vc.items() if k != "credentialStatus"}
    r = await async_client.post("/credentials/verify", json={"credential": stripped})
    assert r.json()["valid"] is False


async def test_renewal_gives_an_older_credential_its_status(async_client, credit_test_agent):
    from app.main import db_pool
    did, key = await credit_test_agent()
    now = datetime.datetime.utcnow()
    old = {"type": ["VerifiableCredential", "AgentTrustCredential"],
           "credentialSubject": {"id": did, "verified": True}}
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO credentials (subject_did, credential_type, issuer, issued_at, expires_at, "
            "proof_value, raw_vc) VALUES ($1, 'AgentTrustCredential', 'did:web:api.moltrust.ch', "
            "$2, $3, $4, $5)", did, now - datetime.timedelta(days=355),
            now + datetime.timedelta(days=10), os.urandom(64).hex(), json.dumps(old))
    r = await async_client.post("/credentials/renew", json={"did": did}, headers={"X-API-Key": key})
    assert r.status_code == 200 and r.json()["renewed"] is True, r.text
    vc = r.json()["credential"]
    assert await _bits(async_client, vc) == {"revocation": 0, "suspension": 0}
    assert "credentialStatus" not in vc["credentialSubject"]
