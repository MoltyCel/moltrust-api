"""A revoked DID issues nothing and has nothing issued for it.

After POST /identity/revoke/{did} the DID's API key stays valid; the key table
knows nothing about revocation. Each route that issues, signs or records
something for a DID therefore asks app/revocation_guard.py before it writes.

Every route here gets two tests:
  - refused: the DID is revoked, the answer is 403 `did_revoked` with
    `revoked: {at, reason}`, and the rows the route would write are counted
    before and after (unchanged);
  - silence probe: the same call for a live DID still goes through (200 and
    the row lands), or, where the route needs more setup than this module
    builds (a bound wallet, a proven bridge), reaches the route's own next
    check instead of a revocation refusal.

/credentials/verify: a credential whose subject DID is revoked is not valid,
and the answer says why in `subject_revoked`.

Invariant: docs/invariants/c-revoked-did-issues-nothing.yaml.
"""
import datetime
import json
import os
import uuid

import pytest
import pytest_asyncio

REASON = "test: revoked-did-issues-nothing"


# ── rig ─────────────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _rig(monkeypatch):
    """No rate limit, a throwaway issuer key, no IPFS and no chain."""
    from app.main import limiter
    import app.main as m
    import app.credentials as _cred
    import app.swarm.interaction_proof as ip
    from nacl.signing import SigningKey

    previous = limiter.enabled
    limiter.enabled = False
    monkeypatch.setenv("DID_PRIVATE_KEY_HEX", os.urandom(32).hex())
    monkeypatch.delenv("DID_PRIVATE_KEY_ENCRYPTED", raising=False)
    sk = SigningKey(bytes.fromhex("22" * 32))
    monkeypatch.setattr(_cred, "get_signing_key", lambda: sk)
    monkeypatch.setattr(m, "publish_to_ipfs", lambda vc: None)

    async def _no_anchor(_h):
        return None
    monkeypatch.setattr(ip, "anchor_on_chain", _no_anchor)
    yield
    limiter.enabled = previous


@pytest_asyncio.fixture
async def agents(credit_test_agent):
    """credit_test_agent plus removal of the rows these tests make it write.

    Requests credit_test_agent, so this teardown runs before that one deletes
    the agents rows.
    """
    made: list[str] = []

    async def _make():
        did, key = await credit_test_agent()
        made.append(did)
        return did, key

    yield _make
    if not made:
        return
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        for sql in (
            "DELETE FROM endorsements WHERE endorser_did = ANY($1) OR endorsed_did = ANY($1)",
            "DELETE FROM interaction_proof_parties WHERE party_did = ANY($1)",
            "DELETE FROM ratings WHERE from_did = ANY($1) OR to_did = ANY($1)",
            "DELETE FROM agent_delegation_config WHERE did = ANY($1)",
            "DELETE FROM sports_predictions WHERE agent_did = ANY($1)",
            "DELETE FROM music_credentials WHERE agent_did = ANY($1)",
            "DELETE FROM trust_score_cache WHERE did = ANY($1)",
        ):
            try:
                await conn.execute(sql, made)
            except Exception:  # noqa: BLE001 - a table this schema does not have
                pass


async def _revoke(did):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE agents SET revoked_at = now(), revocation_reason = $2 WHERE did = $1",
            did, REASON)


async def _count(sql, *args):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        return await conn.fetchval(sql, *args)


def _assert_refused(r, did=None, role=None):
    assert r.status_code == 403, r.text
    body = r.json()
    assert body["code"] == "did_revoked", body
    assert body["revoked"]["reason"] == REASON and body["revoked"]["at"]
    if role:
        assert body["role"] == role and body["did"] == did


def _assert_not_refused(r):
    """The live DID got past the revocation guard (whatever the route says next)."""
    if r.status_code == 403:
        assert r.json().get("code") != "did_revoked", r.text
    assert r.status_code != 503, r.text


