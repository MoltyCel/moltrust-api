"""One identifier, one spelling: wallet binding, wallet lookups, DID and SPIFFE
validators (ops KLASSEN-SWEEP-1219, class K5).

- POST /identity/bind: an EVM address is the same wallet in any case. A
  wallet bound to one DID is refused for another DID in every spelling, and
  the stored form is the canonical one (app/wallet_address.py).
- GET /wallet/{address} and GET /identity/erc8004/{address}: a lookup in one
  spelling finds a wallet stored in another, including the revocation.
- The did:moltrust, DID and SPIFFE validators refuse a trailing newline.

Invariant: docs/invariants/c-identifier-one-spelling.yaml. The DB tests need
the API rig in tests/conftest.py (sandbox database); the validator tests do not.
"""
import datetime
import secrets
import time
import uuid

import pytest

HEX_DID = "did:moltrust:d34ed796a4dc4698"


def _checksum(addr: str) -> str:
    from web3 import Web3
    return Web3.to_checksum_address(addr)


def _wallet_with_letters() -> str:
    """A lower-case address whose EIP-55 form differs from it."""
    while True:
        w = "0x" + secrets.token_hex(20)
        if _checksum(w) != w:
            return w


# --------------------------------------------------------------------- fixtures

@pytest.fixture
def _no_rate_limit(app_with_lifespan):
    from app.main import limiter
    previous = limiter.enabled
    limiter.enabled = False
    yield
    limiter.enabled = previous


