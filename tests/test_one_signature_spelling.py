"""A signature has one accepted spelling, the one that was issued (ops DEFEKT-API-1222).

Revocation and the leak canary look up the text of a presented signature. These
tests present the same signature bytes under other spellings: none may come back
valid, for a credential (hex) or a delegation token (base64url). The spelling
that was issued keeps its answers.

Signing keys are made for this process; the database is the sandbox.

Since ops FIX-NACHWEIS-FORMAT-1223 a credential is signed in base58; hex is the
spelling of the ones issued before and of hybrid ones.
"""
import copy
import os
import pathlib
import types
import uuid

import pytest
import pytest_asyncio

from scripts.check_one_signature_spelling import (STORED_FORM, b64url_respellings,
                                                  base58_respellings, check_credential,
                                                  check_token, credential_respellings,
                                                  hex_respellings)

ROOT = pathlib.Path(__file__).resolve().parents[1]
MIGRATIONS = (ROOT / "migrations" / "2026-10-20_leak_canary.sql",
              ROOT / "migrations" / "2026-10-20_leak_canary_token.sql")
UNSIGNED = ("renew_at", "ipfs_cid", "ipfs_url")
CAP = {"moltrust://agent/task/": {"exec/run": [{}]}}
HEX_CASES = ("upper", "mixed", "space", "newline", "leading-tab")
B58_CASES = ("space", "newline", "leading-tab", "no-prefix", "leading-zero", "hex", "base64url")
B64_CASES = ("spare-bits", "padding", "foreign-character", "newline")


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    monkeypatch.setenv("DID_PRIVATE_KEY_HEX", os.urandom(32).hex())
    monkeypatch.delenv("DID_PRIVATE_KEY_ENCRYPTED", raising=False)
    import app.main as m
    monkeypatch.setattr(m, "publish_to_ipfs", lambda vc: None)


@pytest.fixture(autouse=True)
def _no_ip_limit():
    from app.main import limiter
    previous = limiter.enabled
    limiter.enabled = False
    yield
    limiter.enabled = previous


@pytest_asyncio.fixture
async def parties(app_with_lifespan, credit_test_agent):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        for migration in MIGRATIONS:
            await conn.execute(migration.read_text())
    issuer, issuer_key = await credit_test_agent()
    counterparty, counterparty_key = await credit_test_agent()
    _, stranger_key = await credit_test_agent()
    yield types.SimpleNamespace(issuer=issuer, issuer_key=issuer_key, counterparty=counterparty,
                                counterparty_key=counterparty_key, stranger_key=stranger_key)
    async with db_pool.acquire() as conn:
        for table in ("leak_canary_holds", "leak_canary_events", "leak_canaries"):
            await conn.execute(f"DELETE FROM {table} WHERE issuer_did = $1", issuer)


async def _ok(response):
    assert response.status_code == 200, response.text
    return response.json()


async def _issue(client, did, key):
    answer = await _ok(await client.post("/credentials/issue", json={"subject_did": did},
                                         headers={"X-API-Key": key}))
    return {k: v for k, v in answer.items() if k not in UNSIGNED}


async def _verify(client, vc):
    return await _ok(await client.post("/credentials/verify", json={"credential": vc}))


def _spelled(vc, pv):
    c = copy.deepcopy(vc)
    c["proof"]["proofValue"] = pv
    return c


async def _event_count(issuer):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        return await conn.fetchval(
            "SELECT count(*) FROM leak_canary_events WHERE issuer_did = $1", issuer)


# ------------------------------------------------------------- credentials

@pytest.mark.parametrize("case", B58_CASES)
async def test_a_revoked_credential_is_valid_in_no_spelling(async_client, parties, case):
    from app.main import db_pool
    vc = await _issue(async_client, parties.counterparty, parties.counterparty_key)
    pv = vc["proof"]["proofValue"]
    assert (await _verify(async_client, vc))["valid"] is True
    async with db_pool.acquire() as conn:
        done = await conn.execute("UPDATE credentials SET revoked = TRUE, revoked_at = now() "
                                  "WHERE proof_value = $1", pv)
    assert done == "UPDATE 1"

    as_issued = await _verify(async_client, vc)
    assert as_issued["valid"] is False and as_issued["revoked"] is True
    respelled = await _verify(async_client, _spelled(vc, base58_respellings(pv)[case]))
    assert respelled["valid"] is False, respelled


@pytest.mark.parametrize("case", B58_CASES)
async def test_a_canary_credential_is_valid_in_no_other_spelling(async_client, parties, case):
    issued = await _ok(await async_client.post(
        "/canary/issue", json={"counterparty_did": parties.counterparty, "on_leak": "hold"},
        headers={"X-API-Key": parties.issuer_key}))
    vc = {k: v for k, v in issued["credential"].items() if k not in UNSIGNED}

    respelled = await _verify(
        async_client, _spelled(vc, base58_respellings(vc["proof"]["proofValue"])[case]))
    assert respelled["valid"] is False, "valid, and no lookup finds it"

    assert (await _verify(async_client, vc))["valid"] is True
    assert await _event_count(parties.issuer) == 1


async def test_the_refusal_names_the_spelling(async_client, parties):
    vc = await _issue(async_client, parties.counterparty, parties.counterparty_key)
    # base64url, always 87 characters. Base58 of 64 bytes has 87 or 88, so a
    # text derived from it is sometimes over the limit and gets another reason.
    other = base58_respellings(vc["proof"]["proofValue"])["base64url"]
    result = await _verify(async_client, _spelled(vc, other))
    assert result["valid"] is False
    assert "base58btc" in result["error"]