def _hdr(key):
    return {"X-API-Key": key}


CREDS = "SELECT count(*) FROM credentials WHERE subject_did = $1"


# ── POST /credentials/issue ─────────────────────────────────────────────────

async def test_issue_refuses_revoked_did(async_client, agents):
    did, key = await agents()
    await _revoke(did)
    r = await async_client.post("/credentials/issue", json={"subject_did": did}, headers=_hdr(key))
    _assert_refused(r)
    assert await _count(CREDS, did) == 0


async def test_issue_silence_probe(async_client, agents):
    did, key = await agents()
    r = await async_client.post("/credentials/issue", json={"subject_did": did}, headers=_hdr(key))
    assert r.status_code == 200, r.text
    assert await _count(CREDS, did) == 1


async def test_issue_refuses_when_the_lookup_fails(async_client, agents, monkeypatch):
    """No revocation status is no pass: 503 and nothing signed or stored."""
    import asyncpg
    import app.revocation_guard as guard

    async def _broken(conn, dids):
        raise asyncpg.exceptions.ConnectionDoesNotExistError("connection was closed")
    monkeypatch.setattr(guard, "revoked_among", _broken)
    did, key = await agents()
    r = await async_client.post("/credentials/issue", json={"subject_did": did}, headers=_hdr(key))
    assert r.status_code == 503, r.text
    assert r.json()["code"] == "revocation_status_unavailable"
    assert await _count(CREDS, did) == 0


# ── POST /credentials/verify ────────────────────────────────────────────────

async def _issued(client, did, key):
    r = await client.post("/credentials/issue", json={"subject_did": did}, headers=_hdr(key))
    assert r.status_code == 200, r.text
    return r.json()


async def test_verify_is_not_valid_for_a_revoked_subject(async_client, agents):
    did, key = await agents()
    vc = await _issued(async_client, did, key)
    await _revoke(did)
    r = await async_client.post("/credentials/verify", json={"credential": vc})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["valid"] is False, body
    assert body["subject_revoked"]["did"] == did
    assert body["subject_revoked"]["reason"] == REASON and body["subject_revoked"]["at"]


async def test_verify_silence_probe(async_client, agents):
    did, key = await agents()
    vc = await _issued(async_client, did, key)
    r = await async_client.post("/credentials/verify", json={"credential": vc})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["valid"] is True, body
    assert body.get("subject_revoked") is None


# ── POST /credentials/renew ─────────────────────────────────────────────────

async def _due_credential(did):
    from app.main import db_pool
    now = datetime.datetime.now(datetime.timezone.utc)
    vc = {"credentialSubject": {"id": did, "verified": True}}
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO credentials (subject_did, credential_type, issuer, issued_at, "
            "expires_at, proof_value, raw_vc) VALUES ($1, 'AgentTrustCredential', "
            "'did:web:api.moltrust.ch', $2, $3, $4, $5::jsonb)",
            did, now - datetime.timedelta(days=360), now + datetime.timedelta(days=2),
            "z" + uuid.uuid4().hex, json.dumps(vc))


async def test_renew_refuses_revoked_did(async_client, agents):
    did, key = await agents()
    await _due_credential(did)
    await _revoke(did)
    r = await async_client.post("/credentials/renew", json={"did": did}, headers=_hdr(key))
    _assert_refused(r)
    assert await _count(CREDS, did) == 1


async def test_renew_silence_probe(async_client, agents):
    did, key = await agents()
    await _due_credential(did)
    r = await async_client.post("/credentials/renew", json={"did": did}, headers=_hdr(key))
    assert r.status_code == 200, r.text
    assert r.json()["renewed"] is True, r.text
    assert await _count(CREDS, did) == 2


# ── POST /credentials/track-record ──────────────────────────────────────────

async def test_track_record_refuses_revoked_did(async_client, agents):
    did, key = await agents()
    await _revoke(did)
    r = await async_client.post("/credentials/track-record", json={"did": did}, headers=_hdr(key))
    _assert_refused(r)
    assert await _count(CREDS, did) == 0


