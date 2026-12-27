"""The measure for flags tells a prediction from a random pick (ops FIX-TREFFERQUOTE-MASS-1224).

tests/fixtures/polymarket/unflagged_readings.json holds markets MoltGuard never
flagged: price at a moment between April and November 2026, and how each ended.
Collected on 27.12.2026 with `scripts/flag_advantage.py collect` from the public
Polymarket APIs. A row is [moment, market id, price, final price].
"""
from __future__ import annotations

import json
import os
import pathlib
import random
import statistics

import psycopg2
import pytest
import yaml

from agents import outcome_tracker as ot
from scripts import flag_advantage as fa

ROOT = pathlib.Path(__file__).resolve().parent.parent
UNFLAGGED = [fa.Reading(*r) for r in json.loads(
    (ROOT / "tests/fixtures/polymarket/unflagged_readings.json").read_text(encoding="utf-8"))]
INVARIANT = yaml.safe_load(
    (ROOT / "docs/invariants/c-flag-outcomes-without-verdict.yaml").read_text(encoding="utf-8"))


def picked(rng: random.Random) -> tuple[list, list]:
    """Random markets taken for flagged ones, and the rest."""
    at: dict[str, list] = {}
    for r in UNFLAGGED:
        at.setdefault(r.moment, []).append(r)
    chosen = {rng.choice(rows) for rows in at.values()}
    return sorted(chosen), [r for r in UNFLAGGED if r not in chosen]


def old_formula_confirms(price: float, final: float) -> bool:
    """calculate_verdict as it stood in agents/outcome_tracker.py until 26.12.2026."""
    threshold = 0.30 if price < 0.10 else 0.20 if price < 0.30 else 0.15 if price < 0.70 else 0.10
    return abs((final - price) / price) >= threshold


def test_randomly_picked_markets_have_no_advantage():
    """By construction 1 random pick in 40 seems to predict."""
    results = [fa.advantage(*picked(random.Random(seed)), seed=seed) for seed in range(100)]
    assert min(r["compared"] for r in results) >= 60
    assert abs(statistics.fmean(r["advantage"] for r in results)) < 0.005
    assert sum(r["predicts"] for r in results) <= 6


def test_the_old_formula_confirmed_markets_nobody_flagged():
    """The defect: the same random markets, judged as the flags were until December."""
    chosen, _ = picked(random.Random(0))
    below = [r for r in chosen if r.price <= 0.9]
    assert sum(old_formula_confirms(r.price, r.final) for r in below) / len(below) > 0.95
    assert sum(old_formula_confirms(r.price, 1 - r.final) for r in below) / len(below) > 0.95


def test_markets_that_break_their_price_are_told_from_chance():
    """Flags that do predict: a third of the picks end on the less likely side."""
    rng = random.Random(1)
    chosen, others = picked(rng)
    chosen = [r._replace(final=float(r.price < 0.5)) if rng.random() < 1 / 3 else r for r in chosen]
    assert fa.advantage(chosen, others)["predicts"]


def test_markets_that_follow_their_price_too_well_predict_nothing():
    """Far from chance, on the other side: every pick ends as its price said."""
    chosen, others = picked(random.Random(1))
    result = fa.advantage([r._replace(final=float(r.price > 0.5)) for r in chosen], others)
    assert result["advantage"] < result["chance"][0]
    assert result["predicts"] is False


def test_a_market_is_compared_with_one_at_the_opposite_price():
    flag = [fa.Reading("t", "f", 0.95, 0.0)]
    assert fa.advantage(flag, others_at(0.05))["compared"] == 1
    assert fa.surprise(flag[0]) == pytest.approx(fa.surprise(fa.Reading("t", "f", 0.05, 1.0)))


def test_the_surprise_is_zero_on_average_when_the_price_is_right():
    for price in (0.001, 0.05, 0.3, 0.5, 0.8, 0.99):
        yes = fa.surprise(fa.Reading("t", "m", price, 1.0))
        no = fa.surprise(fa.Reading("t", "m", price, 0.0))
        assert price * yes + (1 - price) * no == pytest.approx(0)


def others_at(price: float, n: int = fa.MIN_OTHERS, moment: str = "t") -> list:
    return [fa.Reading(moment, f"o{i}", price, 0.0) for i in range(n)]


def test_a_flag_without_company_at_its_price_is_not_compared():
    flag = [fa.Reading("t", "f", 0.30, 1.0)]
    assert fa.advantage(flag, others_at(0.30))["compared"] == 1
    for others in (others_at(0.30, n=fa.MIN_OTHERS - 1), others_at(0.40), others_at(0.30, moment="u")):
        result = fa.advantage(flag, others)
        assert (result["markets"], result["compared"], result["advantage"]) == (1, 0, None)
        assert result["predicts"] is None


def test_a_market_flagged_ten_times_counts_once_at_its_first_flag():
    flags = [fa.Reading(f"t{i}", "f", 0.30, 1.0) for i in range(10)]
    others = [o for i in range(10) for o in others_at(0.30, moment=f"t{i}")]
    result = fa.advantage(flags[::-1], others)
    assert (result["markets"], result["compared"]) == (1, 1)


# ── docs/invariants/c-flag-outcomes-without-verdict.yaml ────────────────────

@pytest.fixture
def cur():
    try:
        conn = psycopg2.connect(host=os.environ.get("DB_HOST", "localhost"), user="moltstack",
                                dbname=os.environ.get("DB_NAME", "moltstack_sandbox"),
                                connect_timeout=5)
    except psycopg2.OperationalError:
        pytest.skip("no Postgres reachable")
    with conn.cursor() as cursor:
        cursor.execute("SET search_path = pg_temp")
        cursor.execute((ROOT / "migrations/add_outcome_tracker.sql").read_text(encoding="utf-8"))
        cursor.execute("INSERT INTO flag_records (flag_id, market_id) VALUES ('a', '1'), ('b', '2')")
        yield cursor
    conn.close()


def counted(cur) -> int:
    cur.execute(INVARIANT["abfrage"]["wert"])
    return cur.fetchone()[0]


def test_the_invariant_is_silent_about_what_the_tracker_writes(cur):
    settlement = {"resolved_at": "2026-04-11T00:28:39Z", "outcome": "Yes", "price": 1.0}
    ot.settle_flag(cur.connection, cur, "a", settlement)
    assert counted(cur) == INVARIANT["erwartung"]["wert"] == 0


@pytest.mark.parametrize("column, value", [
    ("verdict", "CONFIRMED"), ("flag_score_contribution", 0), ("price_movement_pct", 12.5)])
def test_the_invariant_reports_a_verdict(cur, column, value):
    cur.execute(f"INSERT INTO outcome_records (flag_id, {column}) VALUES ('b', %s)", (value,))
    assert counted(cur) == 1