# ------------------------------------ credentials issued in the older format

def _older_format():
    """What dual_sign made until ops FIX-NACHWEIS-FORMAT-1223."""
    import jcs
    from app.credentials import get_signing_key, issue_credential
    vc = issue_credential("did:moltrust:0123456789abcdef", "AgentTrustCredential", {})
    vc["proof"] = {"type": "Ed25519Signature2020", "created": vc["validFrom"],
                   "verificationMethod": "did:web:api.moltrust.ch#key-ed25519",
                   "proofPurpose": "assertionMethod", "canonicalizationAlgorithm": "JCS",
                   "proofValue": ""}
    vc["proof"]["proofValue"] = get_signing_key().sign(jcs.canonicalize(vc)).signature.hex()
    return vc


def test_the_older_format_is_valid_in_its_own_spelling_only():
    from app.credentials import verify_credential
    vc = _older_format()
    assert verify_credential(vc)["valid"] is True
    assert check_credential(vc, verify_credential) == []
    refused = verify_credential(_spelled(vc, vc["proof"]["proofValue"].upper()))
    assert "lower-case hex" in refused["error"]


def test_the_stored_form_is_what_we_issue():
    import re
    from app.credentials import issue_credential
    new = issue_credential("did:moltrust:0123456789abcdef", "AgentTrustCredential", {})
    for vc in (new, _older_format()):
        pv = vc["proof"]["proofValue"]
        assert re.fullmatch(STORED_FORM, pv)
        spelled = credential_respellings(pv)
        for name in ("space", "newline", "leading-tab"):
            assert not re.fullmatch(STORED_FORM, spelled[name]), name


# ------------------------------------------------------------------ tokens

@pytest.mark.parametrize("case", B64_CASES)
async def test_a_canary_token_is_valid_in_no_other_spelling(async_client, parties, case):
    issued = await _ok(await async_client.post(
        "/canary/issue", headers={"X-API-Key": parties.issuer_key},
        json={"counterparty_did": parties.counterparty, "kind": "token", "capabilities": CAP,
              "ttl_seconds": 600}))
    token = issued["delegation"]["ucan"]
    head, _, sig = token.rpartition(".")

    async def present(text):
        return await _ok(await async_client.post("/delegation/verify", json={"token": text},
                                                 headers={"X-API-Key": parties.stranger_key}))

    respelled = await present(f"{head}.{b64url_respellings(sig)[case]}")
    assert respelled["valid"] is False, "valid, and no lookup finds it"

    assert (await present(token))["valid"] is True
    assert await _event_count(parties.issuer) == 1


@pytest.mark.parametrize("case", B64_CASES)
def test_a_respelled_proof_inside_a_chain_is_refused(case):
    from app.delegation import mint_ucan, verify_ucan
    a, b, c = (f"did:moltrust:{uuid.uuid4().hex[:16]}" for _ in range(3))
    root = mint_ucan(delegator_did=a, audience_did=b, capabilities=CAP, ttl_seconds=600)
    head, _, sig = root.rpartition(".")

    def chain(proof):
        return mint_ucan(delegator_did=b, audience_did=c, capabilities=CAP, ttl_seconds=300,
                         proofs=[proof])

    assert verify_ucan(chain(root))["valid"] is True
    assert verify_ucan(chain(f"{head}.{b64url_respellings(sig)[case]}"))["valid"] is False


# --------------------------------------------------------------- the guard

def test_the_respellings_are_the_same_bytes_under_another_text():
    from app.delegation import _b64url_decode, _b64url_encode
    from app.foreign_proof.common import b58encode
    raw = bytes(range(64))
    assert set(base58_respellings("z" + b58encode(raw))) == set(B58_CASES)
    pv, seg = raw.hex(), _b64url_encode(raw)
    assert set(hex_respellings(pv)) == set(HEX_CASES)
    assert all(v != pv and bytes.fromhex(v) == raw for v in hex_respellings(pv).values())
    assert set(b64url_respellings(seg)) == set(B64_CASES)
    assert all(v != seg and _b64url_decode(v) == raw for v in b64url_respellings(seg).values())


def test_the_guard_finds_a_lenient_verifier_and_passes_a_strict_one():
    from app.delegation import _b64url_decode, _b64url_encode
    raw = bytes(range(64))
    vc = {"proof": {"proofValue": raw.hex()}}

    def lenient(c):
        return {"valid": bytes.fromhex(c["proof"]["proofValue"]) == raw}

    def strict(c):
        return {"valid": c["proof"]["proofValue"] == raw.hex()}

    assert check_credential(vc, lenient) == [
        f"credential-{n}" for n in hex_respellings(raw.hex())]
    assert check_credential(vc, strict) == []

    def lenient_decode(token):
        return _b64url_decode(token.split(".")[2])

    def strict_decode(token):
        seg = token.split(".")[2]
        if _b64url_encode(_b64url_decode(seg)) != seg:
            raise ValueError("spelling")

    assert set(check_token(lenient_decode)) == {f"token-{n}" for n in B64_CASES}
    assert check_token(strict_decode) == []


async def test_the_guard_passes_on_this_code(async_client, parties):
    from app.credentials import verify_credential
    from app.delegation import _decode_token
    vc = await _issue(async_client, parties.counterparty, parties.counterparty_key)
    assert check_credential(vc, verify_credential) == []
    assert check_token(_decode_token) == []
