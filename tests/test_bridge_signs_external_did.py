"""The wallet signature of POST /identity/bridge covers the external DID it records.

Class K6 (ops KLASSEN-SWEEP-1219): a verifier binds every input field it
trusts. The bridge records body.external_did as controlled by the wallet
bound to the caller's DID, so the signed message names it:

    MolTrust DID Bridge
    DID: <moltrust_did>
    External DID: <external_did>
    Wallet: <wallet_address>
    Nonce: <nonce>
    Chain: <chain>

A signature over the bind message ("MolTrust DID Binding", no external DID)
or over another external DID does not prove a bridge. The bind message of
POST /identity/bind is unchanged. Registry: docs/verifiers/registry.yaml
(api-identity-bridge), invariant docs/invariants/c-verifier-binds-input.yaml.

The first block needs no database; the route tests need the API rig in
tests/conftest.py (sandbox database).
"""
import secrets
import uuid

import pytest

DID = "did:moltrust:" + "a1" * 8
NONCE = "1700000000:0123456789abcdef"


def _bind_msg(did, wallet, nonce, chain):
    return f"MolTrust DID Binding\nDID: {did}\nWallet: {wallet}\nNonce: {nonce}\nChain: {chain}"


def _bridge_msg(did, ext, wallet, nonce, chain):
    return (f"MolTrust DID Bridge\nDID: {did}\nExternal DID: {ext}\n"
            f"Wallet: {wallet}\nNonce: {nonce}\nChain: {chain}")


def _evm_sign(acct, text):
    from eth_account import Account
    from eth_account.messages import encode_defunct
    signed = Account.sign_message(encode_defunct(text=text), private_key=acct.key)
    return "0x" + bytes(signed.signature).hex()


@pytest.fixture
def acct():
    from eth_account import Account
    return Account.create()


def _ext():
    # A method that names no address: the address rule has its own tests at the end.
    return f"did:example:{secrets.token_hex(16)}"


# --- the signature check, no database -------------------------------------------

def test_bridge_signature_verifies_for_its_external_did(acct):
    from app.main import _verify_wallet_signature
    ext = _ext()
    sig = _evm_sign(acct, _bridge_msg(DID, ext, acct.address, NONCE, "base"))
    assert _verify_wallet_signature(DID, acct.address, "base", NONCE, sig, external_did=ext) is True


def test_bridge_signature_does_not_carry_over_to_another_external_did(acct):
    from app.main import _verify_wallet_signature
    ext, other = _ext(), _ext()
    sig = _evm_sign(acct, _bridge_msg(DID, ext, acct.address, NONCE, "base"))
    assert _verify_wallet_signature(DID, acct.address, "base", NONCE, sig, external_did=other) is False


def test_bind_signature_is_no_bridge_proof(acct):
    """The bind message names no external DID, so it proves no bridge."""
    from app.main import _verify_wallet_signature
    sig = _evm_sign(acct, _bind_msg(DID, acct.address, NONCE, "base"))
    assert _verify_wallet_signature(DID, acct.address, "base", NONCE, sig, external_did=_ext()) is False


def test_bind_signature_unchanged(acct):
    """Schweigeprobe: POST /identity/bind keeps its message."""
    from app.main import _verify_wallet_signature
    sig = _evm_sign(acct, _bind_msg(DID, acct.address, NONCE, "base"))
    assert _verify_wallet_signature(DID, acct.address, "base", NONCE, sig) is True


def test_bridge_signature_on_solana():
    # base58 is imported by the Solana branch but is not in requirements.txt.
    base58 = pytest.importorskip("base58")
    import nacl.signing
    from app.main import _verify_wallet_signature
    key = nacl.signing.SigningKey.generate()
    wallet = base58.b58encode(bytes(key.verify_key)).decode()
    ext, other = _ext(), _ext()
    sig = base58.b58encode(key.sign(_bridge_msg(DID, ext, wallet, NONCE, "solana").encode()).signature).decode()
    assert _verify_wallet_signature(DID, wallet, "solana", NONCE, sig, external_did=ext) is True
    assert _verify_wallet_signature(DID, wallet, "solana", NONCE, sig, external_did=other) is False
    bind_sig = base58.b58encode(key.sign(_bind_msg(DID, wallet, NONCE, "solana").encode()).signature).decode()
    assert _verify_wallet_signature(DID, wallet, "solana", NONCE, bind_sig, external_did=ext) is False


