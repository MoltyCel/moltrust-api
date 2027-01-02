"""An agent does not choose which of its football predictions count.

Herkunft: ops DEFEKT-API-0102, reported by kta1kri on 02.01.2027 (checked
against b9768a10). Standing test for docs/invariants/c-prediction-record-complete.yaml.

- PATCH /sports/predictions/settle/{hash} closed any open prediction of the
  caller. A row closed by hand does not count, so a lost football pick closed
  before the oracle came by was gone from the record.
- One game has several event_ids, so all three outcomes could be committed.

Silence probes: events without an oracle still close by hand, and picks for
different games all count. API-Football is answered in-process; the rows use the
year 1995, so run_settlement_cycle (LIMIT 50, ORDER BY event_start) reaches them
first.
"""
import datetime
import json
import uuid
from pathlib import Path

import httpx
import pytest
import yaml

UTC = datetime.timezone.utc
DAYS = [datetime.date(1995, 5, 1) + datetime.timedelta(days=i) for i in range(6)]


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """Every day has one game, Alpha - Bravo at 15:00 UTC, won by the home side."""
    import app.main as m
    import app.settlement as st

    def handler(request: httpx.Request) -> httpx.Response:
        day = datetime.date.fromisoformat(request.url.params["date"])
        if day.month < 7 and request.url.params["season"] != str(day.year - 1):
            return httpx.Response(200, json={"response": []})  # a spring game belongs to last year's season
        ko = datetime.datetime(day.year, day.month, day.day, 15, tzinfo=UTC)
        return httpx.Response(200, json={"response": [{
            "fixture": {"id": int(day.strftime("%Y%m%d")), "date": ko.isoformat(),
                        "timestamp": int(ko.timestamp()), "status": {"short": "FT"}},
            "teams": {"home": {"name": "Alpha"}, "away": {"name": "Bravo"}},
            "goals": {"home": 1, "away": 0}}]})

    real = httpx.AsyncClient

    def client(*a, **kw):
        if "transport" not in kw:  # the test client brings its own
            kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    monkeypatch.setattr(st, "APIFOOTBALL_KEY", "test-key")
    monkeypatch.setattr(st.httpx, "AsyncClient", client)
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)


@pytest.fixture
async def agent(credit_test_agent):
    from app.main import db_pool
    did, key = await credit_test_agent()
    yield did, key
    async with db_pool.acquire() as conn:
        await conn.execute("DELETE FROM sports_predictions WHERE agent_did = $1", did)
        await conn.execute("DELETE FROM signal_providers WHERE agent_did = $1", did)


async def _pick(did, event_id, outcome="home_win", day=DAYS[0], minute=0):
    """A pick committed at 08:00 with event_start 23:59 of the same day, each ``minute``
    later in the one and earlier in the other: the oracle reaches a later pick first."""
    from app.main import db_pool
    at = datetime.datetime(day.year, day.month, day.day, tzinfo=UTC)
    h = uuid.uuid4().hex + uuid.uuid4().hex
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO sports_predictions (agent_did, event_id, prediction, event_start, commitment_hash, "
            "created_at) VALUES ($1, $2, $3::jsonb, $4, $5, $6)",
            did, event_id, json.dumps({"outcome": outcome}), at + datetime.timedelta(hours=23, minutes=59 - minute),
            h, at + datetime.timedelta(hours=8, minutes=minute))
    return h


def _event(day, league="epl", dashes=False):
    return f"football:{league}:{day.isoformat() if dashes else day.strftime('%Y%m%d')}:alpha-bravo"


async def _close(client, key, h):
    return await client.patch(f"/sports/predictions/settle/{h}", json={"result": "void"},
                              headers={"X-API-Key": key})


async def _record(did):
    """(correct, counted, bonus), the same on the public track record and the leaderboard."""
    from app import signals
    from app.main import db_pool
    from app.settlement import run_settlement_cycle
    from app.swarm.trust_score import compute_prediction_accuracy_bonus
    await run_settlement_cycle(db_pool)
    pid = f"sp_{uuid.uuid4().hex[:8]}"
    async with db_pool.acquire() as conn:
        await conn.execute("INSERT INTO signal_providers (provider_id, agent_did, provider_name) "
                           "VALUES ($1, $2, 'tc-provider')", pid, did)
        track = await signals.get_track_record(conn, did)
        recent = await signals.get_recent_signals(conn, did)
        board = {b["provider_id"]: b["accuracy"]
                 for b in await signals.get_leaderboard(conn, min_settled=1, limit=1000)}
        bonus = await compute_prediction_accuracy_bonus(conn, did)
    assert len(recent) == track["settled"]
    assert board[pid] == track["accuracy"]
    return track["correct"], track["settled"], bonus


