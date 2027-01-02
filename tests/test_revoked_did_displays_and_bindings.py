"""Displays that rate a revoked DID, and bindings made with its key
(ops FIX-WIDERRUF-ANZEIGE-1223).

Six places showed a rating for a revoked DID without the revocation:
/reputation/query, /reputation/batch-sync, /compliance/report and the signal
provider's verify, leaderboard and badge routes. Four routes tied a new
identifier to a revoked DID with its own key: /identity/bind, /identity/bridge,
/identity/bridge-simple and /identity/spiffe/bind. And the key still obtained a
signed receipt from /enforce/check-with-evidence, although a request signed
with the key of a revoked DID is refused there.

Each place has a test with a revoked DID and a silence probe with a live one.

Invariants: docs/invariants/c-no-endpoint-affirms-a-revoked-did.yaml and
docs/invariants/c-revoked-did-issues-nothing.yaml. Needs the API rig in
tests/conftest.py (sandbox database).
"""
import json
import secrets
import uuid

import pytest
import pytest_asyncio

from tests.svid_rig import CA, TRUST_DOMAIN, configure, make_svid, sign
from tests.test_bridge_signs_external_did import _bridge, _bridge_msg, _evm_sign, nonce_ok  # noqa: F401
from tests.test_enforce_check_with_evidence import _body as _evidence_body, receipt_key  # noqa: F401
from tests.test_identifier_one_spelling import _bind, _stored, bind_rig  # noqa: F401
from tests.test_revoked_did_remaining_routes import (  # noqa: F401
    REASON, _assert_refused, _assert_unavailable, _db, _hdr, _no_rate_limit, _revoke, lookup_fails,
)


@pytest_asyncio.fixture
async def agents(credit_test_agent):
    """credit_test_agent plus removal of the rows these tests hang on the agents."""
    made: list[str] = []

    async def _make():
        did, key = await credit_test_agent()
        made.append(did)
        return did, key

    yield _make
    for sql in ("DELETE FROM ratings WHERE to_did = ANY($1::text[])",
                "DELETE FROM sports_predictions WHERE agent_did = ANY($1::text[])",
                "DELETE FROM signal_providers WHERE agent_did = ANY($1::text[])",
                "DELETE FROM did_bridges WHERE moltrust_did = ANY($1::text[])",
                "DELETE FROM spiffe_bindings WHERE did = ANY($1::text[])"):
        await _db("execute", sql, made)


def _assert_states_revocation(revoked):
    assert revoked and revoked["reason"] == REASON and revoked["at"], revoked


# ── the reputation displays ─────────────────────────────────────────────────

async def _rated(agents, score=5):
    did, key = await agents()
    rater, _ = await agents()
    await _db("execute", "INSERT INTO ratings (from_did, to_did, score, created_at) "
                         "VALUES ($1, $2, $3, now())", rater, did, score)
    return did, key


async def test_reputation_query_names_the_revocation(async_client, agents):
    did, _ = await _rated(agents)
    await _revoke(did)
    r = await async_client.get(f"/reputation/query/{did}")
    assert r.status_code == 200, r.text
    body = r.json()
    _assert_states_revocation(body.get("revoked"))
    assert body["score"] == 0.0 and body["grade"] == "REVOKED"
    assert body["total_ratings"] == 1


async def test_reputation_query_silence_probe(async_client, agents):
    did, _ = await _rated(agents)
    body = (await async_client.get(f"/reputation/query/{did}")).json()
    assert body["score"] == 5.0 and body["total_ratings"] == 1
    assert body.get("revoked") is None and "grade" not in body


