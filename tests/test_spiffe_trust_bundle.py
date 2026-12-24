"""POST /identity/spiffe/bind takes only an SVID that chains to the trust domain's
bundle (ops FIX-ASVS-8, ASVS V9.1.3).

Reproduction, through the route: a certificate the caller signed itself, for a
trust domain with and without a bundle, and certificates with a weak key. Each
was bound before the fix; each is refused now and leaves no row.

Needs the API rig in tests/conftest.py (sandbox database).
"""
import uuid

import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from tests.svid_rig import CA, TRUST_DOMAIN, configure, make_svid, sign, sign_pkcs1v15
from tests.test_spiffe_bind_proof import _challenge, _cleanup, _stored


@pytest.fixture
def _no_rate_limit(app_with_lifespan, monkeypatch):
    from app.main import limiter
    monkeypatch.setattr(limiter, "enabled", False)


def _uri(trust_domain=TRUST_DOMAIN):
    return f"spiffe://{trust_domain}/bundle/{uuid.uuid4().hex[:12]}"


async def _bind(client, agent, uri, key, svid, signer=sign):
    did, api_key = agent
    ch = await _challenge(client, api_key, uri, did)
    return await client.post("/identity/spiffe/bind", json={
        "spiffe_uri": uri, "did": did, "nonce": ch["nonce"], "svid": svid,
        "signature": signer(key, ch["message"].encode())}, headers={"X-API-Key": api_key})


async def test_self_signed_svid_without_a_bundle_is_422(async_client, credit_test_agent, _no_rate_limit,
                                                        monkeypatch, tmp_path):
    configure(monkeypatch, tmp_path, {})
    uri = _uri("someone-else.example")
    try:
        r = await _bind(async_client, await credit_test_agent(), uri, *make_svid(uri))
        assert r.status_code == 422, r.text
        assert r.json()["detail"]["code"] == "trust_bundle_missing"
        assert "someone-else.example" in r.json()["detail"]["message"]
        assert await _stored(uri) == (0, 0)
    finally:
        await _cleanup(uri)


async def test_self_signed_svid_with_a_bundle_is_403(async_client, credit_test_agent, _no_rate_limit,
                                                     monkeypatch, tmp_path):
    configure(monkeypatch, tmp_path, {TRUST_DOMAIN: [CA()]})
    uri = _uri()
    try:
        r = await _bind(async_client, await credit_test_agent(), uri, *make_svid(uri))
        assert r.status_code == 403, r.text
        assert r.json()["detail"]["code"] == "svid_chain_invalid"
        assert await _stored(uri) == (0, 0)
    finally:
        await _cleanup(uri)


async def test_a_bundle_whose_only_ca_has_expired_is_503(async_client, credit_test_agent, _no_rate_limit,
                                                         monkeypatch, tmp_path):
    """The SVID is fine; the bundle is ours to renew (ops FIX-SPIFFE-BUNDLE-ABLAUF-1223)."""
    old = CA(days=1, start_days=-10)
    configure(monkeypatch, tmp_path, {TRUST_DOMAIN: [old]})
    uri = _uri()
    try:
        r = await _bind(async_client, await credit_test_agent(), uri, *make_svid(uri, ca=old))
        assert r.status_code == 503, r.text
        assert r.json()["detail"]["code"] == "trust_bundle_unreadable"
        assert await _stored(uri) == (0, 0)
    finally:
        await _cleanup(uri)


async def test_a_trust_domain_too_long_for_a_file_name_is_422(async_client, credit_test_agent, _no_rate_limit,
                                                              monkeypatch, tmp_path):
    """255 characters are a valid trust domain and, with .crt, no file name."""
    configure(monkeypatch, tmp_path, {})
    uri = _uri("a" * 255)
    try:
        r = await _bind(async_client, await credit_test_agent(), uri, *make_svid(uri))
        assert r.status_code == 422, r.text
        assert r.json()["detail"]["code"] == "trust_bundle_missing"
        assert await _stored(uri) == (0, 0)
    finally:
        await _cleanup(uri)


@pytest.mark.parametrize("weak", ["rsa1024", "secp256k1", "p224"])
async def test_svid_with_a_weak_key_is_403(weak, async_client, credit_test_agent, _no_rate_limit,
                                           monkeypatch, tmp_path):
    """Issued by the right CA, so only the key itself is the reason."""
    ca = CA()
    configure(monkeypatch, tmp_path, {TRUST_DOMAIN: [ca]})
    if weak == "rsa1024":
        key, signer = rsa.generate_private_key(65537, 1024), sign_pkcs1v15
    else:
        key = ec.generate_private_key(ec.SECP256K1() if weak == "secp256k1" else ec.SECP224R1())
        signer = sign
    uri = _uri()
    try:
        r = await _bind(async_client, await credit_test_agent(), uri, *make_svid(uri, key, ca=ca),
                        signer=signer)
        assert r.status_code == 403, r.text
        assert "key" in r.json()["detail"]["message"]
        assert await _stored(uri) == (0, 0)
    finally:
        await _cleanup(uri)


async def test_a_binding_from_before_the_check_says_so(async_client, credit_test_agent, _no_rate_limit):
    """A row without a proof and one whose proof names no root: not_checked, in
    the lookup and in the list."""
    from app.main import db_pool
    did, api_key = await credit_test_agent()
    bare, old = _uri(), _uri()
    try:
        async with db_pool.acquire() as conn:
            for uri in (bare, old):
                await conn.execute(
                    "INSERT INTO spiffe_bindings (spiffe_uri, did, bound_by) VALUES ($1, $2, $2)", uri, did)
            await conn.execute(
                "INSERT INTO spiffe_binding_proofs (spiffe_uri, did, svid_sha256, svid_not_after) "
                "VALUES ($1, $2, $3, now())", old, did, "0" * 64)
        for uri in (bare, old):
            r = await async_client.get(f"/identity/spiffe/{uri}")
            assert r.status_code == 200 and r.json()["svid_chain"] == "not_checked"
        r = await async_client.get("/identity/spiffe", headers={"X-API-Key": api_key})
        listed = {b["spiffe_uri"]: b["svid_chain"] for b in r.json()["bindings"]}
        assert listed[bare] == listed[old] == "not_checked"
    finally:
        await _cleanup(bare)
        await _cleanup(old)
