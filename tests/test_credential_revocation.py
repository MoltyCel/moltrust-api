"""POST /credentials/revoke, and the status lists for credentials MoltGuard signs.

Ops STATUSLISTE-MG-1223. Before, one credential could only be revoked with SQL by
hand, without a reason and without an event, and a credential of MoltGuard had no
position in the lists. The lists are read as in
tests/test_credential_status_routes.py: by a stranger, with nothing imported from
app/status_list.py.

Runs against the sandbox database.
"""
import datetime
import json
import os
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from tests.test_check_status_list import check
from tests.test_credential_status_routes import ADMIN, _bits, _issue

ARCHIVE = Path(__file__).resolve().parents[1] / "migrations" / "2026-10-20_vc_archive.sql"
REVOKE = "/credentials/revoke"
RESERVE, REVOKED = "/internal/credential-status/reserve", "/internal/credential-status/revoked"
LISTS = "https://api.moltrust.ch/status-lists/revocation"


@pytest.fixture(autouse=True)
def _env(monkeypatch, ephemeral_signing_key):
    import app.main as m
    monkeypatch.setenv("ADMIN_KEY", ADMIN)
    monkeypatch.setattr(m, "publish_to_ipfs", lambda vc: None)
    monkeypatch.setattr(m.limiter, "enabled", False)


async def _sql(sql, *args):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        return await conn.fetch(sql, *args)


async def _revoke(client, status=200, **body):
    r = await client.post(REVOKE, json={"reason": "key leaked", **body}, headers={"X-Admin-Key": ADMIN})
    assert r.status_code == status, r.text
    return r.json()


async def _names(vc) -> dict:
    proof = vc["proof"]["proofValue"]
    row, = await _sql("SELECT id FROM credentials WHERE proof_value = $1", proof)
    return {"credential_id": row["id"], "proof_value": proof, "status_id": vc["credentialStatus"][0]["id"]}


async def _verdict(client, vc):
    return (await client.post("/credentials/verify", json={"credential": vc})).json()


# ── one credential ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", ["credential_id", "proof_value", "status_id"])
async def test_one_credential_is_revoked_with_reason_time_and_event(async_client, credit_test_agent, name):
    did, key = await credit_test_agent()
    revoked, kept = await _issue(async_client, key, did), await _issue(async_client, key, did)
    names = await _names(revoked)

    answer = await _revoke(async_client, **{name: names[name]})

    assert answer["subject_did"] == did and answer["credential_id"] == names["credential_id"]
    assert await _bits(async_client, revoked) == {"revocation": 1, "suspension": 0}
    assert await _bits(async_client, kept) == {"revocation": 0, "suspension": 0}
    verdict = await _verdict(async_client, revoked)
    assert (verdict["valid"], verdict["revoked"]) == (False, True)
    assert (await _verdict(async_client, kept))["valid"] is True

    row, = await _sql("SELECT reason, revoked_at FROM credential_revocations WHERE subject_did = $1", did)
    assert row["reason"] == "key leaked"
    assert abs(datetime.datetime.now(datetime.timezone.utc) - row["revoked_at"]).total_seconds() < 60
    events = (await async_client.get(f"/caep/pending/{did}")).json()["events"]
    event, = [e for e in events if e["event_type"] == "credential_revoked"]
    assert event["event_id"] == answer["event_id"]
    assert event["payload"]["status_id"] == names["status_id"]
    assert event["payload"]["reason"] == "key leaked"

    # Under another of its names it is the same credential.
    for other in names:
        again = await _revoke(async_client, 409, **{other: names[other]})
        assert again["detail"]["code"] == "already_revoked" and again["detail"]["reason"] == "key leaked"


async def test_a_revocation_is_not_taken_back(async_client, credit_test_agent):
    did, key = await credit_test_agent()
    vc = await _issue(async_client, key, did)
    names = await _names(vc)
    await _revoke(async_client, credential_id=names["credential_id"])
    await _sql("UPDATE credentials SET revoked = FALSE, revoked_at = NULL WHERE id = $1", names["credential_id"])
    assert await _bits(async_client, vc) == {"revocation": 1, "suspension": 0}
    r = await async_client.post(f"/identity/unrevoke/{did}", headers={"X-API-Key": key, "X-Admin-Key": ADMIN})
    assert r.status_code == 409  # the DID is not revoked, and this is about DIDs only
    assert await _bits(async_client, vc) == {"revocation": 1, "suspension": 0}


async def test_a_credential_from_before_the_lists_is_revoked_too(async_client, credit_test_agent):
    did, _ = await credit_test_agent()
    proof = os.urandom(64).hex()
    await _sql("INSERT INTO credentials (subject_did, credential_type, proof_value, raw_vc) "
               "VALUES ($1, 'AgentTrustCredential', $2, $3)", did, proof, json.dumps({"type": []}))
    answer = await _revoke(async_client, proof_value=proof)
    assert answer["status_id"] is None and answer["event_id"]
    row, = await _sql("SELECT revoked, revoked_at FROM credentials WHERE proof_value = $1", proof)
    assert row["revoked"] is True and row["revoked_at"]