@pytest.fixture
async def bind_rig(app_with_lifespan, _no_rate_limit, monkeypatch):
    """Stands in for the nonce store, the wallet signature and the IPR record.

    Those are tested on their own; here only what follows a valid proof is
    under test. agents.wallet_signature exists in production and is added here
    if the test database lacks it.
    """
    import app.main as m
    import app.swarm.interaction_proof as ipr

    monkeypatch.setattr(m, "NONCE_SECRET", m.NONCE_SECRET or "test-nonce-secret")
    monkeypatch.setattr(m, "_verify_nonce", lambda did, nonce: True)
    monkeypatch.setattr(m, "_verify_wallet_signature", lambda *a, **k: True)

    async def _no_ipr(*a, **k):
        return None
    monkeypatch.setattr(ipr, "create_interaction_proof", _no_ipr)

    async with m.db_pool.acquire() as conn:
        has = await conn.fetchval(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name = 'agents' AND column_name = 'wallet_signature'")
        if not has:
            await conn.execute("ALTER TABLE agents ADD COLUMN IF NOT EXISTS wallet_signature TEXT")


async def _bind(client, key, did, wallet):
    return await client.post(
        "/identity/bind", headers={"X-API-Key": key},
        json={"did": did, "wallet_address": wallet, "wallet_chain": "ethereum",
              "wallet_signature": "0x" + "ab" * 65, "nonce": f"{int(time.time())}:{uuid.uuid4().hex[:8]}"},
    )


async def _stored(did):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        return await conn.fetchval("SELECT wallet_address FROM agents WHERE did = $1", did)


# ------------------------------------------------------------ K5-02 /identity/bind

async def test_one_wallet_in_two_spellings_binds_one_did(async_client, credit_test_agent, bind_rig):
    first, first_key = await credit_test_agent()
    second, second_key = await credit_test_agent()
    third, third_key = await credit_test_agent()
    wallet = _wallet_with_letters()

    r = await _bind(async_client, first_key, first, wallet)
    assert r.status_code == 200, r.text

    r = await _bind(async_client, second_key, second, _checksum(wallet))
    assert r.status_code == 409, r.text
    r = await _bind(async_client, third_key, third, "0x" + wallet[2:].upper())
    assert r.status_code == 409, r.text

    assert await _stored(second) is None
    assert await _stored(third) is None


async def test_a_wallet_bound_in_checksum_case_is_stored_lower_case(async_client, credit_test_agent,
                                                                    bind_rig):
    did, key = await credit_test_agent()
    wallet = _wallet_with_letters()
    r = await _bind(async_client, key, did, _checksum(wallet))
    assert r.status_code == 200, r.text
    assert await _stored(did) == wallet


async def test_an_older_row_in_another_spelling_still_blocks(async_client, credit_test_agent, bind_rig):
    """Rows written before the canonical form keep the caller's spelling."""
    from app.main import db_pool
    holder, _ = await credit_test_agent()
    other, other_key = await credit_test_agent()
    wallet = _wallet_with_letters()
    async with db_pool.acquire() as conn:
        await conn.execute("UPDATE agents SET wallet_address = $1, wallet_chain = 'base' WHERE did = $2",
                           _checksum(wallet), holder)
    r = await _bind(async_client, other_key, other, wallet)
    assert r.status_code == 409, r.text


async def test_two_different_wallets_bind_two_dids(async_client, credit_test_agent, bind_rig):
    """Schweigeprobe: different wallets are not collapsed into one."""
    a, a_key = await credit_test_agent()
    b, b_key = await credit_test_agent()
    assert (await _bind(async_client, a_key, a, _wallet_with_letters())).status_code == 200
    assert (await _bind(async_client, b_key, b, _wallet_with_letters())).status_code == 200


def test_a_solana_address_keeps_its_case():
    from app.wallet_address import canonical_wallet_address, is_evm_address
    sol = "7EcDhSYGxXyscszYEp35KHN8vvw3svAuLKTzXwCFLtV"
    assert canonical_wallet_address(sol) == sol
    assert not is_evm_address(sol)
    assert canonical_wallet_address("0xAbCdEf0123456789aBcDeF0123456789AbCdEf01") == \
        "0xabcdef0123456789abcdef0123456789abcdef01"
    assert not is_evm_address("0xabcdef0123456789abcdef0123456789abcdef01\n")


# -------------------------------------------------- K5-03 lookups by wallet address

@pytest.fixture
async def wallet_agent(app_with_lifespan, _no_rate_limit):
    """Factory: an agent whose wallet is stored as given, optionally revoked."""
    from app.main import db_pool
    created: list[str] = []

    async def _make(stored_wallet: str, revoked: bool = False) -> str:
        did = f"did:moltrust:{uuid.uuid4().hex[:16]}"
        async with db_pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO agents (did, display_name, platform, agent_type, "
                "wallet_address, wallet_chain, wallet_bound_at) "
                "VALUES ($1, $2, 'test', 'external', $3, 'base', $4)",
                did, f"k5-{did[-8:]}", stored_wallet, datetime.datetime.utcnow(),
            )
            if revoked:
                await conn.execute(
                    "UPDATE agents SET revoked_at = now(), revocation_reason = $1 WHERE did = $2",
                    "test: key compromised", did,
                )
        created.append(did)
        return did

    yield _make

    async with db_pool.acquire() as conn:
        for did in created:
            await conn.execute("DELETE FROM trust_score_cache WHERE did = $1", did)
            await conn.execute("DELETE FROM agents WHERE did = $1", did)


async def test_wallet_lookup_in_lower_case_finds_a_checksum_row_and_its_revocation(
        async_client, wallet_agent):
    wallet = _wallet_with_letters()
    did = await wallet_agent(_checksum(wallet), revoked=True)

    body = (await async_client.get(f"/wallet/{wallet}")).json()
    assert body["did"] == did
    assert body["registered"] is True
    assert body["grade"] == "REVOKED"

    r = await async_client.get(f"/identity/erc8004/{wallet}")
    assert r.status_code == 200, r.text
    assert r.json()["moltrust_did"] == did
    assert r.json()["verified"] is False


async def test_wallet_lookup_in_checksum_case_finds_a_lower_case_row(async_client, wallet_agent):
    wallet = _wallet_with_letters()
    did = await wallet_agent(wallet)

    body = (await async_client.get(f"/wallet/{_checksum(wallet)}")).json()
    assert body["did"] == did

    r = await async_client.get(f"/identity/erc8004/{_checksum(wallet)}")
    assert r.status_code == 200, r.text
    assert r.json()["moltrust_did"] == did


async def test_an_unknown_wallet_stays_unknown(async_client, wallet_agent):
    """Schweigeprobe: case folding does not match a different wallet."""
    await wallet_agent(_wallet_with_letters())
    other = _wallet_with_letters()
    assert (await async_client.get(f"/wallet/{other}")).json()["found"] is False
    assert (await async_client.get(f"/identity/erc8004/{other}")).status_code == 404


# -------------------------------------------------- K5-07 validators and a final "\n"

def test_did_patterns_refuse_a_trailing_newline():
    from app.did_patterns import DID_ISSUE_PATTERN, DID_RESOLVE_PATTERN
    for p in (DID_ISSUE_PATTERN, DID_RESOLVE_PATTERN):
        assert p.match(HEX_DID)
        assert not p.match(HEX_DID + "\n")


def test_main_patterns_refuse_a_trailing_newline():
    import app.main as m
    assert m.DID_PATTERN.match(HEX_DID) and not m.DID_PATTERN.match(HEX_DID + "\n")
    assert m.DID_ANY_METHOD_PATTERN.match("did:web:example.com")
    assert not m.DID_ANY_METHOD_PATTERN.match("did:web:example.com\n")
    spiffe = "spiffe://example.org/ns/default/sa/agent"
    assert m.SPIFFE_URI_PATTERN.match(spiffe)
    assert not m.SPIFFE_URI_PATTERN.match(spiffe + "\n")


def test_address_patterns_refuse_a_trailing_newline():
    from app import payment_address
    from app.foreign_proof import erc8004 as fp
    addr = "0x" + "ab" * 20
    for p in (payment_address._ADDRESS_RE, fp._ADDR):
        assert p.match(addr) and not p.match(addr + "\n")
    assert fp._REGISTRY.match(f"eip155:8453:{addr}")
    assert not fp._REGISTRY.match(f"eip155:8453:{addr}\n")


def test_request_models_refuse_a_trailing_newline():
    from pydantic import ValidationError
    import app.main as m
    good = {"did": HEX_DID, "wallet_address": "0x" + "ab" * 20, "wallet_chain": "base",
            "wallet_signature": "0x", "nonce": "1:x"}
    m.WalletBindRequest(**good)
    with pytest.raises(ValidationError):
        m.WalletBindRequest(**{**good, "did": HEX_DID + "\n"})
    with pytest.raises(ValidationError):
        m.WalletBindRequest(**{**good, "wallet_address": good["wallet_address"] + "\n"})
