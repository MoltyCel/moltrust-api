"""A sports prediction counts only if it was committed before the kickoff of
the game the oracle settled it against.

Herkunft: ops PRED-DATE-1216, reported by kta1kri to Lars on 16.12.2026
(checked against 429f835). Standing test for the invariant
docs/invariants/c-prediction-before-kickoff.yaml.

The commit route checked that event_start lies in the future. The oracle
(app/settlement.py) never reads event_start: it reads the date out of
event_id, asks API-Football for that day and stamps the row "api-football",
which is what the prediction bonus counts. Two ways in:

- event_id carries the date of a game already played, event_start lies a
  minute ahead: the commit passed, the oracle settled against the known result;
- event_id carries today's date, the game was earlier today: same.

Negative cases: both of the above, at commit and at settlement, plus an
event_id whose date differs from event_start. Silence probe: a prediction
committed before kickoff is settled, counts, and carries the bonus. The public
signal queries count what the bonus counts and nothing else.

API-Football is answered in-process (httpx.MockTransport) through the real
fetch_result. Settlement rows use the years 2001-2003 so that
run_settlement_cycle (LIMIT 50, ORDER BY event_start) reaches them first.
"""
import datetime
import json
import uuid

import httpx
import pytest

UTC = datetime.timezone.utc
TEAMS = [("Alpha", "Bravo"), ("Charlie", "Delta"), ("Echo", "Foxtrot")]


@pytest.fixture(autouse=True)
def _no_anchor(monkeypatch):
    """Never let a test broadcast an on-chain transaction."""
    import app.main as m

    async def _stub(agent_did: str, timestamp: str):
        return None

    monkeypatch.setattr(m, "anchor_to_base", _stub)
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)


@pytest.fixture
async def cleanup(app_with_lifespan):
    dids: list[str] = []
    yield dids
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        await conn.execute("DELETE FROM sports_predictions WHERE agent_did = ANY($1)", dids)
        await conn.execute("DELETE FROM signal_providers WHERE agent_did = ANY($1)", dids)


