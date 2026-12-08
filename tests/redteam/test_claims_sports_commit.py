"""Attack tests for POST /sports/predictions/commit, POST /sports/fantasy/lineups/commit
and POST /sports/signals/register (claims C112-C118).

Handler alone, unchanged (tests/redteam/lab.py). The productive anchor door
(app.main.anchor_to_base) is recorded instead of sending (factory_b3.anchors).
"""
import asyncio
import uuid

import pytest

from tests.redteam import factory, factory_b3, lab
from tests.redteam.factory_b2 import issuer_key  # noqa: F401  fixture
from tests.redteam.factory_b3 import anchors  # noqa: F401  fixture

PREDICT = "/sports/predictions/commit"
LINEUP = "/sports/fantasy/lineups/commit"
SIGNALS = "/sports/signals/register"


async def _post(handler, path, body, key):
    app = lab.isolated_app(handler)
    async with lab.client(app) as c:
        return await c.post(path, json=body, headers={"X-API-Key": key})


def _prediction(did, event=None):
    return {"agent_did": did, "event_id": event or f"nba:rt-{uuid.uuid4().hex[:10]}",
            "prediction": {"winner": "home"}, "event_start": factory_b3.future_iso()}


def _lineup(did, contest=None):
    return {"agent_did": did, "contest_id": contest or f"rt-{uuid.uuid4().hex[:10]}",
            "platform": "draftkings", "sport": "nfl", "contest_start_iso": factory_b3.future_iso(),
            "lineup": {"QB": "rt-player"}}


def _provider(did):
    return {"agent_did": did, "provider_name": f"rt-{did[-6:]}"}


async def _two_agents(pool):
    async with pool.acquire() as conn:
        await factory_b3.ensure_lineup_schema(conn)
        me = await factory.agent(conn)
        other = await factory.agent(conn)
        return me, other, await factory.key_for(conn, me), await factory.key_for(conn, other)


def _one_accepted_rest_conflict(responses):
    assert sum(r.is_success for r in responses) == 1, [r.status_code for r in responses]
    assert all(r.status_code == 409 for r in responses if not r.is_success), [r.text for r in responses]


async def _count(pool, sql, *args):
    async with pool.acquire() as conn:
        return await conn.fetchval(sql, *args)


# ------------------------------------------------------------------ C112, C113

@pytest.mark.asyncio
async def test_c112_lineup_under_foreign_did_refused(issuer_key, pool, anchors):
    """C112: a lineup committed under another agent's DID is refused and leaves no row; silence: the caller's own DID commits."""
    me, other, k_me, _ = await _two_agents(pool)
    r = await _post("fantasy_lineup_commit", LINEUP, _lineup(other), k_me)
    assert r.status_code == 403
    assert await _count(pool, "SELECT count(*) FROM fantasy_lineups WHERE agent_did = $1", other) == 0
    assert anchors == []
    ok = await _post("fantasy_lineup_commit", LINEUP, _lineup(me), k_me)
    assert ok.is_success, ok.text
    assert ok.json()["agent_did"] == me


@pytest.mark.asyncio
async def test_c113_duplicate_lineup_commitment_refused(issuer_key, pool, anchors):
    """C113: the same lineup commitment twice, sequentially and in parallel, keeps one row; silence: the first commitment is accepted."""
    me, _, k_me, _ = await _two_agents(pool)
    body = _lineup(me)
    first = await _post("fantasy_lineup_commit", LINEUP, body, k_me)
    assert first.is_success, first.text
    again = await _post("fantasy_lineup_commit", LINEUP, body, k_me)
    assert again.status_code == 409
    changed = dict(body, lineup={"QB": "rt-other-player"})
    assert (await _post("fantasy_lineup_commit", LINEUP, changed, k_me)).status_code == 409
    race = _lineup(me)
    rs = await asyncio.gather(*[_post("fantasy_lineup_commit", LINEUP, race, k_me) for _ in range(4)])
    _one_accepted_rest_conflict(rs)
    for contest in (body["contest_id"], race["contest_id"]):
        assert await _count(pool, "SELECT count(*) FROM fantasy_lineups WHERE agent_did = $1 AND contest_id = $2",
                            me, contest) == 1


# ------------------------------------------------------------------ C114, C115

@pytest.mark.asyncio
async def test_c114_prediction_under_foreign_did_refused(pool, anchors):
    """C114: a prediction committed under another agent's DID is refused and leaves no row; silence: the caller's own DID commits."""
    me, other, k_me, _ = await _two_agents(pool)
    r = await _post("sports_predict_commit", PREDICT, _prediction(other), k_me)
    assert r.status_code == 403
    assert await _count(pool, "SELECT count(*) FROM sports_predictions WHERE agent_did = $1", other) == 0
    assert anchors == []
    ok = await _post("sports_predict_commit", PREDICT, _prediction(me), k_me)
    assert ok.is_success, ok.text
    assert ok.json()["status"] == "committed"