async def test_batch_sync_names_the_revocation_per_did(async_client, agents):
    """The live DID in the same batch keeps its score."""
    (gone, _), (live, key) = await _rated(agents), await _rated(agents, 4)
    await _revoke(gone)
    r = await async_client.post("/reputation/batch-sync", json={"dids": [gone, live]},
                                headers=_hdr(key))
    assert r.status_code == 200, r.text
    first, second = r.json()["results"]
    assert (first["did"], second["did"]) == (gone, live)
    _assert_states_revocation(first.get("revoked"))
    assert first["score"] == 0.0 and first["grade"] == "REVOKED" and first["total_ratings"] == 1
    assert second["score"] == 4.0 and second.get("revoked") is None and "grade" not in second


async def test_batch_sync_names_the_revocation_of_an_unrated_did(async_client, agents):
    (gone, _), (_, key) = await agents(), await agents()
    await _revoke(gone)
    r = await async_client.post("/reputation/batch-sync", json={"dids": [gone]}, headers=_hdr(key))
    _assert_states_revocation(r.json()["results"][0].get("revoked"))


# ── the compliance report ───────────────────────────────────────────────────

async def test_compliance_report_names_the_revocation(async_client, agents):
    did, key = await _rated(agents)
    await _revoke(did)
    r = await async_client.get(f"/compliance/report/{did}?format=json", headers=_hdr(key))
    assert r.status_code == 200, r.text
    body = r.json()
    _assert_states_revocation(body.get("revoked"))
    assert body["trust_score"] == {"score": None, "total_ratings": 1}

    page = await async_client.get(f"/compliance/report/{did}", headers=_hdr(key))
    assert page.status_code == 200
    assert "REVOKED" in page.text and REASON in page.text
    assert "<td>5.0</td>" not in page.text


async def test_compliance_report_silence_probe(async_client, agents):
    did, key = await _rated(agents)
    body = (await async_client.get(f"/compliance/report/{did}?format=json",
                                   headers=_hdr(key))).json()
    assert body["trust_score"] == {"score": 5.0, "total_ratings": 1}
    assert body.get("revoked") is None
    page = await async_client.get(f"/compliance/report/{did}", headers=_hdr(key))
    assert "<td>5.0</td>" in page.text and "REVOKED" not in page.text


# ── the signal provider displays ────────────────────────────────────────────

async def _provider(agents, settled=20):
    """A provider with `settled` correct predictions that count (app/prediction_count.py)."""
    did, _ = await agents()
    pid = f"sp_{uuid.uuid4().hex[:8]}"
    await _db("execute", "INSERT INTO signal_providers (provider_id, agent_did, provider_name) "
                         "VALUES ($1, $2, 'tc-provider')", pid, did)
    for i in range(settled):
        await _db("execute",
                  "INSERT INTO sports_predictions (agent_did, event_id, prediction, event_start, "
                  "commitment_hash, created_at, outcome, correct, settled_at) "
                  "VALUES ($1, $2, $3::jsonb, now(), $4, '2026-01-01T00:00:00Z', $5::jsonb, true, now())",
                  did, f"test:{i}-{uuid.uuid4().hex[:8]}",
                  json.dumps({"outcome": "home_win", "confidence": 0.9}), secrets.token_hex(32),
                  json.dumps({"source": "api-football", "kickoff": "2026-01-02T00:00:00Z", "fixture_id": i}))
    return did, pid


async def test_signal_verify_names_the_revocation(async_client, agents):
    did, pid = await _provider(agents)
    await _revoke(did)
    r = await async_client.get(f"/sports/signals/verify/{pid}")
    assert r.status_code == 200, r.text
    body = r.json()
    _assert_states_revocation(body.get("revoked"))
    assert body["verified"] is False
    track = body["track_record"]
    assert track["settled"] == 20
    assert {track[f] for f in ("accuracy", "roi_estimate", "avg_confidence",
                               "calibration_score")} == {None}


async def test_signal_verify_silence_probe(async_client, agents):
    _, pid = await _provider(agents)
    body = (await async_client.get(f"/sports/signals/verify/{pid}")).json()
    assert body["track_record"]["accuracy"] == 1.0
    assert body.get("revoked") is None and body.get("verified", True) is True


