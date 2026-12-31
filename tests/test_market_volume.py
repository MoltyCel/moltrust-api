"""Unusual volume is measured against the market's own past (ops MOLTGUARD-FLAG-KRITERIUM-1230)."""
import datetime as dt
import importlib.util
import json
import logging
import pathlib
import sys

import httpx
import pytest
import yaml

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from agents import market_volume as mv  # noqa: E402

_spec = importlib.util.spec_from_file_location("check_market_volume", _ROOT / "scripts/check_market_volume.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

NOW = dt.datetime(2026, 12, 31, 14, 0, tzinfo=dt.timezone.utc)
TS = NOW.timestamp()


def market(market_id, volume, past, days=400):
    """A market of the Gamma API with `past` shares on each earlier day."""
    return {"id": market_id, "conditionId": "0x" + market_id, "question": f"Market {market_id}?",
            "volume24hr": volume, "volume1wk": volume + sum(past[:6]), "volume": "5000000",
            "liquidityNum": 1, "outcomePrices": '["0.5", "0.5"]', "outcomes": '["Yes", "No"]',
            "startDate": (NOW - dt.timedelta(days=days)).isoformat()}


# One market is always large, one is always small and has a day 40 times its usual one.
LARGE_AS_EVER = ("1", 850_000, [800_000 + 10_000 * (i % 5) for i in range(30)])
SMALL_AND_AWAKE = ("2", 40_000, [900 + 50 * (i % 5) for i in range(30)])
ORDINARY = [(str(i), 9_000 + i, [9_000 + 100 * (d % 7) for d in range(30)]) for i in range(10, 60)]


@pytest.fixture
def moltguard(monkeypatch):
    # agents/moltguard.py opens its log when imported, in the live tree.
    monkeypatch.setattr(logging, "FileHandler", lambda *a, **k: logging.NullHandler())
    from agents import moltguard as module
    return module


def feed(pasts, page_size=1000):
    """The trade feed: one trade in the middle of each past window, newest first, in pages."""
    asked = []

    def answer(request):
        q = dict(request.url.params)
        asked.append(q)
        rows = [{"timestamp": int(TS - (i + 1.5) * mv.DAY), "size": v}
                for i, v in enumerate(pasts[q["condition"]]) if v]
        at = int(q.get("cursor", 0))
        more = at + page_size < len(rows)
        return httpx.Response(200, json={"data": rows[at:at + page_size], "pagination": {
            "has_more": more, "next_cursor": str(at + page_size) if more else None}})
    client = httpx.Client(transport=httpx.MockTransport(answer))
    client.asked = asked
    return client


def scan(moltguard, rows):
    markets = [market(*r) for r in rows]
    client = feed({"0x" + i: past for i, _, past in rows})
    return moltguard.analyze_markets(markets, {}, mv.read_histories(client, markets, TS))


def spikes(result):
    return [a["market"]["id"] for a in result["anomalies"] if any(f["type"] == "volume_spike" for f in a["flags"])]


# ── the scan ──

def test_a_large_market_on_an_ordinary_day_is_not_flagged_and_a_small_one_that_wakes_up_is(moltguard):
    result = scan(moltguard, [LARGE_AS_EVER, SMALL_AND_AWAKE, *ORDINARY])
    assert spikes(result) == ["2"]
    flag, = result["anomalies"][0]["flags"]
    assert flag["median"] == 1000 and flag["history_days"] == 30 and flag["zscore"] > mv.THRESHOLD


def test_an_ordinary_day_is_silent(moltguard):
    result = scan(moltguard, [LARGE_AS_EVER, *ORDINARY])
    assert result["anomalies"] == [] and result["volume_histories_unread"] == 0


def test_the_other_flags_do_not_depend_on_the_history(moltguard):
    m = dict(market("3", 6_000, [0] * 6), volume="7000")
    result = moltguard.analyze_markets([m], {"prices": {"3": [0.25, 0.75]}})
    assert [f["type"] for f in result["anomalies"][0]["flags"]] == ["price_move", "price_move", "low_liquidity_surge"]


# ── one market ──

@pytest.mark.parametrize("volume, past, flagged", [
    (40_000, [1_000] * 30, True),               # the same volume every day: the floor of the spread holds
    (3_000, [1_000] * 30, False),
    (40_000, [1_000, 40_000] * 15, False),      # large days are usual here
    (40_000, [1_000] * 28 + [900_000] * 2, True),   # two old bursts do not hide a new one
    (40_000, [1_000] * 6, False),               # too short a past
    (2_400_000, [0] * 20 + [5_000] * 10, False),    # a match day after days without trades
    (40_000, None, False),
])
def test_a_volume_against_its_past(volume, past, flagged):
    assert bool(mv.spike(volume, past)) is flagged


def test_a_market_is_read_only_when_it_is_far_above_its_week():
    rows = [("1", 29_000, [10_000] * 30), ("2", 30_000, [10_000] * 30)]
    client = feed({"0x" + i: p for i, _, p in rows})
    assert set(mv.read_histories(client, [market(*r) for r in rows], TS)) == {"2"}
    assert mv.above_its_week({"volume24hr": 5, "volume1wk": None}) and not mv.above_its_week({"volume24hr": 0})


@pytest.mark.parametrize("days, windows", [(400, 30), (31, 30), (9, 8), (1, 0), (0, 0)])
def test_only_full_days_before_the_current_one_count(days, windows):
    assert mv.full_days(market("1", 1, [], days), TS) == windows


def test_a_market_without_a_week_of_its_own_gets_no_verdict():
    young = market("1", 40_000, [10] * 6, days=7)
    assert mv.read_histories(feed({}), [young], TS) == {}
    assert mv.full_days({"startDate": None}, TS) is None


# ── the feed ──

def test_the_whole_window_is_read_over_several_pages():
    past = [100.0 + i for i in range(30)]
    client = feed({"0x1": past}, page_size=7)
    assert mv.past_days(client, "0x1", TS, 30) == past
    assert len(client.asked) == 5 and all(q["condition"] == "0x1" for q in client.asked)


def test_reading_stops_behind_the_oldest_window():
    client = feed({"0x1": [1.0] * 300}, page_size=10)
    assert mv.past_days(client, "0x1", TS, 30) == [1.0] * 30
    assert len(client.asked) == 4


def test_a_feed_that_does_not_end_gives_no_history(monkeypatch):
    monkeypatch.setattr(mv, "MAX_PAGES", 2)
    client = feed({"0x1": [1.0] * 30}, page_size=5)
    assert mv.read_histories(client, [market("1", 40_000, [1.0] * 30)], TS) == {"1": None}


@pytest.mark.parametrize("status, body", [(410, {"error": "Data API v1 has been retired"}), (200, {}), (200, [])])
def test_a_feed_that_fails_is_counted_and_flags_nothing(moltguard, status, body):
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status, json=body)))
    m = market(*SMALL_AND_AWAKE)
    histories = mv.read_histories(client, [m], TS)
    result = moltguard.analyze_markets([m], {}, histories)
    assert spikes(result) == [] and result["volume_histories_unread"] == 1


