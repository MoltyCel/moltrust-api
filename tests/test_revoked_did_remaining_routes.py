"""The routes tests/test_revoked_did_issues_nothing.py named as not covered.

An API key stays valid when the DID behind it is revoked. With that key
POST /vc/aae/submit still stored an envelope, POST /compliance/assess still
returned and stored an assessment and POST /compliance/incident still wrote an
incident record. POST /vc/aae/evaluate still answered ALLOW over an envelope
whose issuer had been revoked after the submit, although /enforce/check denies
the same envelope, and GET /music/verify said `valid: true` for a credential
whose agent was revoked, while POST /credentials/verify does not.

Each route has a refusal test and a silence probe with a live DID.

The last block pins what already held: no signed statement about a revoked DID
leaves GET /skill/trust-score, so no gate attestation is issued for one. The
offline gates (packages/x402, sdk/python, moltguard) rely on that; their
payload has no field for a revocation.

Invariants: docs/invariants/c-revoked-did-issues-nothing.yaml and
docs/invariants/c-no-endpoint-affirms-a-revoked-did.yaml.
"""
import base64
import datetime
import json
import uuid

import pytest
import pytest_asyncio

from tests.test_acceptance_gate import (
    _challenge, _commit_agent, _delete_agent, _new_did_key, _sign, _vc,
)

REASON = "test: revoked-did-remaining-routes"


@pytest.fixture(autouse=True)
def _no_rate_limit():
    from app.main import limiter
    previous = limiter.enabled
    limiter.enabled = False
    yield
    limiter.enabled = previous


@pytest_asyncio.fixture
async def agents(credit_test_agent):
    """credit_test_agent plus removal of the compliance rows made with it."""
    made: list[str] = []

    async def _make():
        did, key = await credit_test_agent()
        made.append(did)
        return did, key

    yield _make
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        for sql in ("DELETE FROM compliance_assessments WHERE did = ANY($1::text[])",
                    "DELETE FROM compliance_incidents WHERE did = ANY($1::text[])",
                    "DELETE FROM trust_score_cache WHERE did = ANY($1::text[])"):
            await conn.execute(sql, made)


async def _db(method, sql, *args):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        return await getattr(conn, method)(sql, *args)


async def _revoke(did):
    await _db("execute",
              "UPDATE agents SET revoked_at = now(), revocation_reason = $2 WHERE did = $1",
              did, REASON)


def _assert_refused(r, did=None, role=None):
    assert r.status_code == 403, r.text
    body = r.json()
    assert body["code"] == "did_revoked", body
    assert body["revoked"]["reason"] == REASON and body["revoked"]["at"]
    if role:
        assert body["role"] == role and body["did"] == did


def _hdr(key, **more):
    return {"X-API-Key": key, **more}


@pytest.fixture
def lookup_fails(monkeypatch):
    import asyncpg
    import app.revocation_guard as guard

    async def _broken(conn, dids):
        raise asyncpg.exceptions.ConnectionDoesNotExistError("connection was closed")
    monkeypatch.setattr(guard, "revoked_among", _broken)


def _assert_unavailable(r):
    assert r.status_code == 503, r.text
    assert "revocation_status_unavailable" in r.text


# ── POST /vc/aae/submit, API-key path ───────────────────────────────────────

ENVELOPES = "SELECT count(*) FROM aae_envelopes WHERE aae_id = $1"


@pytest_asyncio.fixture
async def envelope():
    """A valid submit body from a live issuer that is not the caller."""
    priv, did, pub = _new_did_key()
    await _commit_agent(did, pub)
    vc = _vc(did)
    yield vc["id"], {"aae_jws": _sign(priv, did, vc=vc),
                     "subject_challenge_jws": _challenge(priv, did, vc["id"])}
    await _delete_agent(did)


async def test_submit_refuses_the_key_of_a_revoked_did(async_client, agents, envelope):
    """Refused before the envelope is read: the single-use challenge is not
    spent, and a live caller can still submit the same body."""
    aae_id, body = envelope
    did, key = await agents()
    await _revoke(did)
    r = await async_client.post("/vc/aae/submit", json=body, headers=_hdr(key))
    _assert_refused(r)
    assert await _db("fetchval", ENVELOPES, aae_id) == 0

    _, live_key = await agents()
    r = await async_client.post("/vc/aae/submit", json=body, headers=_hdr(live_key))
    assert r.status_code == 200, r.text


async def test_submit_silence_probe(async_client, agents, envelope):
    aae_id, body = envelope
    _, key = await agents()
    r = await async_client.post("/vc/aae/submit", json=body, headers=_hdr(key))
    assert r.status_code == 200, r.text
    assert r.json()["stored"] is True
    assert await _db("fetchval", ENVELOPES, aae_id) == 1


async def test_submit_without_a_revocation_status_is_503(async_client, agents, envelope,
                                                         lookup_fails):
    aae_id, body = envelope
    _, key = await agents()
    _assert_unavailable(await async_client.post("/vc/aae/submit", json=body, headers=_hdr(key)))
    assert await _db("fetchval", ENVELOPES, aae_id) == 0