async def test_nobody_revokes_without_the_admin_key(async_client, credit_test_agent, monkeypatch):
    did, key = await credit_test_agent()
    _, stranger = await credit_test_agent()
    vc = await _issue(async_client, key, did)
    body = {"credential_id": (await _names(vc))["credential_id"], "reason": "not mine"}
    for headers in ({}, {"X-API-Key": key}, {"X-API-Key": stranger}, {"X-Admin-Key": ""},
                    {"X-Admin-Key": ADMIN[:-1]}, {"X-Admin-Key": key}, {"X-MolTrust-DID": did}):
        for sent in (body, {}):  # and no word about the body
            r = await async_client.post(REVOKE, json=sent, headers=headers)
            assert r.status_code == 403, (headers, r.text)
    monkeypatch.delenv("ADMIN_KEY")
    for given in ("", ADMIN):
        assert (await async_client.post(REVOKE, json=body, headers={"X-Admin-Key": given})).status_code == 403
    assert await _bits(async_client, vc) == {"revocation": 0, "suspension": 0}
    assert not await _sql("SELECT 1 FROM credential_revocations WHERE subject_did = $1", did)


@pytest.mark.parametrize("status, body", [
    (422, {}),
    (422, {"credential_id": 1, "proof_value": "ab"}),
    (422, {"credential_id": 1, "did": "did:moltrust:0"}),
    (422, {"credential_id": 0}),
    (422, {"credential_id": 1, "reason": "  "}),
    (422, {"credential_id": 1, "reason": "two\nlines"}),
    (404, {"credential_id": 2**31 - 1}),
    (404, {"proof_value": "00"}),
    (404, {"status_id": f"{LISTS}/999999#5"}),
    (404, {"status_id": f"{LISTS}/1#131072"}),
    (404, {"status_id": "https://example.org/status-lists/revocation/1#5"}),
])
async def test_a_request_that_names_no_credential_changes_nothing(async_client, status, body):
    before = await _sql("SELECT count(*) AS n FROM credential_revocations")
    await _revoke(async_client, status, **body)
    assert await _sql("SELECT count(*) AS n FROM credential_revocations") == before


async def test_a_lost_event_does_not_undo_the_revocation(async_client, credit_test_agent, monkeypatch):
    from app import credential_revocation

    async def lost(*_):
        return None
    monkeypatch.setattr(credential_revocation, "emit_caep_event_logged", lost)
    did, key = await credit_test_agent()
    vc = await _issue(async_client, key, did)
    assert (await _revoke(async_client, status_id=vc["credentialStatus"][0]["id"]))["event_id"] is None
    assert await _bits(async_client, vc) == {"revocation": 1, "suspension": 0}


# ── credentials MoltGuard signs ─────────────────────────────────────────────

async def _reserve(client, did, **more):
    r = await client.post(RESERVE, json={"subject_did": did, "credential_type": "BuyerAgentCredential", **more})
    assert r.status_code == 200, r.text
    # What a verifier needs of the credential. MoltGuard's issuer differs from
    # that of the lists; _bits compares the two for credentials of this API.
    return {"issuer": "did:web:api.moltrust.ch", **r.json()}


async def test_a_credential_of_moltguard_is_revoked_by_its_status_id(async_client, credit_test_agent):
    from app.agent_watch import observe
    from app.main import db_pool
    did, _ = await credit_test_agent()
    reference = "row-" + os.urandom(6).hex()
    vc, kept = await _reserve(async_client, did, reference=reference), await _reserve(async_client, did)
    status_id, kept_id = (c["credentialStatus"][0]["id"] for c in (vc, kept))
    ask = {"status_ids": [status_id, kept_id], "references": [reference, "unknown"]}
    assert await _bits(async_client, vc) == {"revocation": 0, "suspension": 0}
    assert (await async_client.post(REVOKED, json=ask)).json() == {"revoked": {}}

    answer = await _revoke(async_client, status_id=vc["credentialStatus"][1]["id"])  # either entry names it

    assert (answer["credential_id"], answer["status_id"], answer["credential_type"]) == (
        None, status_id, "BuyerAgentCredential")
    assert await _bits(async_client, vc) == {"revocation": 1, "suspension": 0}
    assert await _bits(async_client, kept) == {"revocation": 0, "suspension": 0}
    note = {"at": answer["revoked_at"], "reason": "key leaked"}
    assert (await async_client.post(REVOKED, json=ask)).json() == {"revoked": {status_id: note, reference: note}}

    # A subscriber to the DID (app/agent_watch.py) sees it as well.
    async def score(*_):
        return {"score": None, "withheld": True}
    async with db_pool.acquire() as conn:
        seen = await observe(conn, did, datetime.datetime.now(datetime.timezone.utc), score_fn=score)
    assert [v for (kind, _), v in seen.items() if kind == "credential"] == [
        {"type": "BuyerAgentCredential", "status": "revoked", "expires_at": None}]