def test_a_busy_feed_is_asked_again(monkeypatch):
    monkeypatch.setattr(mv.time, "sleep", lambda s: None)
    answers = [httpx.Response(429, headers={"Retry-After": "1"}),
               httpx.Response(200, json={"data": [], "pagination": {"next_cursor": None}})]
    client = httpx.Client(transport=httpx.MockTransport(lambda r: answers.pop(0)))
    assert mv.past_days(client, "0x1", TS, 7) == [0.0] * 7


# ── the check behind c-market-volume-own-history ──

GOOD = {"timestamp": NOW.isoformat(), "volume_histories_read": 70, "volume_histories_unread": 2, "anomalies": [
    {"market": {"id": "2"}, "flags": [{"type": "price_move"}, {"type": "volume_spike", "history_days": 30}]}]}


def test_a_scan_that_read_its_histories_is_silent():
    assert check.judge(GOOD, NOW) is None


@pytest.mark.parametrize("change, reason", [
    ({"timestamp": (NOW - dt.timedelta(hours=6)).isoformat()}, "6 hours old"),
    ({"timestamp": None}, "no readable timestamp"),
    ({"volume_histories_read": None}, "does not say"),
    ({"volume_histories_read": 0, "volume_histories_unread": 0}, "asked for no"),
    ({"volume_histories_read": 0}, "2 of 2"),
    ({"volume_histories_unread": 30}, "30 of 100"),
    # what the scan wrote until this change
    ({"anomalies": [{"market": {"id": "1"}, "flags": [{"type": "volume_spike", "mean": 50_428}]}]},
     "without a history"),
])
def test_anything_else_is_a_finding(change, reason):
    assert reason in check.judge(dict(GOOD, **change), NOW)


def test_the_check_reads_the_file(tmp_path, capsys):
    path = tmp_path / "scan.json"
    assert check.main(path, NOW) == 2
    path.write_text(json.dumps(GOOD))
    assert check.main(path, NOW) == 0 and capsys.readouterr().out.endswith("VOLUME JUDGED\n")
    path.write_text(json.dumps(dict(GOOD, volume_histories_unread=300)))
    assert check.main(path, NOW) == 1 and "VOLUME JUDGED" not in capsys.readouterr().out


def test_the_invariant_runs_this_check():
    inv = yaml.safe_load((_ROOT / "docs/invariants/c-market-volume-own-history.yaml").read_text())
    assert "scripts/check_market_volume.py" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "contains", "wert": "VOLUME JUDGED"}