# ── POST /vc/aae/evaluate, issuer revoked after the submit ──────────────────

EVALUATIONS = "SELECT count(*) FROM aae_evaluations WHERE aae_ref = $1"


async def _stored_envelope(issuer, subject):
    raw = json.dumps({"id": uuid.uuid4().hex, "credentialSubject": {"id": subject}}).encode()
    return await _db(
        "fetchrow",
        "INSERT INTO aae_envelopes (aae_id, issuer_did, envelope_signature, mandate_scope, "
        "constraints, validity, scope_canonical, aae_version, taxonomy_version, raw_canonical) "
        "VALUES ($1, $2, 'sig', '{\"actions\": [\"pay\"]}'::jsonb, '[]'::jsonb, $5::jsonb, $3, '1.0', '1.0', $4) "
        "RETURNING aae_ref, aae_id",
        f"test:vc:rr{uuid.uuid4().hex[:10]}", issuer, b"sc-" + raw, raw,
        json.dumps({"not_before": "2026-01-01T00:00:00Z", "not_after": "2098-01-01T00:00:00Z"}))


def _evaluate_body(did, env):
    return {"aae_ref": env["aae_ref"], "action_context": {
        "aae_ref": env["aae_ref"], "vc_id": env["aae_id"], "agent_did": did,
        "action": "pay", "nonce": uuid.uuid4().hex}}


async def test_evaluate_refuses_an_envelope_of_a_revoked_issuer(async_client, agents):
    (issuer, _), (did, key) = await agents(), await agents()
    env = await _stored_envelope(issuer, did)
    await _revoke(issuer)
    r = await async_client.post("/vc/aae/evaluate", json=_evaluate_body(did, env),
                                headers=_hdr(key))
    _assert_refused(r, did=issuer, role="issuer")
    assert await _db("fetchval", EVALUATIONS, env["aae_ref"]) == 0


async def test_evaluate_silence_probe(async_client, agents):
    (issuer, _), (did, key) = await agents(), await agents()
    env = await _stored_envelope(issuer, did)
    r = await async_client.post("/vc/aae/evaluate", json=_evaluate_body(did, env),
                                headers=_hdr(key))
    assert r.status_code == 200, r.text
    assert r.json()["verdict"] == "ALLOW"


# ── POST /compliance/assess ─────────────────────────────────────────────────

ASSESSMENTS = "SELECT count(*) FROM compliance_assessments WHERE did = $1"
_CASE = {"use_case": "chat assistant", "intended_purpose": "answers questions"}


async def test_assess_refuses_revoked_did(async_client, agents):
    did, key = await agents()
    await _revoke(did)
    r = await async_client.post("/compliance/assess", json={"did": did, **_CASE},
                                headers=_hdr(key))
    _assert_refused(r)
    assert await _db("fetchval", ASSESSMENTS, did) == 0


async def test_assess_refuses_the_key_of_a_revoked_did_without_a_did(async_client, agents):
    did, key = await agents()
    await _revoke(did)
    r = await async_client.post("/compliance/assess", json=_CASE, headers=_hdr(key))
    _assert_refused(r)


async def test_assess_refuses_an_admin_for_a_revoked_did(async_client, agents, monkeypatch):
    monkeypatch.setenv("ADMIN_KEY", "test-admin-key")
    (did, _), (_, live_key) = await agents(), await agents()
    await _revoke(did)
    r = await async_client.post("/compliance/assess", json={"did": did, **_CASE},
                                headers=_hdr(live_key, **{"X-Admin-Key": "test-admin-key"}))
    _assert_refused(r, did=did, role="subject")
    assert await _db("fetchval", ASSESSMENTS, did) == 0


async def test_assess_silence_probe(async_client, agents):
    did, key = await agents()
    r = await async_client.post("/compliance/assess", json={"did": did, **_CASE},
                                headers=_hdr(key))
    assert r.status_code == 200, r.text
    assert r.json()["risk_tier"]
    assert await _db("fetchval", ASSESSMENTS, did) == 1


async def test_assess_without_a_revocation_status_is_503(async_client, agents, lookup_fails):
    did, key = await agents()
    _assert_unavailable(await async_client.post(
        "/compliance/assess", json={"did": did, **_CASE}, headers=_hdr(key)))
    assert await _db("fetchval", ASSESSMENTS, did) == 0


# ── POST /compliance/incident ───────────────────────────────────────────────

INCIDENTS = "SELECT count(*) FROM compliance_incidents WHERE did = $1"
_INCIDENT = {"category": "health_harm", "severity": "high", "description": "test"}


async def test_incident_refuses_the_key_of_a_revoked_did(async_client, agents):
    did, key = await agents()
    await _revoke(did)
    r = await async_client.post("/compliance/incident", json={"did": did, **_INCIDENT},
                                headers=_hdr(key))
    _assert_refused(r)
    assert await _db("fetchval", INCIDENTS, did) == 0