async def test_revoking_the_subject_shows_in_a_credential_of_moltguard(async_client, credit_test_agent):
    did, key = await credit_test_agent()
    vc = await _reserve(async_client, did)
    r = await async_client.post("/identity/revoke", json={"did": did, "reason": "test"}, headers={"X-API-Key": key})
    assert r.status_code == 200, r.text
    assert await _bits(async_client, vc) == {"revocation": 0, "suspension": 1}


async def test_only_this_host_reaches_the_routes_for_moltguard(async_client, app_with_lifespan):
    body = {RESERVE: {"subject_did": "did:moltrust:0", "credential_type": "X1"}, REVOKED: {}}
    for path, sent in body.items():
        for header in ("X-Real-IP", "X-Forwarded-For", "Forwarded"):
            r = await async_client.post(path, json=sent, headers={header: "127.0.0.1"})
            assert r.status_code == 404, (path, header)
        far = httpx.ASGITransport(app=app_with_lifespan, client=("192.0.2.7", 1))
        async with httpx.AsyncClient(transport=far, base_url="http://test") as client:
            assert (await client.post(path, json=sent)).status_code == 404
    assert not [p for p in app_with_lifespan.openapi()["paths"] if "internal" in p or p == REVOKE]


@pytest.mark.parametrize("path, body", [
    (RESERVE, {"subject_did": "nobody", "credential_type": "X1"}),
    (RESERVE, {"subject_did": "did:moltrust:0", "credential_type": "a b"}),
    (RESERVE, {"subject_did": "did:moltrust:0", "credential_type": "X1", "reference": "a b"}),
    (REVOKED, {"status_ids": ["https://example.org/status-lists/revocation/1#5"]}),
])
async def test_unusable_values_from_moltguard_are_refused(async_client, path, body):
    assert (await async_client.post(path, json=body)).status_code == 422


async def test_without_a_register_moltguard_gets_no_status_and_no_verdict(async_client, monkeypatch):
    import app.main as m

    class Gone:
        def acquire(self):
            raise OSError("connection refused")
    monkeypatch.setattr(m, "CREDITS_ENABLED", False)
    monkeypatch.setattr(m, "db_pool", Gone())
    r = await async_client.post(RESERVE, json={"subject_did": "did:moltrust:0", "credential_type": "X1"})
    assert (r.status_code, r.json()["code"]) == (503, "credential_status_unavailable")
    assert (await async_client.post(REVOKED, json={"references": ["x"]})).status_code == 503


# ── the hourly check on this database ───────────────────────────────────────

@pytest_asyncio.fixture
async def archive(async_client):
    """Live has the table, .github/scripts/ci_init_db.sh does not run its migration."""
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        await conn.execute(ARCHIVE.read_text())


async def test_the_check_reads_the_revocations(async_client, credit_test_agent, archive):
    did, key = await credit_test_agent()
    own, foreign = await _issue(async_client, key, did), await _reserve(async_client, did)
    for vc in (own, foreign):
        await _revoke(async_client, status_id=vc["credentialStatus"][0]["id"])
    ids = [r["id"] for r in await _sql(
        "SELECT id FROM credential_revocations WHERE subject_did = $1 ORDER BY id", did)]

    def about_these():
        return [p for p in register.problems() if any(p.startswith(f"revocation {i}") for i in ids)]

    register = check.read_register()
    for vc in (own, foreign):
        n, i = check.positions_named(vc)["revocation"]
        assert i in register.expected["revocation", n]
    assert about_these() == []

    await _sql("UPDATE credentials SET revoked = FALSE WHERE subject_did = $1", did)
    await _sql("DELETE FROM caep_events WHERE did = $1", did)
    register = check.read_register()
    assert len(about_these()) == 3  # taken back, and no event for either


async def test_the_check_finds_a_skill_credential_without_a_status(async_client, credit_test_agent, archive):
    did, _ = await credit_test_agent()
    named = await _reserve(async_client, did)
    insert = ("INSERT INTO skill_credentials (skill_hash, agent_did, skill_name, skill_version, github_url, "
              "audit_score, credential) VALUES ($1, $2, 'x', '1', 'x', 90, $3)")
    try:
        await _sql(insert, os.urandom(8).hex(), did, json.dumps({**named, "proof": {"jws": "a"}}))
        assert not [p for p in check.read_register().problems() if did in p]
        await _sql(insert, os.urandom(8).hex(), did, json.dumps({"proof": {"jws": "b"}}))
        assert [p for p in check.read_register().problems() if did in p] == [
            f"credential for {did} went out without a status"]
    finally:
        await _sql("DELETE FROM skill_credentials WHERE agent_did = $1", did)