async def _board(client):
    r = await client.get("/sports/signals/leaderboard")
    assert r.status_code == 200, r.text
    return [p["provider_id"] for p in r.json()["providers"]]


async def test_leaderboard_leaves_out_a_revoked_provider(async_client, agents):
    (gone, gone_pid), (_, live_pid) = await _provider(agents), await _provider(agents)
    before = await _board(async_client)
    assert gone_pid in before and live_pid in before
    await _revoke(gone)
    after = await _board(async_client)
    assert gone_pid not in after and live_pid in after


async def test_signal_badge_says_revoked_at_once(async_client, agents):
    """The badge is embedded in foreign pages: no cached copy may outlive the revocation."""
    did, pid = await _provider(agents)
    url = f"/sports/signals/badge/{pid}.svg"
    live = await async_client.get(url)
    assert "Verified Signal Provider" in live.text and "100.0% accuracy" in live.text
    assert "REVOKED" not in live.text
    await _revoke(did)
    r = await async_client.get(url, headers={"If-None-Match": live.headers.get("etag", '"none"')})
    assert r.status_code == 200, r.text
    assert "REVOKED" in r.text and "accuracy" not in r.text and "Verified" not in r.text
    assert r.headers["content-type"] == "image/svg+xml; charset=utf-8"
    for answer in (live, r):
        assert answer.headers["cache-control"] == "public, no-cache"


# ── the bindings ────────────────────────────────────────────────────────────

def _wallet():
    return "0x" + secrets.token_hex(20)


async def test_bind_refuses_revoked_did(async_client, agents, bind_rig):  # noqa: F811
    did, key = await agents()
    await _revoke(did)
    _assert_refused(await _bind(async_client, key, did, _wallet()))
    assert await _stored(did) is None


async def test_bind_silence_probe(async_client, agents, bind_rig):  # noqa: F811
    did, key = await agents()
    wallet = _wallet()
    r = await _bind(async_client, key, did, wallet)
    assert r.status_code == 200, r.text
    assert await _stored(did) == wallet


async def test_bind_without_a_revocation_status_is_503(async_client, agents, bind_rig,  # noqa: F811
                                                       lookup_fails):  # noqa: F811
    did, key = await agents()
    _assert_unavailable(await _bind(async_client, key, did, _wallet()))
    assert await _stored(did) is None


BRIDGES = "SELECT count(*) FROM did_bridges WHERE moltrust_did = $1"


async def _bridge_with_proof(client, did, key):
    from eth_account import Account
    acct = Account.create()
    await _db("execute", "UPDATE agents SET wallet_address = $1, wallet_chain = 'base' "
                         "WHERE did = $2", acct.address, did)
    ext, nonce = f"did:example:{secrets.token_hex(16)}", "n-" + uuid.uuid4().hex[:8]
    proof = _evm_sign(acct, _bridge_msg(did, ext, acct.address, nonce, "base"))
    return await _bridge(client, key, did, acct.address, ext, proof, nonce)


async def _bridge_simple(client, did, key):
    return await client.post("/identity/bridge-simple", headers=_hdr(key),
                             json={"external_did": f"did:example:{secrets.token_hex(16)}"})


@pytest.mark.parametrize("make", [_bridge_with_proof, _bridge_simple])
async def test_bridge_refuses_revoked_did(async_client, agents, nonce_ok, make):  # noqa: F811
    did, key = await agents()
    await _revoke(did)
    _assert_refused(await make(async_client, did, key))
    assert await _db("fetchval", BRIDGES, did) == 0


@pytest.mark.parametrize("make", [_bridge_with_proof, _bridge_simple])
async def test_bridge_silence_probe(async_client, agents, nonce_ok, make):  # noqa: F811
    did, key = await agents()
    r = await make(async_client, did, key)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "bridged"
    assert await _db("fetchval", BRIDGES, did) == 1