@pytest.mark.parametrize("ext", ["did:example:a\nWallet: 0xabc", "did:example:a\rb", "did:example:\x00", "did:example:\x7f"])
def test_external_did_with_a_line_break_is_refused(ext):
    """The external DID is one line of the signed message and cannot add a line."""
    from pydantic import ValidationError
    from app.main import DIDBridgeRequest
    with pytest.raises(ValidationError):
        DIDBridgeRequest(external_did=ext, moltrust_did=DID, wallet_address="0xabc",
                         chain="base", proof="0x00", nonce=NONCE)


def test_plain_external_did_is_accepted():
    from app.main import DIDBridgeRequest
    ext = _ext()
    assert DIDBridgeRequest(external_did=ext, moltrust_did=DID, wallet_address="0xabc",
                            chain="base", proof="0x00", nonce=NONCE).external_did == ext


# --- the route, against the sandbox database ---------------------------------------

@pytest.fixture
def _no_rate_limit(app_with_lifespan):
    from app.main import limiter
    previous = limiter.enabled
    limiter.enabled = False
    yield
    limiter.enabled = previous


@pytest.fixture
async def bridges(app_with_lifespan, _no_rate_limit):
    from app.main import db_pool
    seen: list[str] = []
    yield seen
    async with db_pool.acquire() as conn:
        for ext in seen:
            await conn.execute("DELETE FROM did_bridges WHERE external_did = $1", ext)


@pytest.fixture
def nonce_ok(monkeypatch):
    """Stands in for the nonce store only; the signature check stays real."""
    import app.main as m
    monkeypatch.setattr(m, "_verify_nonce", lambda did, nonce: True)


async def _bind_wallet(did, address):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE agents SET wallet_address = $1, wallet_chain = 'base' WHERE did = $2", address, did)


async def _bridge(client, key, did, wallet, ext, proof, nonce):
    return await client.post(
        "/identity/bridge", headers={"X-API-Key": key},
        json={"external_did": ext, "moltrust_did": did, "wallet_address": wallet,
              "chain": "base", "proof": proof, "nonce": nonce})


async def _rows(ext):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        return await conn.fetch("SELECT moltrust_did FROM did_bridges WHERE external_did = $1", ext)


async def test_route_refuses_bind_signature_as_bridge(async_client, credit_test_agent, bridges,
                                                      nonce_ok, acct):
    did, key = await credit_test_agent()
    await _bind_wallet(did, acct.address)
    ext = _ext()
    bridges.append(ext)
    nonce = "n-" + uuid.uuid4().hex[:8]
    proof = _evm_sign(acct, _bind_msg(did, acct.address, nonce, "base"))
    r = await _bridge(async_client, key, did, acct.address, ext, proof, nonce)
    assert r.status_code == 401, r.text
    assert await _rows(ext) == []


async def test_route_refuses_signature_for_another_external_did(async_client, credit_test_agent,
                                                                bridges, nonce_ok, acct):
    did, key = await credit_test_agent()
    await _bind_wallet(did, acct.address)
    signed_for, recorded = _ext(), _ext()
    bridges.extend([signed_for, recorded])
    nonce = "n-" + uuid.uuid4().hex[:8]
    proof = _evm_sign(acct, _bridge_msg(did, signed_for, acct.address, nonce, "base"))
    r = await _bridge(async_client, key, did, acct.address, recorded, proof, nonce)
    assert r.status_code == 401, r.text
    assert await _rows(recorded) == []


