"""Attack tests for the agent watch run behind POST /caep/subscriptions
(claim C131), app/agent_watch.py run_once.

The run is called directly, unchanged, against the lab database. Two seams the
module offers are used: score_fn (the trust-score source, made to fail for one
DID) and store_factory, narrowed to the DIDs of this test so rows left by other
tests are neither read nor delivered to. The heartbeat goes to a file under
tmp_path.
"""
import asyncio
import datetime as dt
import json

import asyncpg
import pytest

from app import agent_watch as aw
from tests.redteam import factory


def _narrow(dids):
    class S(aw.Store):
        async def watched_dids(self):
            return [d for d in await super().watched_dids() if d in dids]

        async def webhook_subscriptions(self):
            return [s for s in await super().webhook_subscriptions() if s["did"] in dids]
    return S


async def _rows(pool, did):
    async with pool.acquire() as conn:
        state = await conn.fetch("SELECT kind, subject, value::text AS v, observed_at "
                                 "FROM agent_watch_state WHERE did = $1 ORDER BY kind, subject", did)
        changes = await conn.fetchval("SELECT count(*) FROM agent_watch_changes WHERE did = $1", did)
    return [tuple(r) for r in state], changes


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [OSError("score backend down"), asyncio.TimeoutError(),
                                     asyncpg.PostgresConnectionError("db gone")])
async def test_c131_unreadable_did_is_skipped_and_run_degraded(pool, tmp_path, failure):
    """C131: when the score lookup for one watched DID fails during a run, that DID gets no change row and no new observed_at, and the run and its heartbeat say degraded with the number of skipped DIDs; silence: in the same run a readable DID whose score moved gets its change recorded, and a run where every DID reads says ok."""
    async with pool.acquire() as conn:
        bad = await factory.agent(conn)
        good = await factory.agent(conn)
        for d in (bad, good):
            await aw.create(conn, d, None, list(aw.KINDS))
    dids = {bad, good}
    store = _narrow(dids)
    hb = tmp_path / "hb.json"
    scores = {bad: 40.0, good: 40.0}

    async def score_fn(did, conn):
        return {"score": scores[did]}

    t0 = dt.datetime.now(dt.timezone.utc)
    r0 = await aw.run_once(pool, t0, store_factory=store, score_fn=score_fn, heartbeat=hb)
    assert r0.status == "ok" and r0.baselines == 2
    before_bad = await _rows(pool, bad)

    scores[good] = 70.0
    scores[bad] = 70.0

    async def failing(did, conn):
        if did == bad:
            raise failure
        return await score_fn(did, conn)

    t1 = t0 + dt.timedelta(minutes=10)
    r1 = await aw.run_once(pool, t1, store_factory=store, score_fn=failing, heartbeat=hb)
    assert r1.status == "degraded"
    assert [d for d, _ in r1.skipped] == [bad]
    assert r1.observed == 1 and r1.changes >= 1
    assert await _rows(pool, bad) == before_bad
    doc = json.loads(hb.read_text())
    assert doc["status"] == "degraded"
    assert "source unavailable for 1 DIDs" in doc["detail"]
    _state, good_changes = await _rows(pool, good)
    assert good_changes >= 1

    t2 = t1 + dt.timedelta(minutes=10)
    r2 = await aw.run_once(pool, t2, store_factory=store, score_fn=score_fn, heartbeat=hb)
    assert r2.status == "ok" and not r2.skipped
    assert json.loads(hb.read_text())["status"] == "ok"
    _s, bad_changes = await _rows(pool, bad)
    assert bad_changes >= 1
