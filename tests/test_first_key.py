"""POST /identity/first-key against the sandbox database (ops ERSTSCHLUESSEL-1224).

A DID registered without a key enters one, once: with the API key of the DID and
a signature by the new key over a challenge. Everything else is refused and
leaves the row as it was. Needs the API rig in tests/conftest.py.
"""
import asyncio

import pytest
import pytest_asyncio

from app.key_rotation import rotation_payload
from app.keyless_register import make_challenge
from tests.test_identity_revoke_rotate import _b64url, _key


@pytest.fixture(autouse=True)
def _no_rate_limit(monkeypatch, app_with_lifespan):
    import app.main as m
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)


@pytest_asyncio.fixture
async def agent(app_with_lifespan, credit_test_agent):
    """Factory for agents without a key; removes what the routes wrote beside `agents`."""
    from app.main import db_pool
    dids = []

    async def _make():
        did, api_key = await credit_test_agent(balance=100)
        dids.append(did)
        return did, api_key

    yield _make
    async with db_pool.acquire() as conn:
        for table in ("agent_first_key", "agent_key_history", "caep_events"):
            if await conn.fetchval("SELECT to_regclass($1)", table):
                await conn.execute(f"DELETE FROM {table} WHERE did = ANY($1::text[])", dids)


def _body(did, sk, pk, challenge=None, tag="moltrust-first-key/v1", signed_did=None):
    challenge = challenge or make_challenge()["challenge"]
    payload = "\n".join([tag, signed_did or did, pk.hex(), challenge]).encode()
    return {"did": did, "public_key": pk.hex(), "challenge": challenge,
            "signature": _b64url(sk.sign(payload))}


async def _post(client, body, api_key):
    return await client.post("/identity/first-key", json=body,
                             headers={"X-API-Key": api_key} if api_key else {})


async def _stored(did):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        return await conn.fetchval("SELECT public_key_hex FROM agents WHERE did = $1", did)


async def test_a_did_without_a_key_enters_one(async_client, agent):
    did, api_key = await agent()
    assert (await async_client.get(f"/identity/key/{did}")).status_code == 404
    sk, pk = _key()
    r = await _post(async_client, _body(did, sk, pk), api_key)
    assert r.status_code == 200, r.text
    assert r.json() == {"did": did, "key_in_force": f"{did}#key-1", "public_key_hex": pk.hex()}
    doc = (await async_client.get(f"/identity/resolve/{did}")).json()
    assert [(m["id"], m["publicKeyHex"]) for m in doc["verificationMethod"]] == [(f"{did}#key-1", pk.hex())]
    assert doc["authentication"] == [f"{did}#key-1"]


async def test_the_challenge_route_serves_this_route(async_client, agent):
    did, api_key = await agent()
    challenge = (await async_client.get("/identity/register-challenge")).json()["challenge"]
    r = await _post(async_client, _body(did, *_key(), challenge=challenge), api_key)
    assert r.status_code == 200, r.text


async def test_a_second_call_is_refused_and_names_the_rotation(async_client, agent):
    did, api_key = await agent()
    sk, pk = _key()
    body = _body(did, sk, pk)
    assert (await _post(async_client, body, api_key)).status_code == 200
    for again in (body, _body(did, sk, pk), _body(did, *_key())):
        r = await _post(async_client, again, api_key)
        assert r.status_code == 409, r.text
        assert "/identity/rotate-key" in r.json()["detail"]
    assert await _stored(did) == pk.hex()


async def test_two_calls_at_once_enter_one_key(async_client, agent):
    did, api_key = await agent()
    pairs = [_key() for _ in range(4)]
    answers = await asyncio.gather(*(_post(async_client, _body(did, sk, pk), api_key) for sk, pk in pairs))
    assert sorted(r.status_code for r in answers) == [200, 409, 409, 409]
    winner = next(r for r in answers if r.status_code == 200)
    assert await _stored(did) == winner.json()["public_key_hex"]