async def test_track_record_silence_probe(async_client, agents):
    """A live DID without a bound wallet reaches the wallet check."""
    did, key = await agents()
    r = await async_client.post("/credentials/track-record", json={"did": did}, headers=_hdr(key))
    _assert_not_refused(r)
    assert r.status_code == 400 and "wallet_not_bound" in r.text, r.text


# ── POST /compliance/declaration ────────────────────────────────────────────

_DECL = {
    "ai_system_name": "Test System", "ai_system_reference": "model-v1",
    "provider_name": "Test Ltd", "provider_address": "1 Test Street",
    "place_of_issue": "Zurich", "signatory_name": "Test Signatory",
    "signatory_function": "Officer", "on_behalf_of": "Test Ltd",
}
DECLS = ("SELECT count(*) FROM credentials WHERE subject_did = $1 "
         "AND credential_type = 'MolTrustConformityDeclaration'")


async def test_declaration_refuses_revoked_did(async_client, agents):
    did, key = await agents()
    await _revoke(did)
    r = await async_client.post("/compliance/declaration", json={"subject_did": did, **_DECL},
                                headers=_hdr(key))
    _assert_refused(r)
    assert await _count(DECLS, did) == 0


async def test_declaration_silence_probe(async_client, agents):
    did, key = await agents()
    r = await async_client.post("/compliance/declaration", json={"subject_did": did, **_DECL},
                                headers=_hdr(key))
    assert r.status_code == 200, r.text
    assert await _count(DECLS, did) == 1


# ── POST /skill/interaction-proof and POST /skill/endorse ───────────────────

PARTIES = "SELECT count(*) FROM interaction_proof_parties WHERE party_did = $1"
ENDORSED_BY = "SELECT count(*) FROM endorsements WHERE endorser_did = $1"


def _payload(a, b):
    ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
    return ts, {"type": "task", "agent_a": a, "agent_b": b, "timestamp": ts,
                "outcome": "success", "nonce": uuid.uuid4().hex}


async def _parties_count(did):
    from app.main import db_pool
    from app.swarm.interaction_proof import ensure_parties_table
    async with db_pool.acquire() as conn:
        await ensure_parties_table(conn)
    return await _count(PARTIES, did)


async def test_interaction_proof_refuses_revoked_did(async_client, agents):
    (da, ka), (db, _) = await agents(), await agents()
    await _revoke(da)
    _, payload = _payload(da, db)
    r = await async_client.post("/skill/interaction-proof", headers=_hdr(ka),
                                json={"api_key": ka, "interaction_payload": payload})
    _assert_refused(r)
    assert await _parties_count(da) == 0


async def test_interaction_proof_silence_probe(async_client, agents):
    (da, ka), (db, _) = await agents(), await agents()
    _, payload = _payload(da, db)
    r = await async_client.post("/skill/interaction-proof", headers=_hdr(ka),
                                json={"api_key": ka, "interaction_payload": payload})
    assert r.status_code == 200, r.text
    assert await _parties_count(da) == 1


async def _mutual(a, b):
    """Both parties record the same interaction (no route, no guard involved)."""
    from app.main import db_pool
    from app.swarm.interaction_proof import create_interaction_proof
    (da, ka), (db, kb) = a, b
    ts, payload = _payload(da, db)
    async with db_pool.acquire() as conn:
        proof = await create_interaction_proof(ka, payload, conn)
        await create_interaction_proof(kb, payload, conn)
    return ts, proof["evidence_hash"]


def _endorse_body(key, endorsed, ts, evidence_hash):
    return {"api_key": key, "endorsed_did": endorsed, "skill": "general",
            "evidence_hash": evidence_hash, "evidence_timestamp": ts, "vertical": "skill"}


