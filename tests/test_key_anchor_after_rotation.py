"""GET /identity/key/{did} after POST /identity/rotate-key, against the sandbox
database (ops FIX-ANKER-ROTATION-1225).

The key in force counts as anchored only by an anchor made for it. The anchor of
the registration and the anchor of the retired key are both older than the key.
Needs the API rig in tests/conftest.py.
"""
import pytest

from app.key_rotation import rotation_payload
from tests.test_identity_revoke_rotate import _agent_with_key, _b64url, _cleanup_history, _key

REGISTRATION_TX = "0x" + "ab" * 32
KEY_TX = "0x" + "cd" * 32
NEW_KEY_TX = "0x" + "ef" * 32


@pytest.fixture(autouse=True)
def _no_rate_limit(monkeypatch, app_with_lifespan):
    import app.main as m
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)


async def _anchors(did, registration=None, key=None, block=None):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE agents SET base_tx_hash = $1, key_anchor_tx = $2, key_anchor_block = $3 WHERE did = $4",
            registration, key, block, did)


async def _rotate(client, did, api_key, sk, pk):
    new_sk, new = _key()
    r = await client.post("/identity/rotate-key", headers={"X-API-Key": api_key}, json={
        "did": did, "new_public_key": new.hex(),
        "signature": _b64url(sk.sign(rotation_payload(did, pk.hex(), new.hex())))})
    assert r.status_code == 200, r.text
    return new_sk, new


async def _answer(client, did):
    r = await client.get(f"/identity/key/{did}")
    assert r.status_code == 200, r.text
    return r.json()


def _assert_not_anchored(answer, key):
    assert answer["public_key_hex"] == key.hex()
    assert answer["anchor_verified"] is False, answer
    for field in ("anchor_source", "key_anchor_tx", "key_anchor_block", "explorer"):
        assert answer[field] is None, field


async def test_the_registration_anchor_is_named_until_the_rotation(async_client, credit_test_agent):
    did, api_key, sk, pk = await _agent_with_key(credit_test_agent)
    try:
        await _anchors(did, registration=REGISTRATION_TX)
        before = await _answer(async_client, did)
        assert before["anchor_verified"] is True
        assert (before["anchor_source"], before["key_anchor_tx"]) == ("registration", REGISTRATION_TX)
        sk, pk = await _rotate(async_client, did, api_key, sk, pk)
        _assert_not_anchored(await _answer(async_client, did), pk)
        _, pk = await _rotate(async_client, did, api_key, sk, pk)
        _assert_not_anchored(await _answer(async_client, did), pk)
    finally:
        await _cleanup_history(did)


async def test_the_anchor_of_the_retired_key_is_not_named(async_client, credit_test_agent):
    """Neither here nor as keyAnchor in the DID document."""
    did, api_key, sk, pk = await _agent_with_key(credit_test_agent)
    try:
        await _anchors(did, registration=REGISTRATION_TX, key=KEY_TX, block=7)
        before = await _answer(async_client, did)
        assert (before["anchor_source"], before["key_anchor_tx"], before["key_anchor_block"]) == (
            "key_anchor", KEY_TX, 7)
        _, new = await _rotate(async_client, did, api_key, sk, pk)
        _assert_not_anchored(await _answer(async_client, did), new)
        doc = (await async_client.get(f"/identity/resolve/{did}")).json()
        assert "keyAnchor" not in doc["metadata"]
    finally:
        await _cleanup_history(did)


async def test_an_anchor_made_for_the_new_key_is_named(async_client, credit_test_agent):
    did, api_key, sk, pk = await _agent_with_key(credit_test_agent)
    try:
        _, new = await _rotate(async_client, did, api_key, sk, pk)
        await _anchors(did, registration=REGISTRATION_TX, key=NEW_KEY_TX, block=9)
        answer = await _answer(async_client, did)
        assert answer["public_key_hex"] == new.hex()
        assert answer["anchor_verified"] is True
        assert (answer["anchor_source"], answer["key_anchor_tx"], answer["key_anchor_block"]) == (
            "key_anchor", NEW_KEY_TX, 9)
    finally:
        await _cleanup_history(did)