async def test_the_key_is_replaced_only_through_the_rotation(async_client, agent):
    did, api_key = await agent()
    sk, pk = _key()
    assert (await _post(async_client, _body(did, sk, pk), api_key)).status_code == 200
    _, new = _key()
    r = await async_client.post("/identity/rotate-key", headers={"X-API-Key": api_key}, json={
        "did": did, "new_public_key": new.hex(),
        "signature": _b64url(sk.sign(rotation_payload(did, pk.hex(), new.hex())))})
    assert r.status_code == 200, r.text
    assert r.json()["key_in_force"] == f"{did}#key-2"
    r = await _post(async_client, _body(did, *_key()), api_key)
    assert r.status_code == 409
    assert await _stored(did) == new.hex()


async def test_the_history_dates_the_key_from_its_entry(async_client, agent):
    """Not from the registration: the DID had no key until then."""
    from app.main import db_pool
    did, api_key = await agent()
    async with db_pool.acquire() as conn:
        await conn.execute("UPDATE agents SET created_at = now() - interval '90 days' WHERE did = $1", did)
    sk, pk = _key()
    assert (await _post(async_client, _body(did, sk, pk), api_key)).status_code == 200
    _, new = _key()
    r = await async_client.post("/identity/rotate-key", headers={"X-API-Key": api_key}, json={
        "did": did, "new_public_key": new.hex(),
        "signature": _b64url(sk.sign(rotation_payload(did, pk.hex(), new.hex())))})
    assert r.status_code == 200, r.text
    async with db_pool.acquire() as conn:
        assert await conn.fetchval(
            "SELECT added_at > now() - interval '1 hour' FROM agent_key_history WHERE did = $1", did)


async def test_a_did_whose_key_was_cleared_by_hand_stays_closed(async_client, agent):
    from app.main import db_pool
    did, api_key = await agent()
    assert (await _post(async_client, _body(did, *_key()), api_key)).status_code == 200
    async with db_pool.acquire() as conn:
        await conn.execute("UPDATE agents SET public_key_hex = NULL WHERE did = $1", did)
    assert (await _post(async_client, _body(did, *_key()), api_key)).status_code == 409
    assert await _stored(did) is None


async def test_an_api_key_is_required_and_has_to_be_the_one_of_the_did(async_client, agent):
    did, _ = await agent()
    _, other = await agent()
    body = _body(did, *_key())
    assert (await _post(async_client, body, None)).status_code in (401, 403)
    assert (await _post(async_client, body, "mt_" + "0" * 32)).status_code in (401, 403)
    assert (await _post(async_client, body, other)).status_code == 403
    assert await _stored(did) is None


async def test_an_api_key_stored_as_its_digest_is_accepted(async_client, agent):
    """The row holds the digest (FIX-APIKEY-HASH); the caller sends the key."""
    import app.main as m
    did, api_key = await agent()
    async with m.db_pool.acquire() as conn:
        stored = await conn.fetchval("SELECT key FROM api_keys WHERE owner_did = $1", did)
    assert stored != api_key
    m.API_KEYS.discard(api_key)  # the fixture lists the key itself; production loads digests
    m.API_KEY_DIGESTS.add(stored)
    assert (await _post(async_client, _body(did, *_key()), api_key)).status_code == 200


async def test_the_new_key_has_to_sign_this_entry(async_client, agent):
    did, api_key = await agent()
    other_did, _ = await agent()
    sk, pk = _key()
    foreign, _ = _key()
    challenge = make_challenge()["challenge"]
    good = _body(did, sk, pk, challenge)
    for name, body in {
        "signature by another key": _body(did, foreign, pk, challenge),
        "signature for another DID": _body(did, sk, pk, challenge, signed_did=other_did),
        "the bare challenge, as register-pop signs it": {**good, "signature": _b64url(sk.sign(challenge.encode()))},
        "another challenge": {**good, "challenge": make_challenge()["challenge"]},
        "another payload tag": _body(did, sk, pk, challenge, tag="moltrust-rotate-key/v1"),
        "no signature": {**good, "signature": ""},
        "not base64url": {**good, "signature": "äö"},
    }.items():
        r = await _post(async_client, body, api_key)
        assert r.status_code == 401, (name, r.status_code, r.text)
    assert await _stored(did) is None