@pytest.mark.asyncio
async def test_c115_second_prediction_same_event_refused(pool, anchors):
    """C115: a second prediction for one event (other content, other spelling of the id, parallel) is refused; silence: one per agent and event is accepted."""
    me, other, k_me, k_other = await _two_agents(pool)
    tag = uuid.uuid4().hex[:10]
    event = f"nba:rt-{tag}"
    first = await _post("sports_predict_commit", PREDICT, _prediction(me, event), k_me)
    assert first.is_success, first.text
    second = dict(_prediction(me, event), prediction={"winner": "away"})
    assert (await _post("sports_predict_commit", PREDICT, second, k_me)).status_code == 409
    respelled = _prediction(me, f"  NBA:RT_{tag}  ")
    assert (await _post("sports_predict_commit", PREDICT, respelled, k_me)).status_code == 409
    race_event = f"nba:rt-{uuid.uuid4().hex[:10]}"
    rs = await asyncio.gather(*[
        _post("sports_predict_commit", PREDICT, dict(_prediction(me, race_event), prediction={"n": i}), k_me)
        for i in range(4)])
    _one_accepted_rest_conflict(rs)
    for ev in (event, race_event):
        assert await _count(pool, "SELECT count(*) FROM sports_predictions WHERE agent_did = $1 AND event_id = $2",
                            me, ev) == 1
    # Another agent on the same event is a different prediction.
    assert (await _post("sports_predict_commit", PREDICT, _prediction(other, event), k_other)).status_code == 200


# ------------------------------------------------------------------ C116

@pytest.mark.asyncio
async def test_c116_test_agent_commit_and_provider_not_anchored(pool, anchors, chain):
    """C116: a platform=test agent's prediction and signal-provider registration reach no anchor; silence: a non-test agent's are anchored."""
    async with pool.acquire() as conn:
        probe = await factory.agent(conn, platform="test")
        k_probe = await factory.key_for(conn, probe)
        live = await factory.agent(conn)
        k_live = await factory.key_for(conn, live)
    r = await _post("sports_predict_commit", PREDICT, _prediction(probe), k_probe)
    assert r.is_success, r.text
    assert r.json()["base_tx_hash"] is None and r.json()["anchored"] is False
    r = await _post("signal_provider_register", SIGNALS, _provider(probe), k_probe)
    assert r.is_success, r.text
    assert r.json()["credential"]["tx_hash"] is None
    assert anchors == [] and chain.sent() == []
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT base_tx_hash FROM sports_predictions WHERE agent_did = $1", probe) is None

    ok = await _post("sports_predict_commit", PREDICT, _prediction(live), k_live)
    assert ok.status_code == 200 and ok.json()["anchored"] is True
    ok = await _post("signal_provider_register", SIGNALS, _provider(live), k_live)
    assert ok.is_success and ok.json()["credential"]["tx_hash"]
    assert len(anchors) == 2


# ------------------------------------------------------------------ C117, C118

@pytest.mark.asyncio
async def test_c117_foreign_did_not_registrable_as_provider(pool, anchors):
    """C117: registering another agent's DID (or a did:web) as signal provider is refused; silence: a caller registering itself succeeds."""
    me, other, k_me, _ = await _two_agents(pool)
    assert (await _post("signal_provider_register", SIGNALS, _provider(other), k_me)).status_code == 403
    web = {"agent_did": "did:web:rt.example", "provider_name": "rt-web"}
    assert (await _post("signal_provider_register", SIGNALS, web, k_me)).status_code == 403
    assert await _count(pool, "SELECT count(*) FROM signal_providers WHERE agent_did = ANY($1::text[])",
                        [other, "did:web:rt.example"]) == 0
    ok = await _post("signal_provider_register", SIGNALS, _provider(me), k_me)
    assert ok.is_success, ok.text


@pytest.mark.asyncio
async def test_c118_provider_registered_twice_refused(pool, anchors):
    """C118: the same DID registered twice, sequentially and in parallel, keeps one provider row; silence: a first registration succeeds."""
    me, other, k_me, k_other = await _two_agents(pool)
    assert (await _post("signal_provider_register", SIGNALS, _provider(me), k_me)).is_success
    assert (await _post("signal_provider_register", SIGNALS, _provider(me), k_me)).status_code == 409
    rs = await asyncio.gather(*[_post("signal_provider_register", SIGNALS, _provider(other), k_other)
                                for _ in range(4)])
    _one_accepted_rest_conflict(rs)
    for did in (me, other):
        assert await _count(pool, "SELECT count(*) FROM signal_providers WHERE agent_did = $1", did) == 1
