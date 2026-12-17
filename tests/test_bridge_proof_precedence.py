"""A bridge without a control proof never blocks a proven one, and
resolve-external says which kind of bridge it returns.

POST /identity/bridge-simple maps any external DID to the caller's own DID
without a proof (wallet_address ''). POST /identity/bridge proves control with
a signature by the wallet bound to the caller's DID. Both write did_bridges,
one row per external DID. Before this rule a bridge-simple row of another DID
answered the proven request with 409, and nothing removed the row, so whoever
called bridge-simple first held the external DID.

Now: a proven bridge replaces an unproven row of another DID; a proven row is
kept (409 for anyone else, also via bridge-simple). GET
/identity/resolve-external/{did} carries control_proof: "wallet_signature" or
"none". One definition of "proven": app/bridge_proof.py.

Invariant: docs/invariants/c-bridge-proof-precedence.yaml.
Needs the API rig in tests/conftest.py (sandbox database).
"""
import secrets
import uuid

import pytest


def _ext() -> str:
    return f"did:pkh:eip155:8453:0x{secrets.token_hex(20)}"


@pytest.fixture
def _no_rate_limit(app_with_lifespan):
    from app.main import limiter
    previous = limiter.enabled
    limiter.enabled = False
    yield
    limiter.enabled = previous


@pytest.fixture
async def bridges(app_with_lifespan, _no_rate_limit):
    """Removes every did_bridges row of the external DIDs a test used."""
    from app.main import db_pool
    seen: list[str] = []
    yield seen
    async with db_pool.acquire() as conn:
        for ext in seen:
            await conn.execute("DELETE FROM did_bridges WHERE external_did = $1", ext)


@pytest.fixture
def signature_ok(monkeypatch):
    """Stands in for the nonce store and the wallet signature check.

    Those two are tested on their own; here only what follows a valid proof
    is under test.
    """
    import app.main as m
    monkeypatch.setattr(m, "_verify_nonce", lambda did, nonce: True)
    monkeypatch.setattr(m, "_verify_wallet_signature", lambda *a, **k: True)


async def _bind_wallet(did: str) -> str:
    from app.main import db_pool
    wallet = "0x" + secrets.token_hex(20)
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE agents SET wallet_address = $1, wallet_chain = 'base' WHERE did = $2",
            wallet, did,
        )
    return wallet


async def _prove(client, key, did, wallet, ext):
    return await client.post(
        "/identity/bridge", headers={"X-API-Key": key},
        json={"external_did": ext, "moltrust_did": did, "wallet_address": wallet,
              "chain": "base", "proof": "0x" + "ab" * 65, "nonce": "n-" + uuid.uuid4().hex[:8]},
    )


async def _row(ext):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        return await conn.fetch(
            "SELECT moltrust_did, wallet_address FROM did_bridges WHERE external_did = $1", ext)


async def test_proven_bridge_replaces_unproven_claim(async_client, credit_test_agent, bridges,
                                                     signature_ok):
    claimant, claimant_key = await credit_test_agent()
    owner, owner_key = await credit_test_agent()
    wallet = await _bind_wallet(owner)
    ext = _ext()
    bridges.append(ext)

    r = await async_client.post("/identity/bridge-simple", headers={"X-API-Key": claimant_key},
                                json={"external_did": ext})
    assert r.status_code == 200, r.text

    r = await _prove(async_client, owner_key, owner, wallet, ext)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "bridged"
    rows = await _row(ext)
    assert [(x["moltrust_did"], x["wallet_address"]) for x in rows] == [(owner, wallet)]

    r = await async_client.get(f"/identity/resolve-external/{ext}")
    assert r.status_code == 200, r.text
    assert r.json()["moltrust_did"] == owner
    assert r.json()["control_proof"] == "wallet_signature"


async def test_unproven_claim_cannot_displace_proven_bridge(async_client, credit_test_agent,
                                                            bridges, signature_ok):
    owner, owner_key = await credit_test_agent()
    other, other_key = await credit_test_agent()
    wallet = await _bind_wallet(owner)
    ext = _ext()
    bridges.append(ext)

    r = await _prove(async_client, owner_key, owner, wallet, ext)
    assert r.status_code == 200, r.text

    r = await async_client.post("/identity/bridge-simple", headers={"X-API-Key": other_key},
                                json={"external_did": ext})
    assert r.status_code == 409, r.text
    assert [x["moltrust_did"] for x in await _row(ext)] == [owner]


async def test_proven_bridge_of_another_did_still_conflicts(async_client, credit_test_agent,
                                                            bridges, signature_ok):
    """Schweigeprobe for the replace rule: a proof never displaces a proof."""
    first, first_key = await credit_test_agent()
    second, second_key = await credit_test_agent()
    w1 = await _bind_wallet(first)
    w2 = await _bind_wallet(second)
    ext = _ext()
    bridges.append(ext)

    assert (await _prove(async_client, first_key, first, w1, ext)).status_code == 200
    r = await _prove(async_client, second_key, second, w2, ext)
    assert r.status_code == 409, r.text
    assert [x["moltrust_did"] for x in await _row(ext)] == [first]


async def test_resolve_external_names_missing_proof(async_client, credit_test_agent, bridges):
    did, key = await credit_test_agent()
    ext = _ext()
    bridges.append(ext)
    r = await async_client.post("/identity/bridge-simple", headers={"X-API-Key": key},
                                json={"external_did": ext})
    assert r.status_code == 200, r.text

    r = await async_client.get(f"/identity/resolve-external/{ext}")
    assert r.status_code == 200, r.text
    assert r.json()["moltrust_did"] == did
    assert r.json()["control_proof"] == "none"


async def test_bridge_simple_own_rebridge_unchanged(async_client, credit_test_agent, bridges):
    """Schweigeprobe: the caller's own repeat stays already_bridged."""
    did, key = await credit_test_agent()
    ext = _ext()
    bridges.append(ext)
    for expected in ("bridged", "already_bridged"):
        r = await async_client.post("/identity/bridge-simple", headers={"X-API-Key": key},
                                    json={"external_did": ext})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == expected


async def test_bridge_simple_label_with_markup_writes_nothing(async_client, credit_test_agent,
                                                              bridges):
    from app.main import db_pool
    did, key = await credit_test_agent()
    ext = _ext()
    bridges.append(ext)
    async with db_pool.acquire() as conn:
        await conn.execute("UPDATE agents SET display_name = 'anonymous' WHERE did = $1", did)

    r = await async_client.post("/identity/bridge-simple", headers={"X-API-Key": key},
                                json={"external_did": ext, "label": "x <img src=x onerror=y>"})
    assert r.status_code == 422, r.text
    assert await _row(ext) == []
    async with db_pool.acquire() as conn:
        assert await conn.fetchval("SELECT display_name FROM agents WHERE did = $1", did) == "anonymous"


def test_invariant_file_reads():
    """The guard is in the catalogue scripts/selftest.py loads, and it parses."""
    from pathlib import Path
    import yaml
    path = (Path(__file__).resolve().parent.parent / "docs" / "invariants"
            / "c-bridge-proof-precedence.yaml")
    inv = yaml.safe_load(path.read_text())
    assert inv["id"] == path.stem
    assert inv["abfrage"]["art"] == "sql"
    assert inv["erwartung"] == {"operator": "contains", "wert": "claimed-bound-wallets=0;"}
    assert "17.12.2026" in inv["herkunft"]