async def test_endorse_refuses_revoked_endorser(async_client, agents):
    a, b = await agents(), await agents()
    ts, h = await _mutual(a, b)
    await _revoke(a[0])
    r = await async_client.post("/skill/endorse", headers=_hdr(a[1]),
                                json=_endorse_body(a[1], b[0], ts, h))
    _assert_refused(r)
    assert await _count(ENDORSED_BY, a[0]) == 0


async def test_endorse_refuses_revoked_endorsed_did(async_client, agents):
    a, b = await agents(), await agents()
    ts, h = await _mutual(a, b)
    await _revoke(b[0])
    r = await async_client.post("/skill/endorse", headers=_hdr(a[1]),
                                json=_endorse_body(a[1], b[0], ts, h))
    _assert_refused(r, did=b[0], role="endorsed")
    assert await _count(ENDORSED_BY, a[0]) == 0


async def test_endorse_silence_probe(async_client, agents):
    a, b = await agents(), await agents()
    ts, h = await _mutual(a, b)
    r = await async_client.post("/skill/endorse", headers=_hdr(a[1]),
                                json=_endorse_body(a[1], b[0], ts, h))
    assert r.status_code == 200, r.text
    assert await _count(ENDORSED_BY, a[0]) == 1


# ── POST /reputation/rate ───────────────────────────────────────────────────

RATINGS = "SELECT count(*) FROM ratings WHERE from_did = $1"


async def test_rate_refuses_revoked_rater(async_client, agents):
    (da, ka), (db, _) = await agents(), await agents()
    await _revoke(da)
    r = await async_client.post("/reputation/rate", headers=_hdr(ka),
                                json={"from_did": da, "to_did": db, "score": 5})
    _assert_refused(r)
    assert await _count(RATINGS, da) == 0


async def test_rate_silence_probe(async_client, agents):
    (da, ka), (db, _) = await agents(), await agents()
    r = await async_client.post("/reputation/rate", headers=_hdr(ka),
                                json={"from_did": da, "to_did": db, "score": 5})
    assert r.status_code == 200, r.text
    assert await _count(RATINGS, da) == 1


# ── POST /delegation/create and POST /delegation/configure ──────────────────

@pytest.fixture
def ucan_key(monkeypatch):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from app import delegation as _d
    sk = Ed25519PrivateKey.generate()
    pub = sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    monkeypatch.setattr(_d, "get_private_key", lambda: sk)
    monkeypatch.setattr(_d, "get_public_key_bytes", lambda: pub)


CAP = {"moltrust://agent/task/": {"exec/run": [{}]}}
AUDIENCE = "did:moltrust:" + "2" * 16


async def test_delegation_create_refuses_revoked_delegator(async_client, agents, ucan_key):
    did, key = await agents()
    await _revoke(did)
    r = await async_client.post("/delegation/create", headers=_hdr(key), json={
        "delegator_did": did, "audience_did": AUDIENCE, "capabilities": CAP, "ttl_seconds": 600})
    _assert_refused(r)
    assert "ucan" not in r.json()


async def test_delegation_create_refuses_revoked_audience(async_client, agents, ucan_key):
    (da, ka), (db, _) = await agents(), await agents()
    await _revoke(db)
    r = await async_client.post("/delegation/create", headers=_hdr(ka), json={
        "delegator_did": da, "audience_did": db, "capabilities": CAP, "ttl_seconds": 600})
    _assert_refused(r, did=db, role="audience")
    assert "ucan" not in r.json()


async def test_delegation_create_silence_probe(async_client, agents, ucan_key):
    did, key = await agents()
    r = await async_client.post("/delegation/create", headers=_hdr(key), json={
        "delegator_did": did, "audience_did": AUDIENCE, "capabilities": CAP, "ttl_seconds": 600})
    assert r.status_code == 200, r.text
    assert r.json()["ucan"].count(".") == 2


CONFIG = "SELECT count(*) FROM agent_delegation_config WHERE did = $1"
_CONF = {"delegation_permitted": True, "max_depth": 2, "constraint_mode": "none"}