@pytest.mark.parametrize("make", [_bridge_with_proof, _bridge_simple])
async def test_bridge_without_a_revocation_status_is_503(async_client, agents, nonce_ok,  # noqa: F811
                                                         lookup_fails, make):  # noqa: F811
    did, key = await agents()
    _assert_unavailable(await make(async_client, did, key))
    assert await _db("fetchval", BRIDGES, did) == 0


SPIFFE = "SELECT count(*) FROM spiffe_bindings WHERE did = $1"


@pytest.fixture
def ca(monkeypatch, tmp_path):
    ca = CA()
    configure(monkeypatch, tmp_path, {TRUST_DOMAIN: [ca]})
    return ca


async def _spiffe_bind(client, ca, did, key, **headers):
    uri = f"spiffe://{TRUST_DOMAIN}/bind/{uuid.uuid4().hex[:12]}"
    ch = await client.post("/identity/spiffe/challenge", json={"spiffe_uri": uri, "did": did},
                           headers=_hdr(key))
    assert ch.status_code == 200, ch.text
    svid_key, svid = make_svid(uri, ca=ca)
    return await client.post("/identity/spiffe/bind", headers=_hdr(key, **headers), json={
        "spiffe_uri": uri, "did": did, "nonce": ch.json()["nonce"], "svid": svid,
        "signature": sign(svid_key, ch.json()["message"].encode())})


async def test_spiffe_bind_refuses_revoked_did(async_client, agents, ca):
    did, key = await agents()
    await _revoke(did)
    _assert_refused(await _spiffe_bind(async_client, ca, did, key))
    assert await _db("fetchval", SPIFFE, did) == 0


async def test_spiffe_bind_refuses_an_admin_for_a_revoked_did(async_client, agents, ca, monkeypatch):
    monkeypatch.setenv("ADMIN_KEY", "test-admin-key")
    (did, _), (_, live_key) = await agents(), await agents()
    await _revoke(did)
    r = await _spiffe_bind(async_client, ca, did, live_key, **{"X-Admin-Key": "test-admin-key"})
    _assert_refused(r, did=did, role="subject")
    assert await _db("fetchval", SPIFFE, did) == 0


async def test_spiffe_bind_silence_probe(async_client, agents, ca):
    did, key = await agents()
    r = await _spiffe_bind(async_client, ca, did, key)
    assert r.status_code == 200, r.text
    assert await _db("fetchval", SPIFFE, did) == 1


async def test_spiffe_bind_without_a_revocation_status_is_503(async_client, agents, ca,
                                                              lookup_fails):  # noqa: F811
    did, key = await agents()
    _assert_unavailable(await _spiffe_bind(async_client, ca, did, key))
    assert await _db("fetchval", SPIFFE, did) == 0


# ── POST /enforce/check-with-evidence ───────────────────────────────────────

@pytest.fixture
def uncounted(monkeypatch):
    """Stands in for the evidence meter, which has its own tests."""
    import app.main as m

    async def _boundary(*a, **k):
        return None, {}
    monkeypatch.setattr(m, "_evidence_boundary", _boundary)


async def _receipt(client, key):
    return await client.post("/enforce/check-with-evidence", json=_evidence_body(),
                             headers=_hdr(key))


async def test_a_receipt_is_refused_to_the_key_of_a_revoked_did(
        async_client, agents, receipt_key, uncounted):  # noqa: F811
    did, key = await agents()
    await _revoke(did)
    r = await _receipt(async_client, key)
    _assert_refused(r)
    assert "receipt" not in r.json()


async def test_a_receipt_silence_probe(async_client, agents, receipt_key, uncounted):  # noqa: F811
    _, key = await agents()
    r = await _receipt(async_client, key)
    assert r.status_code == 200, r.text
    assert r.json()["receipt"]


async def test_a_receipt_without_a_revocation_status_is_503(
        async_client, agents, receipt_key, uncounted, lookup_fails):  # noqa: F811
    _, key = await agents()
    r = await _receipt(async_client, key)
    _assert_unavailable(r)
    assert "receipt" not in r.json()