async def test_a_lost_football_pick_cannot_be_closed_by_hand(async_client, agent):
    did, key = agent
    lost = [await _pick(did, _event(d), "away_win", d) for d in DAYS[:3]]
    for d in DAYS[3:]:
        await _pick(did, _event(d), "home_win", d)
    for h in lost:
        r = await _close(async_client, key, h)
        assert r.status_code == 409 and "oracle" in r.json()["detail"], r.text
    assert await _record(did) == (3, 6, 0.0)


@pytest.mark.parametrize("event_id", [
    "football:epl:19950501:alpha-bravo", "football:premier-league:1995-05-01:alpha-bravo",
    "soccer:ucl:19950501:alpha-bravo"])
async def test_every_spelling_the_oracle_settles_is_refused(async_client, agent, event_id):
    did, key = agent
    assert (await _close(async_client, key, await _pick(did, event_id))).status_code == 409


@pytest.mark.parametrize("event_id", [
    "polymarket:btc-100k", "basketball:nba:19950501:alpha-bravo", "cricket:world-cup:19950501:alpha-bravo",
    "football:nfl:19950501:alpha-bravo", "football:epl:someday:alpha-bravo", "evt-test-001"])
async def test_silence_an_event_without_an_oracle_closes_by_hand(async_client, agent, event_id):
    from app.settlement import fetch_result
    did, key = agent
    h = await _pick(did, event_id)
    assert await fetch_result(event_id) is None
    assert (await _close(async_client, key, h)).status_code == 200
    assert (await _close(async_client, key, h)).status_code == 409


async def test_one_game_counts_once_and_the_first_pick_decides(agent):
    did, _ = agent
    for i, d in enumerate(DAYS):
        first, second = ("home_win", "draw") if i % 2 else ("draw", "home_win")
        await _pick(did, _event(d, "premier-league", dashes=True), second, d, minute=5)
        await _pick(did, _event(d), first, d)
        await _pick(did, _event(d, "premierleague"), "away_win", d, minute=9)
    assert await _record(did) == (3, 6, 0.0)


async def test_silence_picks_for_different_games_all_count(agent):
    did, _ = agent
    for d in DAYS:
        await _pick(did, _event(d), "home_win", d)
    assert await _record(did) == (6, 6, 10.0)


async def test_silence_two_agents_may_pick_the_same_game(agent, credit_test_agent):
    from app.main import db_pool
    did, _ = agent
    other, _ = await credit_test_agent()
    try:
        for d in DAYS[:3]:
            await _pick(other, _event(d), "home_win", d)
            await _pick(did, _event(d), "home_win", d, minute=5)
        assert await _record(did) == (3, 3, 10.0)
    finally:
        async with db_pool.acquire() as conn:
            await conn.execute("DELETE FROM sports_predictions WHERE agent_did = $1", other)


# ------------------------------------------------------------------ invariant


async def test_invariant_finds_both_ways_and_is_quiet_otherwise(agent, monkeypatch):
    from app import prediction_count
    from app.main import db_pool
    from app.settlement import run_settlement_cycle, settle_prediction
    from scripts import check_prediction_record as script
    did, _ = agent

    async def found():
        async with db_pool.acquire() as conn:
            return set(await script.findings(conn))

    base = await found()
    hand = await _pick(did, "polymarket:btc-100k")
    async with db_pool.acquire() as conn:
        await settle_prediction(conn, hand, {"result": "yes", "source": "manual"})
    await _pick(did, _event(DAYS[1]), day=DAYS[1])
    await _pick(did, _event(DAYS[1], "premier-league"), day=DAYS[1], minute=5)
    await run_settlement_cycle(db_pool)
    assert await found() == base

    closed = await _pick(did, _event(DAYS[2]), day=DAYS[2])
    async with db_pool.acquire() as conn:
        await settle_prediction(conn, closed, {"result": "void", "source": "manual"})
    new = await found() - base
    assert len(new) == 1 and "closed by hand" in new.pop()

    monkeypatch.setattr(prediction_count, "COUNTED_SQL", "(outcome->>'source' = 'api-football')")
    assert any("2 counted picks of one agent" in f for f in await found() - base)


def test_invariant_file_runs_the_script():
    path = Path(__file__).resolve().parent.parent / "docs" / "invariants" / "c-prediction-record-complete.yaml"
    inv = yaml.safe_load(path.read_text())
    assert inv["id"] == path.stem
    assert "scripts/check_prediction_record.py" in inv["abfrage"]["wert"]
