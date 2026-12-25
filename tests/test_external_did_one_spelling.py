"""K5-06: one external DID is one bridge, however it is written.

did_bridges.external_did is unique as text. did:ethr and did:pkh addresses are
hex in any case, did:web domains are case-insensitive, and each spelling got a
row of its own: a second caller could attach another spelling of a DID whose
control somebody had proven, resolve-external answered with that caller, and one
external agent could import its score once per spelling (ops KLASSEN-SWEEP-1219).

Unit tests of app/external_did.py, then the routes on the sandbox database.
"""
import hashlib
import secrets
import uuid

import pytest

ADDR = "0xAbCdEf0123456789aBcDeF0123456789AbCdEf01"
LOW = ADDR.lower()


@pytest.mark.parametrize("sent,stored", [
    (f"did:ethr:{ADDR}", f"did:ethr:{LOW}"),
    (f"did:ethr:mainnet:{ADDR}", f"did:ethr:{LOW}"),
    (f"did:ethr:0x1:{LOW}", f"did:ethr:{LOW}"),
    (f"did:ethr:base:{ADDR}", f"did:ethr:0x2105:{LOW}"),
    (f"did:ethr:0x2105:{ADDR}", f"did:ethr:0x2105:{LOW}"),
    (f"did:ethr:0x02{'Ab' * 32}", f"did:ethr:0x02{'ab' * 32}"),
    (f"did:pkh:eip155:8453:{ADDR}", f"did:pkh:eip155:8453:{LOW}"),
    ("did:web:Example.COM", "did:web:example.com"),
    ("did:web:Example.com%3a8443:Agents:Bob", "did:web:example.com%3A8443:Agents:Bob"),
])
def test_equivalent_spellings_have_one_form(sent, stored):
    from app.external_did import canonical_external_did
    assert canonical_external_did(sent) == stored
    assert canonical_external_did(stored) == stored


@pytest.mark.parametrize("did", [
    "did:key:z6MkhaXgBZDvotDkL5257faiztiGiC2QtKLGpbnnEGta2doK",      # base58, case is content
    "did:pkh:solana:4sGjMW1sUnHzSxGspuhpqLDx6wiyjNtZ:CKg5d12Jhpej1JqtmxLJgaFqqeYjxgPqToJ4LBdvG9Ev",
    f"did:ethr:0x2105:{LOW}", "did:ethr:unknown-net:0x12", "did:web:example.com:Path",
    "did:moltbook:Some-Agent", "did:web:", "did:ethr:", "did:",
])
def test_other_methods_stay_as_sent(did):
    from app.external_did import canonical_external_did
    assert canonical_external_did(did) == did


# --- the routes ---------------------------------------------------------------

@pytest.fixture
async def rig(app_with_lifespan, monkeypatch):
    import app.main as m
    monkeypatch.setattr(m.limiter, "enabled", False)
    monkeypatch.setattr(m, "_verify_nonce", lambda did, nonce: True)
    monkeypatch.setattr(m, "_verify_wallet_signature", lambda *a, **k: True)
    address = "0x" + secrets.token_hex(20)
    yield address
    async with m.db_pool.acquire() as conn:
        await conn.execute("DELETE FROM endorsements WHERE evidence_hash = ANY($1::text[])",
                           [hashlib.sha256(f"{d}:generic".encode()).hexdigest() for d in _spellings(address)])
        await conn.execute("DELETE FROM did_bridges WHERE lower(external_did) LIKE '%' || $1", address)


def _spellings(address):
    return [f"did:ethr:{address}", f"did:ethr:0x{address[2:].upper()}", f"did:ethr:mainnet:{address}"]


async def _prove(client, did, key, ext):
    import app.main as m
    wallet = "0x" + ext[-40:].lower()  # the account the DID names
    async with m.db_pool.acquire() as conn:
        await conn.execute("UPDATE agents SET wallet_address = $1, wallet_chain = 'base' WHERE did = $2", wallet, did)
    return await client.post("/identity/bridge", headers={"X-API-Key": key}, json={
        "external_did": ext, "moltrust_did": did, "wallet_address": wallet, "chain": "base",
        "proof": "0x" + "ab" * 65, "nonce": "n-" + uuid.uuid4().hex[:8]})


async def _rows(address):
    import app.main as m
    async with m.db_pool.acquire() as conn:
        return [tuple(r) for r in await conn.fetch(
            "SELECT external_did, moltrust_did FROM did_bridges WHERE lower(external_did) LIKE '%' || $1", address)]


async def test_another_spelling_of_a_proven_did_is_taken(async_client, credit_test_agent, rig):
    owner, owner_key = await credit_test_agent()
    _, other_key = await credit_test_agent()
    lower, upper, network = _spellings(rig)
    assert (await _prove(async_client, owner, owner_key, upper)).status_code == 200
    for ext in (lower, upper, network):
        r = await async_client.post("/identity/bridge-simple", headers={"X-API-Key": other_key},
                                    json={"external_did": ext})
        assert r.status_code == 409, f"{ext}: {r.text}"
        r = await async_client.get(f"/identity/resolve-external/{ext}")
        assert r.status_code == 200, f"{ext}: {r.text}"
        assert (r.json()["moltrust_did"], r.json()["control_proof"]) == (owner, "wallet_signature")
    assert await _rows(rig) == [(lower, owner)]


async def test_a_proof_replaces_an_unproven_row_in_another_spelling(async_client, credit_test_agent, rig):
    import app.main as m
    claimant, _ = await credit_test_agent()
    owner, owner_key = await credit_test_agent()
    lower, upper, _ = _spellings(rig)
    async with m.db_pool.acquire() as conn:  # a row from before the canonical form
        await conn.execute("INSERT INTO did_bridges (external_did, moltrust_did, chain, wallet_address) "
                           "VALUES ($1, $2, 'external', '')", upper, claimant)
    assert (await async_client.get(f"/identity/resolve-external/{upper}")).json()["moltrust_did"] == claimant
    assert (await _prove(async_client, owner, owner_key, upper)).status_code == 200
    r = await async_client.get(f"/identity/resolve-external/{upper}")
    assert (r.json()["moltrust_did"], r.json()["control_proof"]) == (owner, "wallet_signature")


async def test_one_external_did_imports_its_score_once(async_client, credit_test_agent, rig):
    import app.main as m
    owner, key = await credit_test_agent()
    lower, upper, network = _spellings(rig)
    assert (await _prove(async_client, owner, key, lower)).status_code == 200
    for ext in (lower, upper, network):
        await _prove(async_client, owner, key, ext)
        r = await async_client.post("/identity/import-score", headers={"X-API-Key": key}, json={
            "moltrust_did": owner, "external_did": ext, "external_score": 0.5, "external_system": "generic"})
        assert r.status_code == 200, f"{ext}: {r.text}"
    async with m.db_pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM endorsements WHERE endorsed_did = $1", owner) == 1
