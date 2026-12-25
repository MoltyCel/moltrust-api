"""The outcome tracker closes flags on settled markets (ops DEFEKT-OUTCOME-TRACKER-1223).

From April to December 2026 it ran every six hours and closed none of 711 flags.
The market answers under tests/fixtures/polymarket/ are the unedited bodies of
GET https://gamma-api.polymarket.com/markets/{id}, recorded on 23.12.2026:

    1706788  settled, "Yes"
    3720883  settled, "Arizona Diamondbacks", last trade 0.867 on the loser
    6886462  settled 50-50
    559698   still open
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
from decimal import Decimal

import psycopg2
import pytest
import requests

from agents import outcome_tracker as ot

ROOT = pathlib.Path(__file__).resolve().parent.parent
RECORDED = ROOT / "tests" / "fixtures" / "polymarket"


def recorded(market_id: str) -> dict:
    return json.loads((RECORDED / f"market_{market_id}.json").read_text(encoding="utf-8"))


class _Answer:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


@pytest.fixture
def polymarket(monkeypatch):
    """Answers like the live API: a slug in the path gets 422, an unknown id 404."""
    state = {"asked": [], "changed": {}}

    def get(url, timeout=None, **_):
        key = url.rsplit("/markets/", 1)[1]
        state["asked"].append(key)
        if not key.isdigit():
            return _Answer(422, {"type": "validation error", "error": "id is invalid"})
        if key in state["changed"]:
            change = state["changed"][key]
            if isinstance(change, Exception):
                raise change
            return _Answer(200, change)
        if not (RECORDED / f"market_{key}.json").exists():
            return _Answer(404, {"type": "not found error", "error": "id not found"})
        return _Answer(200, recorded(key))

    monkeypatch.setattr(ot.requests, "get", get)
    return state


class _KeepOpen:
    """The tracker closes its connection; the temp tables have to outlive that."""

    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def close(self):
        pass


class _Flags:
    def __init__(self, conn):
        self.conn = conn

    def add(self, flag_id, market_id, price, slug=None):
        with self.conn.cursor() as cur:
            cur.execute("INSERT INTO flag_records (flag_id, market_id, polymarket_slug, price_at_flag) "
                        "VALUES (%s, %s, %s, %s)", (flag_id, market_id, slug, price))
        self.conn.commit()

    def rows(self, sql):
        with self.conn.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall()

    def status(self):
        return dict(self.rows("SELECT flag_id, status FROM flag_records"))

    def outcomes(self):
        return self.rows("SELECT flag_id, settlement_outcome, price_at_settlement, verdict, settled_at "
                         "FROM outcome_records ORDER BY flag_id")


@pytest.fixture
def flags(monkeypatch, tmp_path):
    """The two tables as migrations/add_outcome_tracker.sql made them in production."""
    try:
        conn = psycopg2.connect(host=os.environ.get("DB_HOST", "localhost"), user="moltstack",
                                dbname=os.environ.get("DB_NAME", "moltstack_sandbox"),
                                connect_timeout=5)
    except psycopg2.OperationalError:
        pytest.skip("no Postgres reachable")
    with conn.cursor() as cur:
        cur.execute("SET search_path = pg_temp")
        cur.execute((ROOT / "migrations" / "add_outcome_tracker.sql").read_text(encoding="utf-8"))
    conn.commit()
    monkeypatch.setattr(ot.psycopg2, "connect", lambda *a, **k: _KeepOpen(conn))
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "moltstack" / "data").mkdir(parents=True)
    yield _Flags(conn)
    conn.close()


@pytest.fixture
def released(monkeypatch):
    monkeypatch.setattr(ot, "OUTCOMES_RELEASED_ON", "2026-12-24", raising=False)


# ── the three defects, one by one ───────────────────────────────────────────

def test_a_market_polymarket_closed_is_settled(polymarket):
    """The answer carries closedTime; resolutionTime is in no answer."""
    assert "resolutionTime" not in recorded("1706788")
    settlement = ot.get_polymarket_settlement("1706788")
    assert settlement and settlement["settled"]


def test_the_outcome_is_the_winner_and_not_the_question(polymarket):
    """Asked with the field the old code waited for, so that only the outcome is judged."""
    polymarket["changed"]["1706788"] = recorded("1706788") | {"resolutionTime": "2026-04-11T00:28:39Z"}
    assert ot.get_polymarket_settlement("1706788")["outcome"] == "Yes"


def test_the_market_is_asked_by_id_when_a_slug_is_stored(polymarket, flags, released):
    flags.add("f1", "1706788", "0.0500", slug="us-x-iran-ceasefire-by-april-7")
    ot.check_pending_flags()
    assert polymarket["asked"] == ["1706788"]


def test_the_question_never_fitted_the_column(flags):
    """What the old line 51 would have hit next: the production column holds ten characters."""
    flags.add("a", "1706788", "0.0500")
    with pytest.raises(psycopg2.errors.StringDataRightTruncation):
        flags.rows("INSERT INTO outcome_records (flag_id, settlement_outcome) "
                   f"VALUES ('a', '{recorded('1706788')['question']}') RETURNING flag_id")
    flags.conn.rollback()


# ── a run against the database ──────────────────────────────────────────────

def test_a_run_settles_the_flags_on_closed_markets_only(polymarket, flags, released):
    flags.add("a-yes", "1706788", "0.0500", slug="us-x-iran-ceasefire-by-april-7")
    flags.add("b-name", "3720883", "0.9500")
    flags.add("c-split", "6886462", "0.5000")
    flags.add("d-open", "559698", "0.0400")
    ot.check_pending_flags()
    assert flags.status() == {"a-yes": "settled", "b-name": "settled",
                              "c-split": "settled", "d-open": "pending"}
    assert [(f, o, float(p), v) for f, o, p, v, _ in flags.outcomes()] == [
        ("a-yes", "Yes", 1.0, "CONFIRMED"),
        ("b-name", "Arizona Diamondbacks", 0.0, "CONFIRMED"),
        ("c-split", "50-50", 0.5, "INCORRECT"),
    ]
    assert ot.get_track_record()["total_flags"] == 3


def test_settled_at_is_when_the_market_closed(polymarket, flags, released):
    """The backfill must not date an April market to the day of the backfill."""
    flags.add("a", "1706788", "0.0500")
    ot.check_pending_flags()
    assert flags.outcomes()[0][4] == dt.datetime(2026, 4, 11, 0, 28, 39, tzinfo=dt.timezone.utc)


def test_two_flags_on_one_market_ask_once(polymarket, flags, released):
    flags.add("a", "1706788", "0.0500")
    flags.add("b", "1706788", "0.6000")
    ot.check_pending_flags()
    assert polymarket["asked"] == ["1706788"]
    assert flags.status() == {"a": "settled", "b": "settled"}


def test_a_flag_without_a_price_gets_no_verdict(polymarket, flags, released):
    """The old code took 0.5 for a missing price and judged against it."""
    flags.add("a", "1706788", None)
    ot.check_pending_flags()
    assert flags.status() == {"a": "unscored"}
    assert flags.outcomes() == []


def test_a_market_id_that_is_no_number_is_never_requested(polymarket, flags, released):
    flags.add("a", "../events/1", "0.5")
    ot.check_pending_flags()
    assert polymarket["asked"] == []
    assert flags.status() == {"a": "pending"}


@pytest.mark.parametrize("broken", [
    requests.ConnectionError("down"),
    {k: v for k, v in recorded("1706788").items() if k != "outcomePrices"},
    recorded("1706788") | {"closedTime": "soon"},
])
def test_an_answer_that_cannot_be_read_settles_nothing_and_stops_nothing(
        polymarket, flags, released, broken):
    polymarket["changed"]["1706788"] = broken
    flags.add("a", "1706788", "0.0500")
    flags.add("b", "3720883", "0.9500")
    assert ot.check_pending_flags()["unreadable"] == 1
    assert flags.status() == {"a": "pending", "b": "settled"}


def test_a_closed_market_without_a_final_price_stays_open(polymarket):
    polymarket["changed"]["1706788"] = recorded("1706788") | {"outcomePrices": '["0.97", "0.03"]'}
    assert ot.get_polymarket_settlement("1706788") is None


def test_no_follow_up_is_queued_for_an_old_market(polymarket, flags, released, tmp_path):
    flags.add("old", "1706788", "0.0500")
    fresh = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3)
    polymarket["changed"]["3720883"] = recorded("3720883") | {"closedTime": fresh.isoformat(sep=" ")}
    flags.add("new", "3720883", "0.9500")
    ot.check_pending_flags()
    queue = (tmp_path / "moltstack" / "data" / "herald_outcome_queue.json").read_text().splitlines()
    assert [json.loads(line)["flag_id"] for line in queue] == ["new"]


# ── nothing is written before the release ───────────────────────────────────

def test_the_first_run_after_the_deploy_writes_nothing():
    """Hundreds of outcomes and a public hit rate wait for Lars. Setting the date is his go."""
    assert ot.OUTCOMES_RELEASED_ON is None


def test_a_held_run_counts_and_writes_nothing(polymarket, flags, capsys, tmp_path):
    flags.add("a", "1706788", "0.0500")
    flags.add("b", "3720883", None)
    ot.check_pending_flags()
    assert flags.status() == {"a": "pending", "b": "pending"}
    assert flags.outcomes() == []
    assert not (tmp_path / "moltstack" / "data" / "herald_outcome_queue.json").exists()
    out = capsys.readouterr().out
    assert "HELD" in out and "'CONFIRMED': 1" in out and "'unscored': 1" in out


def test_the_score_of_the_preview_is_the_score_of_the_record(polymarket, flags, released):
    flags.add("a", "1706788", "0.0500")
    flags.add("b", "6886462", "0.5000")
    result = ot.check_pending_flags()
    assert ot.flag_score(result["verdicts"]) == ot.get_track_record()["flag_score"] == 0.5


def test_verdict_thresholds_are_unchanged():
    assert ot.calculate_verdict(-1.0, Decimal("0.04")) == ("CONFIRMED", 1.0)
    assert ot.calculate_verdict(0.08, 0.92) == ("PARTIAL", 0.5)
    assert ot.calculate_verdict(0.02, 0.98) == ("INCONCLUSIVE", 0.25)
    assert ot.calculate_verdict(0.001, 0.999) == ("INCORRECT", 0.0)