async def test_incident_of_a_revoked_did_stays_recordable_by_an_admin(async_client, agents,
                                                                      monkeypatch):
    """The incident may be the reason for the revocation, and the Art 73
    deadline runs either way. Only the revoked DID's own key is refused."""
    monkeypatch.setenv("ADMIN_KEY", "test-admin-key")
    (did, _), (_, live_key) = await agents(), await agents()
    await _revoke(did)
    r = await async_client.post("/compliance/incident", json={"did": did, **_INCIDENT},
                                headers=_hdr(live_key, **{"X-Admin-Key": "test-admin-key"}))
    assert r.status_code == 200, r.text
    assert r.json()["incident_id"]
    assert await _db("fetchval", INCIDENTS, did) == 1


async def test_incident_silence_probe(async_client, agents):
    did, key = await agents()
    r = await async_client.post("/compliance/incident", json={"did": did, **_INCIDENT},
                                headers=_hdr(key))
    assert r.status_code == 200, r.text
    assert r.json()["incident_id"]
    assert await _db("fetchval", INCIDENTS, did) == 1


# ── GET /music/verify/{credential_id} ───────────────────────────────────────

class _MusicConn:
    """The real connection, except that a music_credentials lookup returns `row`."""

    def __init__(self, conn, row):
        self._conn, self._row = conn, row

    def __getattr__(self, name):
        return getattr(self._conn, name)

    async def fetchrow(self, sql, *args):
        if "music_credentials" in sql:
            return self._row
        return await self._conn.fetchrow(sql, *args)


class _MusicPool:
    def __init__(self, pool, row):
        self._pool, self._row = pool, row

    def __getattr__(self, name):
        return getattr(self._pool, name)

    def acquire(self):
        pool, row = self._pool, self._row

        class _Ctx:
            async def __aenter__(self):
                self._cm = pool.acquire()
                return _MusicConn(await self._cm.__aenter__(), row)

            async def __aexit__(self, *exc):
                return await self._cm.__aexit__(*exc)
        return _Ctx()


@pytest.fixture
def music_row(monkeypatch):
    def _install(did, revoked=False):
        import app.main as m
        row = dict.fromkeys(
            ("human_name", "track_description", "genre", "isrc", "session", "anchor_tx",
             "anchor_block", "revocation_reason"))
        row.update(id=str(uuid.uuid4()), agent_did=did, tool="test-tool",
                   human_oversight="partial", rights="all", track_title="Test Track",
                   track_hash="ab" * 32, revoked=revoked,
                   issued_at=datetime.datetime(2026, 12, 1))
        monkeypatch.setattr(m, "db_pool", _MusicPool(m.db_pool, row))
        return row["id"]
    return _install


async def test_music_verify_is_not_valid_for_a_revoked_agent(async_client, agents, music_row):
    did, _ = await agents()
    await _revoke(did)
    r = await async_client.get(f"/music/verify/{music_row(did)}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["valid"] is False, body
    assert body["revoked"] is False  # the credential itself was not revoked
    assert body["subject_revoked"]["did"] == did
    assert body["subject_revoked"]["reason"] == REASON and body["subject_revoked"]["at"]


async def test_music_verify_silence_probe(async_client, agents, music_row):
    did, _ = await agents()
    r = await async_client.get(f"/music/verify/{music_row(did)}")
    assert r.status_code == 200, r.text
    assert r.json()["valid"] is True
    assert r.json().get("subject_revoked") is None


async def test_music_verify_without_a_revocation_status_is_503(async_client, agents, music_row,
                                                               lookup_fails):
    did, _ = await agents()
    r = await async_client.get(f"/music/verify/{music_row(did)}")
    _assert_unavailable(r)
    assert r.json()["valid"] is None


# ── the gate attestation: none for a revoked DID ────────────────────────────

SIGNED = ("gate_attestation", "registry_jws", "registry_signature")


async def _with_key(did):
    _, _, pub = _new_did_key()
    await _db("execute", "UPDATE agents SET public_key_hex = $2 WHERE did = $1", did, pub)


async def test_a_live_did_gets_a_gate_attestation(async_client, agents):
    did, _ = await agents()
    await _with_key(did)
    r = await async_client.get(f"/skill/trust-score/{did}")
    assert r.status_code == 200, r.text
    payload = r.json()["gate_attestation"].split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    assert claims["did"] == did and claims["v"] == 2


async def test_a_revoked_did_gets_no_signed_statement(async_client, agents):
    """Asked once while live, so a cached score is there when it is revoked."""
    did, _ = await agents()
    await _with_key(did)
    live = (await async_client.get(f"/skill/trust-score/{did}")).json()
    assert all(live.get(f) for f in SIGNED)
    await _revoke(did)
    body = (await async_client.get(f"/skill/trust-score/{did}")).json()
    assert body["grade"] == "REVOKED"
    assert not [f for f in SIGNED if f in body]