@pytest.mark.parametrize("challenge", ["", "x", "ä.1.ä", "0" * 32 + ".9999999999." + "0" * 64])
async def test_a_challenge_we_did_not_issue_is_refused(async_client, agent, challenge):
    did, api_key = await agent()
    sk, pk = _key()
    body = {**_body(did, sk, pk), "challenge": challenge}
    r = await _post(async_client, body, api_key)
    assert r.status_code in (400, 422), r.text
    assert await _stored(did) is None


async def test_an_expired_challenge_is_refused(async_client, agent):
    did, api_key = await agent()
    r = await _post(async_client, _body(did, *_key(), challenge=make_challenge(now=1_000_000)["challenge"]), api_key)
    assert r.status_code == 400
    assert await _stored(did) is None


@pytest.mark.parametrize("public_key", ["", "00" * 31, "not a key", "zz" * 32])
async def test_a_malformed_key_is_refused(async_client, agent, public_key):
    did, api_key = await agent()
    r = await _post(async_client, {**_body(did, *_key()), "public_key": public_key}, api_key)
    assert r.status_code == 422
    assert await _stored(did) is None


async def test_a_revoked_did_takes_no_key(async_client, agent):
    did, api_key = await agent()
    r = await async_client.post("/identity/revoke", json={"did": did, "reason": "test"},
                                headers={"X-API-Key": api_key})
    assert r.status_code == 200, r.text
    r = await _post(async_client, _body(did, *_key()), api_key)
    assert r.status_code in (403, 409)
    assert await _stored(did) is None


async def test_a_key_in_use_or_retired_is_refused(async_client, agent):
    did_a, key_a = await agent()
    did_b, key_b = await agent()
    sk, pk = _key()
    assert (await _post(async_client, _body(did_a, sk, pk), key_a)).status_code == 200
    assert (await _post(async_client, _body(did_b, sk, pk), key_b)).status_code == 409  # in use
    _, new = _key()
    r = await async_client.post("/identity/rotate-key", headers={"X-API-Key": key_a}, json={
        "did": did_a, "new_public_key": new.hex(),
        "signature": _b64url(sk.sign(rotation_payload(did_a, pk.hex(), new.hex())))})
    assert r.status_code == 200, r.text
    assert (await _post(async_client, _body(did_b, sk, pk), key_b)).status_code == 409  # retired
    assert await _stored(did_b) is None


async def test_one_key_sent_for_two_dids_at_once_is_entered_once(async_client, agent):
    """The unique index decides, and the loser reads 409, not 500."""
    (did_a, key_a), (did_b, key_b) = await agent(), await agent()
    sk, pk = _key()
    answers = await asyncio.gather(_post(async_client, _body(did_a, sk, pk), key_a),
                                   _post(async_client, _body(did_b, sk, pk), key_b))
    assert sorted(r.status_code for r in answers) == [200, 409], [r.text for r in answers]


async def test_the_registration_anchor_is_not_named_for_a_later_key(async_client, agent):
    """The anchor of the registration was made before this key existed."""
    from app.main import db_pool
    did, api_key = await agent()
    async with db_pool.acquire() as conn:
        await conn.execute("UPDATE agents SET base_tx_hash = $1 WHERE did = $2", "0x" + "ab" * 32, did)
    assert (await _post(async_client, _body(did, *_key()), api_key)).status_code == 200
    answer = (await async_client.get(f"/identity/key/{did}")).json()
    assert answer["anchor_verified"] is False
    assert answer["anchor_source"] is None and answer["key_anchor_tx"] is None


async def test_the_refused_rotation_names_this_route(async_client, agent):
    did, api_key = await agent()
    r = await async_client.post("/identity/rotate-key", headers={"X-API-Key": api_key},
                                json={"did": did, "new_public_key": _key()[1].hex(), "signature": "AA"})
    assert r.status_code == 409
    assert "/identity/first-key" in r.json()["detail"]