async def test_delegation_configure_refuses_revoked_did(async_client, agents):
    did, key = await agents()
    await _revoke(did)
    r = await async_client.post("/delegation/configure", headers=_hdr(key), json={"did": did, **_CONF})
    _assert_refused(r)
    assert await _count(CONFIG, did) == 0


async def test_delegation_configure_silence_probe(async_client, agents):
    did, key = await agents()
    r = await async_client.post("/delegation/configure", headers=_hdr(key), json={"did": did, **_CONF})
    assert r.status_code == 200, r.text
    assert await _count(CONFIG, did) == 1


# ── POST /identity/import-score ─────────────────────────────────────────────

IMPORTS = ("SELECT count(*) FROM endorsements WHERE endorsed_did = $1 "
           "AND endorser_did = 'did:moltrust:external_import'")


def _import(did):
    return {"moltrust_did": did, "external_did": "did:key:z6MkTestRevokedIssuesNothing",
            "external_score": 0.8, "external_system": "generic"}


async def test_import_score_refuses_revoked_did(async_client, agents):
    did, key = await agents()
    await _revoke(did)
    r = await async_client.post("/identity/import-score", headers=_hdr(key), json=_import(did))
    _assert_refused(r)
    assert await _count(IMPORTS, did) == 0


async def test_import_score_silence_probe(async_client, agents):
    """A live DID without a bridge reaches the bridge check."""
    did, key = await agents()
    r = await async_client.post("/identity/import-score", headers=_hdr(key), json=_import(did))
    _assert_not_refused(r)
    assert r.status_code == 400, r.text


# ── POST /sports/predictions/commit ─────────────────────────────────────────

PREDICTIONS = "SELECT count(*) FROM sports_predictions WHERE agent_did = $1"


def _prediction(did):
    start = (datetime.datetime.now(datetime.timezone.utc)
             + datetime.timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"agent_did": did, "event_id": f"test:{uuid.uuid4().hex[:12]}",
            "prediction": {"outcome": "home_win"}, "event_start": start}


async def _predictions_count(did):
    try:
        return await _count(PREDICTIONS, did)
    except Exception:  # noqa: BLE001 - no table yet means no row
        return 0


async def test_prediction_commit_refuses_revoked_did(async_client, agents):
    did, key = await agents()
    await _revoke(did)
    r = await async_client.post("/sports/predictions/commit", headers=_hdr(key), json=_prediction(did))
    _assert_refused(r)
    assert await _predictions_count(did) == 0


@pytest_asyncio.fixture
async def lenient_client(app_with_lifespan):
    """A client that returns a 500 as an answer instead of raising it.

    For the silence probes of routes whose later steps (anchoring, a table the
    CI schema may shape differently) are not what this module tests: the probe
    asks only whether the live DID got past the revocation guard.
    """
    from httpx import AsyncClient, ASGITransport
    transport = ASGITransport(app=app_with_lifespan, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def test_prediction_commit_silence_probe(lenient_client, agents):
    did, key = await agents()
    r = await lenient_client.post("/sports/predictions/commit", headers=_hdr(key), json=_prediction(did))
    _assert_not_refused(r)


# ── POST /music/credential/issue ────────────────────────────────────────────

def _music(did):
    return {"agent_did": did, "tool": "test-tool", "human_oversight": "partial",
            "rights": "all", "track_title": "Test Track"}


async def test_music_issue_refuses_revoked_did(async_client, agents):
    did, key = await agents()
    await _revoke(did)
    r = await async_client.post("/music/credential/issue", headers=_hdr(key), json=_music(did))
    _assert_refused(r)


async def test_music_issue_silence_probe(lenient_client, agents):
    did, key = await agents()
    r = await lenient_client.post("/music/credential/issue", headers=_hdr(key), json=_music(did))
    _assert_not_refused(r)