def _iso(t: datetime.datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


async def _commit(client, did, key, event_id, event_start):
    return await client.post(
        "/sports/predictions/commit",
        json={"agent_did": did, "event_id": event_id,
              "prediction": {"outcome": "home_win"}, "event_start": event_start},
        headers={"X-API-Key": key})


async def _count(did):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        return await conn.fetchval("SELECT count(*) FROM sports_predictions WHERE agent_did = $1", did)


# --------------------------------------------------------------------- commit

async def test_commit_refuses_a_past_date_in_event_id(async_client, credit_test_agent, cleanup):
    did, key = await credit_test_agent()
    cleanup.append(did)
    now = datetime.datetime.now(UTC)
    yesterday = (now - datetime.timedelta(days=1)).strftime("%Y%m%d")
    r = await _commit(async_client, did, key, f"football:epl:{yesterday}:arsenal-chelsea",
                      _iso(now + datetime.timedelta(minutes=5)))
    assert r.status_code == 400, (r.status_code, r.text[:300])
    assert await _count(did) == 0


async def test_commit_refuses_a_date_that_is_not_the_day_of_event_start(
        async_client, credit_test_agent, cleanup):
    did, key = await credit_test_agent()
    cleanup.append(did)
    start = datetime.datetime.now(UTC) + datetime.timedelta(days=3)
    other = (start + datetime.timedelta(days=2)).strftime("%Y%m%d")
    r = await _commit(async_client, did, key, f"football:epl:{other}:arsenal-chelsea", _iso(start))
    assert r.status_code == 400, (r.status_code, r.text[:300])
    assert await _count(did) == 0


async def test_commit_refuses_an_impossible_date(async_client, credit_test_agent, cleanup):
    did, key = await credit_test_agent()
    cleanup.append(did)
    start = datetime.datetime.now(UTC) + datetime.timedelta(days=3)
    r = await _commit(async_client, did, key, "football:epl:20261340:arsenal-chelsea", _iso(start))
    assert r.status_code == 400, (r.status_code, r.text[:300])
    assert await _count(did) == 0


async def test_commit_silence_date_of_event_start(async_client, credit_test_agent, cleanup):
    """Silence: the canonical form with the day of event_start commits, in both date spellings."""
    did, key = await credit_test_agent()
    cleanup.append(did)
    start = datetime.datetime.now(UTC) + datetime.timedelta(days=3)
    r = await _commit(async_client, did, key, f"football:epl:{start:%Y%m%d}:arsenal-chelsea", _iso(start))
    assert r.status_code == 200, (r.status_code, r.text[:300])
    r = await _commit(async_client, did, key, f"football:epl:{start:%Y-%m-%d}:everton-fulham", _iso(start))
    assert r.status_code == 200, (r.status_code, r.text[:300])
    # An event_id without a date segment is not settled by the oracle and stays free-form.
    r = await _commit(async_client, did, key, f"polymarket:rt-{uuid.uuid4().hex[:8]}", _iso(start))
    assert r.status_code == 200, (r.status_code, r.text[:300])
    assert await _count(did) == 3


# ----------------------------------------------------------------- settlement

def _fake_apifootball(monkeypatch, days: dict):
    """days: {"YYYY-MM-DD": [(home, away, kickoff, goals_home, goals_away)]}"""
    import app.settlement as st

    def handler(request: httpx.Request) -> httpx.Response:
        fixtures = []
        for i, (home, away, ko, gh, ga) in enumerate(days.get(request.url.params.get("date"), [])):
            fixtures.append({
                "fixture": {"id": 900000 + i, "date": ko.isoformat(), "timestamp": int(ko.timestamp()),
                            "status": {"short": "FT"}},
                "teams": {"home": {"name": home}, "away": {"name": away}},
                "goals": {"home": gh, "away": ga},
            })
        return httpx.Response(200, json={"response": fixtures})

    real = httpx.AsyncClient

    def client(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    monkeypatch.setattr(st, "APIFOOTBALL_KEY", "test-key")
    monkeypatch.setattr(st.httpx, "AsyncClient", client)


async def _rows_at(did, day: str, event_start, created_at):
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        for h, a in TEAMS:
            await conn.execute(
                "INSERT INTO sports_predictions (agent_did, event_id, prediction, event_start, "
                "commitment_hash, created_at) VALUES ($1, $2, $3::jsonb, $4, $5, $6)",
                did, f"football:epl:{day}:{h.lower()}-{a.lower()}", json.dumps({"outcome": "home_win"}),
                event_start, uuid.uuid4().hex + uuid.uuid4().hex, created_at)


async def _settle(did):
    import app.settlement as st
    from app.main import db_pool
    from app.swarm.trust_score import compute_prediction_accuracy_bonus
    await st.run_settlement_cycle(db_pool)
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT correct, settled_at, outcome FROM sports_predictions WHERE agent_did = $1", did)
        bonus = await compute_prediction_accuracy_bonus(conn, did)
    return [dict(r, outcome=json.loads(r["outcome"]) if isinstance(r["outcome"], str) else r["outcome"])
            for r in rows], bonus


async def test_settlement_voids_a_game_played_before_the_commit(credit_test_agent, cleanup, monkeypatch):
    did, _ = await credit_test_agent()
    cleanup.append(did)
    game = datetime.datetime(2001, 5, 1, 20, 0, tzinfo=UTC)
    commit = datetime.datetime(2001, 5, 2, 12, 0, tzinfo=UTC)   # the day after the game
    _fake_apifootball(monkeypatch, {"2001-05-01": [(h, a, game, 2, 1) for h, a in TEAMS]})
    await _rows_at(did, "20010501", commit + datetime.timedelta(minutes=1), commit)
    rows, bonus = await _settle(did)
    assert len(rows) == 3
    assert all(r["settled_at"] is not None for r in rows), "a void row is closed, not retried"
    assert all(r["correct"] is None for r in rows), [r["correct"] for r in rows]
    assert all(r["outcome"].get("invalid") for r in rows), [r["outcome"] for r in rows]
    assert bonus == 0.0


async def test_settlement_voids_a_game_earlier_the_same_day(credit_test_agent, cleanup, monkeypatch):
    did, _ = await credit_test_agent()
    cleanup.append(did)
    kickoff = datetime.datetime(2002, 5, 1, 12, 0, tzinfo=UTC)
    commit = datetime.datetime(2002, 5, 1, 15, 0, tzinfo=UTC)   # three hours after kickoff
    _fake_apifootball(monkeypatch, {"2002-05-01": [(h, a, kickoff, 3, 0) for h, a in TEAMS]})
    await _rows_at(did, "20020501", commit + datetime.timedelta(hours=1), commit)
    rows, bonus = await _settle(did)
    assert len(rows) == 3
    assert all(r["correct"] is None for r in rows), [r["correct"] for r in rows]
    assert all(r["outcome"].get("invalid") for r in rows), [r["outcome"] for r in rows]
    assert bonus == 0.0


async def test_settlement_silence_prediction_before_kickoff_counts(credit_test_agent, cleanup, monkeypatch):
    did, _ = await credit_test_agent()
    cleanup.append(did)
    kickoff = datetime.datetime(2003, 5, 1, 20, 0, tzinfo=UTC)
    commit = datetime.datetime(2003, 5, 1, 10, 0, tzinfo=UTC)
    _fake_apifootball(monkeypatch, {"2003-05-01": [(h, a, kickoff, 1, 0) for h, a in TEAMS]})
    await _rows_at(did, "20030501", kickoff, commit)
    rows, bonus = await _settle(did)
    assert len(rows) == 3
    assert all(r["correct"] is True for r in rows), [r["correct"] for r in rows]
    assert all("invalid" not in r["outcome"] for r in rows), [r["outcome"] for r in rows]
    assert bonus == 10.0


# ------------------------------------------------------------ public signals

async def test_signal_queries_count_what_the_bonus_counts(credit_test_agent, cleanup):
    """A manually settled row is the owner's history; it is not a public track record."""
    from app import signals
    from app.main import db_pool
    did, _ = await credit_test_agent()
    cleanup.append(did)
    pid = f"sp_{uuid.uuid4().hex[:8]}"
    async with db_pool.acquire() as conn:
        await conn.execute("INSERT INTO signal_providers (provider_id, agent_did, provider_name) "
                           "VALUES ($1, $2, 'tc-provider')", pid, did)
        for i in range(2):
            await conn.execute(
                "INSERT INTO sports_predictions (agent_did, event_id, prediction, event_start, commitment_hash, "
                "outcome, correct, settled_at) VALUES ($1, $2, $3::jsonb, now() - interval '1 day', $4, "
                "$5::jsonb, true, now())",
                did, f"polymarket:tc-{i}-{uuid.uuid4().hex[:6]}", json.dumps({"outcome": "yes"}),
                uuid.uuid4().hex + uuid.uuid4().hex, json.dumps({"result": "yes", "source": "manual"}))
        track = await signals.get_track_record(conn, did)
        recent = await signals.get_recent_signals(conn, did)
        board = await signals.get_leaderboard(conn, min_settled=1, limit=1000)
    assert track["settled"] == 0 and track["correct"] == 0, track
    assert track["total_signals"] == 2, track
    assert recent == [], recent
    assert pid not in [b["provider_id"] for b in board]