async def test_route_accepts_signature_over_its_external_did(async_client, credit_test_agent,
                                                             bridges, nonce_ok, acct):
    """Schweigeprobe: the documented message bridges."""
    did, key = await credit_test_agent()
    await _bind_wallet(did, acct.address)
    ext = _ext()
    bridges.append(ext)
    nonce = "n-" + uuid.uuid4().hex[:8]
    proof = _evm_sign(acct, _bridge_msg(did, ext, acct.address, nonce, "base"))
    r = await _bridge(async_client, key, did, acct.address, ext, proof, nonce)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "bridged"
    assert [x["moltrust_did"] for x in await _rows(ext)] == [did]


async def test_nonce_names_the_bridge_message(async_client, app_with_lifespan, _no_rate_limit,
                                              monkeypatch):
    """A client learns the bridge message from GET /identity/nonce."""
    import app.main as m
    monkeypatch.setattr(m, "NONCE_SECRET", m.NONCE_SECRET or "test-nonce-secret")
    r = await async_client.get("/identity/nonce", params={"did": DID, "chain": "base"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["message_template"].startswith("MolTrust DID Binding\n")
    assert body["bridge_message_template"] == _bridge_msg(
        DID, "<external-did>", "<your-wallet>", body["nonce"], "base")


# --- a DID that names an address is bridged by that address ---------------------------
#
# The signature shows who holds the bound wallet. did:pkh and did:ethr name the
# account that controls them, so another wallet proves nothing about such a DID.

@pytest.mark.parametrize("prefix", ["did:pkh:eip155:8453:", "did:pkh:eip155:1:", "did:ethr:", "did:ethr:0x2105:", "did:ethr:base:"])
async def test_route_refuses_a_did_of_another_address(async_client, credit_test_agent, bridges, nonce_ok, acct, prefix):
    did, key = await credit_test_agent()
    await _bind_wallet(did, acct.address)
    ext = prefix + "0x" + secrets.token_hex(20)
    bridges.append(ext)
    nonce = "n-" + uuid.uuid4().hex[:8]
    proof = _evm_sign(acct, _bridge_msg(did, ext, acct.address, nonce, "base"))
    r = await _bridge(async_client, key, did, acct.address, ext, proof, nonce)
    assert r.status_code == 403, r.text
    assert await _rows(ext) == []


@pytest.mark.parametrize("spelling", [str, str.lower])
async def test_route_bridges_the_did_of_its_own_address(async_client, credit_test_agent, bridges, nonce_ok, acct, spelling):
    did, key = await credit_test_agent()
    await _bind_wallet(did, acct.address)
    ext = "did:pkh:eip155:8453:" + spelling(acct.address)
    bridges.append(ext)
    bridges.append(ext.lower())
    nonce = "n-" + uuid.uuid4().hex[:8]
    proof = _evm_sign(acct, _bridge_msg(did, ext, acct.address, nonce, "base"))
    r = await _bridge(async_client, key, did, acct.address, ext, proof, nonce)
    assert r.status_code == 200, r.text


def test_the_address_a_did_names():
    from app.bridge_proof import named_address
    sol = "CKg5d12Jhpej1JqtmxLJgaFqqeYjxgPqToJ4LBdvG9Ev"
    a = "0x" + "aB" * 20
    assert named_address(f"did:pkh:eip155:8453:{a}") == a
    assert named_address(f"did:ethr:{a}") == a
    assert named_address(f"did:ethr:0x2105:{a}") == a
    assert named_address(f"did:pkh:solana:4sGjMW1sUnHzSxGspuhpqLDx6wiyjNtZ:{sol}") == sol
    # did:ethr with a public key names a key: no wallet address equals it, so it is not bridged by one.
    assert named_address("did:ethr:0x02" + "ab" * 32) == "0x02" + "ab" * 32
    for other in ("did:web:example.com", "did:key:z6Mk", "did:example:0x" + "ab" * 20, "did:moltbook:x"):
        assert named_address(other) is None
