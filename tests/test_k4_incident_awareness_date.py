"""K4-12: POST /compliance/incident reads awareness_date as UTC and refuses a future one.

The Art 73 deadline is awareness_date plus 2, 10 or 15 days, and its status is
computed against the current time in UTC. Until ops KLASSEN-SWEEP-1219 the
route dropped a trailing "Z" and kept any other offset: "+05:00" made the
deadline an aware datetime, and comparing it with the naive current time ended
in a TypeError and a 500. A date in the future was accepted and moved the
deadline out, so a late report read as on track.

DB-free: without a pool the route computes and answers without storing.
"""
import datetime

import pytest
from fastapi.testclient import TestClient

import app.main as m
from app import compliance as C

DID = "did:moltrust:" + "1c1c" * 4


@pytest.fixture
def client(monkeypatch):
    async def owner(request, api_key, did):
        return None

    async def not_revoked(pool, api_key):
        return None

    monkeypatch.setattr(m, "db_pool", None)
    monkeypatch.setattr(m._revocation_guard, "refuse_revoked_key", not_revoked)
    monkeypatch.setattr(m.limiter, "enabled", False)
    monkeypatch.setattr(m, "_require_did_owner_or_admin", owner)
    m.app.dependency_overrides[m.verify_api_key] = lambda: "mt_test_key"
    try:
        yield TestClient(m.app, raise_server_exceptions=False)
    finally:
        m.app.dependency_overrides.pop(m.verify_api_key, None)


def _incident(client, awareness_date):
    return client.post("/compliance/incident", json={
        "did": DID, "category": "death", "severity": "high",
        "awareness_date": awareness_date})


@pytest.mark.parametrize("value", [
    "2026-07-11T05:00:00+05:00",
    "2026-07-10T19:00:00-05:00",
    "2026-07-11T00:00:00Z",
    "2026-07-11T00:00:00+00:00",
    "2026-07-11T00:00:00",          # Schweigeprobe: no offset reads as UTC, as before
])
def test_every_form_of_the_same_instant_gives_the_same_deadline(client, value):
    r = _incident(client, value)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["awareness_date"] == "2026-07-11T00:00:00Z"
    assert body["reporting_deadline"] == "2026-07-21T00:00:00Z"  # Art 73(4): 10 days
    assert body["deadline_status"]["overdue"] is True


def test_a_future_awareness_date_is_refused(client):
    future = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=3)
    r = _incident(client, future.isoformat())
    assert r.status_code == 400, r.text
    assert "future" in r.json()["detail"]


def test_garbage_is_still_400(client):
    r = _incident(client, "yesterday")
    assert r.status_code == 400, r.text


def test_parse_awareness_date_unit():
    now = datetime.datetime(2026, 12, 19, 12, 0, 0)
    got = C.parse_awareness_date("2026-12-19T13:00:00+02:00", now)
    assert got == datetime.datetime(2026, 12, 19, 11, 0, 0) and got.tzinfo is None
    # within the allowed clock skew
    assert C.parse_awareness_date("2026-12-19T12:03:00Z", now).minute == 3
    with pytest.raises(ValueError, match="future"):
        C.parse_awareness_date("2026-12-19T12:10:00Z", now)
    with pytest.raises(ValueError, match="ISO8601"):
        C.parse_awareness_date("not a date", now)
