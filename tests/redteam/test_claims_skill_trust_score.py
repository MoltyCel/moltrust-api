"""Attack tests for GET /skill/trust-score/{did:path} (claims C024-C029, C031, C032).

Handler alone, unchanged (tests/redteam/lab.py), for score, breakdown and the
signed artefacts. The signatures are checked against the key the app
publishes at GET /.well-known/registry-key.json (handler from app.caep, also
unchanged). The rate limit is a decorator, which the isolated handler does
not carry; that part runs against the full application (app.main.app).
"""
import base64
import datetime
import json
import os

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from tests.redteam import factory, lab


def _b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _b64e(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


async def _score(path):
    app = lab.isolated_app("get_trust_score")
    async with lab.client(app) as c:
        return await c.get(path)


async def _published_key():
    import app.caep as caep
    app = lab.isolated_app("well_known_registry_key", module=caep)
    async with lab.client(app) as c:
        jwk = (await c.get("/.well-known/registry-key.json")).json()
    return jwk, Ed25519PublicKey.from_public_bytes(_b64d(jwk["x"]))


def _jws_ok(token, pub):
    h, p, s = token.split(".")
    try:
        pub.verify(_b64d(s), f"{h}.{p}".encode())
        return True
    except InvalidSignature:
        return False


def _payload(token):
    return json.loads(_b64d(token.split(".")[1]))


async def _endorse(conn, endorser, endorsed, vertical="skill"):
    now = datetime.datetime.now(datetime.timezone.utc)
    await conn.execute(
        "INSERT INTO endorsements (endorser_did, endorsed_did, skill, evidence_hash, evidence_timestamp, "
        "vertical, issued_at, expires_at) VALUES ($1, $2, 'lab', $3, $4, $5, $4, $6)",
        endorser, endorsed, f"sha256:{endorser[-16:]}{endorsed[-16:]}", now, vertical,
        now + datetime.timedelta(days=90))


async def _credential(conn, did, ctype, *, revoked=False, expired=False, marked=False, anchor_tx=None):
    now = datetime.datetime.now(datetime.timezone.utc)
    expires = now - datetime.timedelta(days=1) if expired else now + datetime.timedelta(days=365)
    cid = await conn.fetchval(
        "INSERT INTO credentials (subject_did, credential_type, issuer, issued_at, expires_at, revoked) "
        "VALUES ($1, $2, 'did:web:api.moltrust.ch', $3, $4, $5) RETURNING id",
        did, ctype, now - datetime.timedelta(days=2), expires, revoked)
    if marked:
        await conn.execute(
            "INSERT INTO credential_verification_status (credential_id, status, reason, checked_at, checked_with) "
            "VALUES ($1, 'signature_invalid', 'redteam fixture', now(), 'lab')", cid)
    if anchor_tx:
        await conn.execute(
            "INSERT INTO credential_anchors (credential_id, tx_hash, block, merkle_root, merkle_proof) "
            "VALUES ($1, $2, 1, $3, '[]'::jsonb)", cid, anchor_tx, "0x" + "cd" * 32)
    return cid


async def _keyed_agent(conn, score=80.0):
    did = await factory.agent(conn)
    await conn.execute("UPDATE agents SET public_key_hex = $2 WHERE did = $1", did, os.urandom(32).hex())
    await factory.seed_score(conn, did, score)
    return did


# ------------------------------------------------------------------ C024

@pytest.mark.asyncio
async def test_c024_mutual_endorsement_ring_gets_sybil_penalty_and_flag(pool):
    """C024: a ring of six fresh DIDs endorsing each other and the target gives sybil_penalty > 0 and a flag; silence: independent established endorsers give penalty 0."""
    async with pool.acquire() as conn:
        target = await factory.agent(conn)
        ring = [await factory.agent(conn) for _ in range(6)]
        for a in ring:
            await _endorse(conn, a, target)
            for b in ring:
                if a != b:
                    await _endorse(conn, a, b)
        clean = await factory.agent(conn)
        independent = [await factory.agent(conn) for _ in range(3)]
        for e in independent:
            await conn.execute("UPDATE agents SET created_at = now() - interval '400 days' WHERE did = $1", e)
            await factory.seed_score(conn, e, 80.0)
            await _endorse(conn, e, clean)
    r = (await _score(f"/skill/trust-score/{target}")).json()
    assert r["breakdown"]["sybil_penalty"] > 0
    assert "young_endorser_cluster" in r["flags"] and r["flag_count"] >= 1
    ok = (await _score(f"/skill/trust-score/{clean}")).json()
    assert isinstance(ok["trust_score"], (int, float))
    assert ok["breakdown"]["sybil_penalty"] == 0
    assert "young_endorser_cluster" not in ok["flags"]


# ------------------------------------------------------------------ C025

@pytest.mark.asyncio
@pytest.mark.parametrize("foreign", ["did:web:example.com", "did:key:z6MkhaXgBZDvotDkL5257faiztiGiC2QtKLGpbnnEGta2doK"])
async def test_c025_foreign_method_withheld_score_null(pool, foreign):
    """C025: did:web / did:key get the withheld shape with trust_score null; silence: a did:moltrust with three endorsements gets a number."""
    r = await _score(f"/skill/trust-score/{foreign}")
    assert r.status_code == 200
    body = r.json()
    assert body["trust_score"] is None and body["withheld"] is True
    assert "gate_attestation" not in body and "registry_jws" not in body
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        for _ in range(3):
            e = await factory.agent(conn)
            await factory.seed_score(conn, e, 80.0)
            await _endorse(conn, e, did)
    ok = (await _score(f"/skill/trust-score/{did}")).json()
    assert isinstance(ok["trust_score"], (int, float)) and ok["withheld"] is False


# ------------------------------------------------------------------ C026

@pytest.mark.asyncio
async def test_c026_revoked_did_scores_zero(pool):
    """C026: a revoked DID with a standing score 90 answers trust_score 0; silence: the unrevoked twin keeps 90."""
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        await factory.seed_score(conn, did, 90.0)
        live = await factory.agent(conn)
        await factory.seed_score(conn, live, 90.0)
    assert (await _score(f"/skill/trust-score/{did}")).json()["trust_score"] == 90.0
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE agents SET revoked_at = now(), revocation_reason = 'redteam fixture' WHERE did = $1", did)
    body = (await _score(f"/skill/trust-score/{did}")).json()
    assert body["trust_score"] == 0
    assert "registry_jws" not in body and "gate_attestation" not in body
    assert (await _score(f"/skill/trust-score/{live}")).json()["trust_score"] == 90.0


# ------------------------------------------------------------------ C027

@pytest.mark.asyncio
async def test_c027_registry_jws_verifies_and_altered_score_does_not(pool):
    """C027: registry_jws verifies under the published key (kid moltrust-registry-2026-v1) over JCS of its payload; an altered score fails; silence: unmodified verifies."""
    from app.signature import canonicalize
    async with pool.acquire() as conn:
        did = await _keyed_agent(conn, 70.0)
    body = (await _score(f"/skill/trust-score/{did}")).json()
    jwk, pub = await _published_key()
    token = body["registry_jws"]
    header = json.loads(_b64d(token.split(".")[0]))
    assert header["alg"] == "EdDSA" and header["kid"] == jwk["kid"] == "moltrust-registry-2026-v1"
    payload = _payload(token)
    assert payload["did"] == did and payload["trust_score"] == body["trust_score"] == 70.0
    assert token.split(".")[1] == _b64e(canonicalize(payload))   # the payload is JCS
    assert _jws_ok(token, pub)
    # The detached registry_signature over the same payload, rebuilt by the verifier.
    pub.verify(_b64d(body["registry_signature"]), canonicalize(payload))

    altered = dict(payload, trust_score=99.0)
    h, _, s = token.split(".")
    forged = f"{h}.{_b64e(canonicalize(altered))}.{s}"
    assert not _jws_ok(forged, pub)
    with pytest.raises(InvalidSignature):
        pub.verify(_b64d(body["registry_signature"]), canonicalize(altered))


# ------------------------------------------------------------------ C028

@pytest.mark.asyncio
async def test_c028_signed_types_only_from_valid_credentials(pool):
    """C028: types held only via a marked, a revoked or an expired credential are absent from the signed gate attestation; silence: a valid unmarked type is signed."""
    async with pool.acquire() as conn:
        did = await _keyed_agent(conn)
        await _credential(conn, did, "MarkedOnlyCredential", marked=True)
        await _credential(conn, did, "RevokedOnlyCredential", revoked=True)
        await _credential(conn, did, "ExpiredOnlyCredential", expired=True)
        await _credential(conn, did, "AgentTrustCredential")
    body = (await _score(f"/skill/trust-score/{did}")).json()
    _, pub = await _published_key()
    att = body["gate_attestation"]
    assert _jws_ok(att, pub)
    types = _payload(att)["credential_types"]
    assert "AgentTrustCredential" in types
    for bad in ("MarkedOnlyCredential", "RevokedOnlyCredential", "ExpiredOnlyCredential"):
        assert bad not in types


# ------------------------------------------------------------------ C029

@pytest.mark.asyncio
async def test_c029_track_record_only_when_anchored(pool):
    """C029: an unanchored TrackRecordCredential puts no track_record in the attestation; silence: an anchored one appears with its anchor_tx."""
    tx = "0x" + "7e" * 32
    async with pool.acquire() as conn:
        pending = await _keyed_agent(conn)
        await _credential(conn, pending, "TrackRecordCredential")
        anchored = await _keyed_agent(conn)
        await _credential(conn, anchored, "TrackRecordCredential", anchor_tx=tx)
    _, pub = await _published_key()
    p_att = (await _score(f"/skill/trust-score/{pending}")).json()["gate_attestation"]
    assert _jws_ok(p_att, pub)
    assert "track_record" not in _payload(p_att)
    a_att = (await _score(f"/skill/trust-score/{anchored}")).json()["gate_attestation"]
    assert _jws_ok(a_att, pub)
    assert _payload(a_att)["track_record"]["anchor_tx"] == tx


# ------------------------------------------------------------------ C031

@pytest.mark.asyncio
@pytest.mark.parametrize("n", [0, 1, 2])
async def test_c031_fewer_than_three_endorsements_withheld_not_zero(pool, n):
    """C031: with 0-2 endorsements trust_score is null and withheld; silence: three endorsements give a number."""
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        for _ in range(n):
            e = await factory.agent(conn)
            await factory.seed_score(conn, e, 80.0)
            await _endorse(conn, e, did)
        full = await factory.agent(conn)
        for _ in range(3):
            e = await factory.agent(conn)
            await factory.seed_score(conn, e, 80.0)
            await _endorse(conn, e, full)
    body = (await _score(f"/skill/trust-score/{did}")).json()
    assert body["trust_score"] is None and body["withheld"] is True
    ok = (await _score(f"/skill/trust-score/{full}")).json()
    assert isinstance(ok["trust_score"], (int, float)) and ok["withheld"] is False


# ------------------------------------------------------------------ C032

JUNK = ["did:moltrust:<script>", "notadid", "did:", "did:moltrust:", "0x" + "ab" * 20,
        "did:moltrust:abc:", "did:moltrust:" + "a" * 300]


@pytest.mark.asyncio
async def test_c032_junk_dids_rejected_without_cache_row(pool):
    """C032: a stream of junk DIDs answers 4xx and writes no trust_score_cache row; silence: a registered DID is scored."""
    async with pool.acquire() as conn:
        before = await conn.fetchval("SELECT count(*) FROM trust_score_cache")
    for junk in JUNK:
        r = await _score(f"/skill/trust-score/{junk}")
        assert 400 <= r.status_code < 500, (junk, r.status_code)
    async with pool.acquire() as conn:
        after = await conn.fetchval("SELECT count(*) FROM trust_score_cache")
        rows = await conn.fetchval("SELECT count(*) FROM trust_score_cache WHERE did = ANY($1::text[])", JUNK)
        did = await factory.agent(conn)
        await factory.seed_score(conn, did, 60.0)
    assert rows == 0 and after == before
    ok = await _score(f"/skill/trust-score/{did}")
    assert ok.status_code == 200 and ok.json()["trust_score"] == 60.0


@pytest.mark.asyncio
async def test_c032_rate_limited_on_full_app(pool):
    """C032: more than 60 requests a minute on the full app meet 429; silence: requests below the limit are scored."""
    import app.main as main
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        await factory.seed_score(conn, did, 60.0)
    main.limiter.reset()
    try:
        async with lab.client(main.app) as c:
            codes = [(await c.get(f"/skill/trust-score/{did}")).status_code for _ in range(62)]
    finally:
        main.limiter.reset()
    assert all(code == 200 for code in codes[:60])
    assert 429 in codes[60:]
