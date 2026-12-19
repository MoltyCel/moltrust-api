"""POST /identity/import-score takes a score only inside the range of its system,
and a self-reported score carries a capped weight.

Class K6 (ops KLASSEN-SWEEP-1219): a verifier binds every input field it
trusts. The external score is reported by the caller, and no proof from the
external system is checked, so the route bounds it and caps its weight:

  * meeet: 0 to 1100 (the range _map_meeet_score maps); every other system:
    0 to 1. Outside the range, NaN or infinity: 422.
  * the endorsement weight is at most SELF_REPORTED_IMPORT_WEIGHT (0.3, the
    weight the admin batch import gives an imported score).
  * a bridge without a control proof imports nothing
    (tests/test_bridge_control_proof.py).

Registry: docs/verifiers/registry.yaml (api-identity-import-score).
The first block needs no database; the route tests need the API rig in
tests/conftest.py (sandbox database).
"""
import math
import secrets
import uuid

import pytest

DID = "did:moltrust:" + "b2" * 8


def _req(score, system="generic"):
    from app.main import ScoreImportRequest
    return ScoreImportRequest(moltrust_did=DID, external_did="did:example:x",
                              external_score=score, external_system=system)


# --- the request model, no database ------------------------------------------------

@pytest.mark.parametrize("score,system", [
    (1.5, "generic"), (80, "generic"), (1e9, "generic"), (2, "aeoess"), (2, "agentid"),
    (2, "agentnexus"), (1101, "meeet"), (1e9, "meeet"), (-0.1, "generic"), (-1, "meeet"),
    (math.nan, "generic"), (math.inf, "generic"), (math.nan, "meeet"), (math.inf, "meeet"),
])
def test_score_outside_its_range_is_refused(score, system):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        _req(score, system)


@pytest.mark.parametrize("score,system", [
    (0, "generic"), (0.9, "generic"), (1.0, "generic"), (1.0, "aeoess"), (0.5, "agentid"),
    (1, "agentnexus"), (0, "meeet"), (550, "meeet"), (1100, "meeet"),
])
def test_score_inside_its_range_is_accepted(score, system):
    """Schweigeprobe: every documented value still passes."""
    assert _req(score, system).external_score == score


def test_unknown_system_still_refused():
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        _req(0.5, "other")


def test_self_reported_weight_is_capped():
    from app.main import SELF_REPORTED_IMPORT_WEIGHT, _import_weight
    assert SELF_REPORTED_IMPORT_WEIGHT == 0.3
    assert _import_weight(100.0) == pytest.approx(0.3)
    assert _import_weight(50.0) == pytest.approx(0.15)
    assert 0 < _import_weight(95.0) <= 0.3


# --- the route, against the sandbox database ------------------------------------------

IMPORT_ENDORSER = "did:moltrust:external_import"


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
    seen: list[tuple[str, str]] = []
    yield seen
    async with db_pool.acquire() as conn:
        for ext, did in seen:
            await conn.execute("DELETE FROM did_bridges WHERE external_did = $1", ext)
            await conn.execute(
                "DELETE FROM endorsements WHERE endorser_did = $1 AND endorsed_did = $2",
                IMPORT_ENDORSER, did)


async def _proven_bridge(did):
    from app.main import db_pool
    ext = f"did:example:{uuid.uuid4().hex}"
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO did_bridges (external_did, moltrust_did, chain, wallet_address) "
            "VALUES ($1, $2, 'base', $3)", ext, did, "0x" + secrets.token_hex(20))
    return ext


async def _import(client, key, did, ext, score, system="generic"):
    return await client.post(
        "/identity/import-score", headers={"X-API-Key": key},
        json={"moltrust_did": did, "external_did": ext,
              "external_score": score, "external_system": system})


async def _weights(did):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT weight FROM endorsements WHERE endorser_did = $1 AND endorsed_did = $2",
            IMPORT_ENDORSER, did)
    return [float(r["weight"]) for r in rows]


async def test_route_refuses_score_above_range(async_client, credit_test_agent, bridges):
    did, key = await credit_test_agent()
    ext = await _proven_bridge(did)
    bridges.append((ext, did))
    for score, system in ((1e9, "generic"), (1e9, "meeet"), (1101, "meeet")):
        r = await _import(async_client, key, did, ext, score, system)
        assert r.status_code == 422, r.text
    assert await _weights(did) == []


async def test_route_caps_the_weight_of_a_self_reported_score(async_client, credit_test_agent,
                                                              bridges):
    did, key = await credit_test_agent()
    ext = await _proven_bridge(did)
    bridges.append((ext, did))
    r = await _import(async_client, key, did, ext, 1100, "meeet")
    assert r.status_code == 200, r.text
    assert r.json()["mapped_score"] == 100.0
    assert r.json()["weight"] == pytest.approx(0.3)
    assert await _weights(did) == [pytest.approx(0.3)]
