"""K4-10 / K4-16: a settle result and a delegation flag are checked before they are stored.

PATCH /sports/fantasy/lineups/settle/{hash} stores what the lineup's agent
reports, once, and the fantasy history sums and averages it. rank and
total_entries had no bound, so rank 0, a negative rank, a rank behind the last
entry and a value the integer column cannot hold were all accepted by the model.
POST /delegation/configure read delegation_permitted with truthiness: the string
"false" switched delegation on (ops KLASSEN-SWEEP-1219).

DB-free: the models are asked directly, the route runs against a stand-in pool
that records what would be stored.
"""
import contextlib

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

import app.main as m

DID = "did:moltrust:" + "4c4c" * 4


@pytest.mark.parametrize("result", [
    {"rank": 0}, {"rank": -1}, {"rank": 2**31}, {"total_entries": 0}, {"total_entries": -5},
    {"total_entries": 2**31}, {"rank": 11, "total_entries": 10}, {"actual_score": 1e12},
    {"actual_score": -1e12}, {"prize_usd": 1e15}, {"prize_usd": -1}, {"percentile": 101},
], ids=str)
def test_a_settle_result_out_of_range_is_refused(result):
    with pytest.raises(ValidationError):
        m.FantasySettleRequest(**{"actual_score": 100.0, **result})


@pytest.mark.parametrize("result", [
    {}, {"rank": 1}, {"rank": 10, "total_entries": 10}, {"rank": 3, "total_entries": 250_000},
    {"actual_score": -12.5}, {"prize_usd": 0}, {"prize_usd": 1_000_000}, {"percentile": 0},
], ids=str)
def test_an_ordinary_settle_result_passes(result):
    m.FantasySettleRequest(**{"actual_score": 151.5, **result})


@pytest.fixture
def configure(monkeypatch):
    stored = []

    class Conn:
        async def execute(self, sql, *args):
            stored.append(args)
            return "OK"

    class Pool:
        @contextlib.asynccontextmanager
        async def acquire(self):
            yield Conn()

    async def owner(conn, key):
        return DID

    async def no_refusal(conn, actor, parties=None):
        return None

    monkeypatch.setattr(m, "db_pool", Pool())
    monkeypatch.setattr(m.limiter, "enabled", False)
    monkeypatch.setattr(m, "resolve_did_from_api_key", owner)
    monkeypatch.setattr(m._revocation_guard, "refusal", no_refusal)
    m.app.dependency_overrides[m.verify_api_key] = lambda: "mt_test_key"
    client = TestClient(m.app, raise_server_exceptions=False)

    def call(**over):
        body = {"did": DID, "delegation_permitted": True, "max_depth": 1, "constraint_mode": "none"}
        return client.post("/delegation/configure", json={**body, **over})
    try:
        yield call, stored
    finally:
        m.app.dependency_overrides.pop(m.verify_api_key, None)


@pytest.mark.parametrize("over", [
    {"delegation_permitted": "false"}, {"delegation_permitted": "no"}, {"delegation_permitted": 1},
    {"delegation_permitted": None}, {"delegation_permitted": {}}, {"max_depth": True},
    {"max_depth": "1"}, {"max_depth": 1.0}, {"max_depth": 9},
], ids=str)
def test_a_delegation_value_of_the_wrong_type_is_400_and_not_stored(configure, over):
    call, stored = configure
    r = call(**over)
    assert r.status_code == 400, r.text
    assert stored == []


@pytest.mark.parametrize("permitted", [True, False])
def test_a_boolean_is_stored_as_sent(configure, permitted):
    call, stored = configure
    r = call(delegation_permitted=permitted)
    assert r.status_code == 200, r.text
    assert r.json()["delegation_permitted"] is permitted
    assert [a[1] for a in stored] == [permitted]
