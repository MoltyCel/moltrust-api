"""30-day comparison (ops ADOPT-7-MEASURE): windows, page, no 0 for a missing figure.

No database: the cursor is a stand-in that answers per query key.
"""
import datetime
import json
import os
import pathlib
import re
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import adopt_compare as ac  # noqa: E402
from app.own_addresses import OWN_ADDRESSES  # noqa: E402


def test_windows_are_two_adjacent_30_day_spans():
    w = ac.windows(datetime.date(2027, 1, 8))
    assert w["after"] == (datetime.date(2026, 12, 9), datetime.date(2027, 1, 7))
    assert w["before"] == (datetime.date(2026, 11, 9), datetime.date(2026, 12, 8))
    for a, b in w.values():
        assert (b - a).days == 29


class _Conn:
    def rollback(self):
        pass


class _Cur:
    def __init__(self, answers):
        self.answers = answers
        self.connection = _Conn()
        self._v = None

    def execute(self, sql, params):
        key = next(k for k, (_l, q) in ac.QUERIES.items() if q == sql)
        v = self.answers.get(key, 0)
        if isinstance(v, Exception):
            raise v
        self._v = v

    def fetchone(self):
        return (self._v,)


def test_failed_query_is_unreadable_not_zero(monkeypatch):
    psycopg2 = pytest.importorskip("psycopg2")
    monkeypatch.setattr(ac, "_discovery", lambda: (["self"], ["/llms.txt"]))
    cur = _Cur({"foreign_payers": psycopg2.Error("relation missing"),
                "gate_priced": 4518, "gate_discounted": 0})
    out = ac.measure(cur, datetime.date(2026, 12, 9), datetime.date(2027, 1, 7))
    assert out["foreign_payers"].startswith("nicht lesbar")
    assert out["gate_rate"] == "0 von 4518 = 0.0 %"
    text = ac.page(datetime.date(2027, 1, 8), {"before": out, "after": out}, "now", "abc")
    assert "| Fremde Zahler | nicht lesbar" in text
    # no delta is computed from an unreadable figure
    line = next(x for x in text.splitlines() if x.startswith("| Fremde Zahler"))
    assert line.endswith("| – |")


def test_no_priced_request_is_said_not_divided(monkeypatch):
    pytest.importorskip("psycopg2")
    monkeypatch.setattr(ac, "_discovery", lambda: (["self"], ["/llms.txt"]))
    out = ac.measure(_Cur({"gate_priced": 0, "gate_discounted": 0}),
                     datetime.date(2026, 12, 9), datetime.date(2027, 1, 7))
    assert out["gate_rate"] == "0 von 0 (keine bepreiste Anfrage)"


def test_page_lists_every_figure_of_the_analysis(monkeypatch):
    pytest.importorskip("psycopg2")
    monkeypatch.setattr(ac, "_discovery", lambda: (["self"], ["/llms.txt"]))
    out = ac.measure(_Cur({"activated_keys": 77, "keys_7_days": 2, "gate_priced": 10,
                           "gate_discounted": 1}),
                     datetime.date(2026, 12, 9), datetime.date(2027, 1, 7))
    text = ac.page(datetime.date(2027, 1, 8), {"before": out, "after": out}, "now", "abc")
    for label in ("Aktivierte Schlüssel", "mindestens 7 aktiven Tagen", "Abos", "Gratisaufrufe",
                  "Fremde Zahler", "Gate-Rabattquote", "Discovery-404"):
        assert label in text
    assert "| Aktivierte Schlüssel | 77 | 77 | +0 |" in text


# --- FIX-ADOPT-EIGENE-1224: our own wallets are not foreign payers --------------

LARS_WALLET = "0x825c87f39ec42cfd717a1ed47764ad2a2c7d56a6"  # tops up our test wallet
STRANGER = "0x" + "a1" * 20
NAMESAKE = "0xd8f5" + "b2" * 18  # a stranger who shares four digits with our test wallet


@pytest.fixture
def payments(monkeypatch):
    """pay(sender, usdc), then foreign() -> (payers, payments, usdc) from measure().

    payment_events is a temporary table that shadows the real one for this
    connection; the other tables of measure() are read as they are.
    """
    psycopg2 = pytest.importorskip("psycopg2")
    try:
        conn = psycopg2.connect(host=os.environ.get("DB_HOST", "localhost"), user="moltstack",
                                dbname=os.environ.get("DB_NAME", "moltstack_sandbox"),
                                connect_timeout=5)
    except psycopg2.OperationalError:
        pytest.skip("no Postgres reachable")
    # measure() rolls back after a query that fails; the table has to survive that.
    conn.autocommit = True
    monkeypatch.setattr(ac, "_discovery", lambda: (["self"], ["/llms.txt"]))
    cur = conn.cursor()
    cur.execute("CREATE TEMP TABLE payment_events (from_address text, amount_usdc numeric(18,6), "
                "received_at timestamp)")

    def pay(sender, usdc):
        cur.execute("INSERT INTO payment_events VALUES (%s, %s, '2026-12-20 12:00')", (sender, usdc))

    def foreign():
        out = ac.measure(cur, datetime.date(2026, 12, 9), datetime.date(2027, 1, 7))
        return out["foreign_payers"], out["foreign_payments"], out["foreign_usdc"]
    yield pay, foreign
    conn.close()


def test_a_payment_from_lars_wallet_is_not_foreign(payments):
    pay, foreign = payments
    pay(LARS_WALLET, "5")
    assert foreign() == (0, 0, 0.0)
    pay(STRANGER, "0.01")
    assert foreign() == (1, 1, 0.01)


def test_no_own_address_is_a_foreign_payer(payments):
    pay, foreign = payments
    for addr in OWN_ADDRESSES:
        pay(addr, "1")
        pay("0x" + addr[2:].upper(), "1")  # payment_events holds checksummed spellings too
    assert foreign() == (0, 0, 0.0)


def test_every_payment_of_a_stranger_counts(payments):
    """Silence probe: excluding ours takes nothing from anyone else."""
    pay, foreign = payments
    pay(STRANGER, "0.01")
    pay(STRANGER, "0.02")
    pay(NAMESAKE, "0.40")
    assert foreign() == (2, 3, 0.43)


def test_scheduled_skips_on_any_other_day(capsys):
    assert ac.main(["--scheduled", "1999-01-01"]) == 0
    assert "skipped" in capsys.readouterr().out


def test_cron_line_matches_the_script():
    snap = (ROOT / "ops" / "crontab.txt").read_text()
    line = next(x for x in snap.splitlines() if "adopt_compare.py" in x and not x.startswith("#"))
    assert line.startswith("0 6 8 1 * ")
    assert "--scheduled 2027-01-08" in line


# --- ADOPT-TAKT-1216: every 28 days -------------------------------------------

def test_takt_days_are_16_12_plus_multiples_of_28():
    D = datetime.date
    for d in (D(2026, 12, 16), D(2027, 1, 13), D(2027, 2, 10), D(2027, 3, 10)):
        assert ac.takt_day(d), d
    for d in (D(2026, 12, 15), D(2026, 12, 17), D(2027, 1, 8), D(2027, 1, 12), D(2027, 1, 14),
              D(2026, 11, 18)):
        assert not ac.takt_day(d), d
    assert ac.next_takt_day(D(2026, 12, 17)) == D(2027, 1, 13)
    assert ac.next_takt_day(D(2027, 1, 13)) == D(2027, 1, 13)
    assert ac.trailing(D(2026, 12, 16)) == (D(2026, 11, 16), D(2026, 12, 15))


def test_takt_is_silent_on_other_days_and_says_why(tmp_path, monkeypatch):
    """Silence probe: no database, no page, a heartbeat with the declared reason."""
    hb = tmp_path / "hb.json"
    monkeypatch.setattr(ac, "HEARTBEAT", str(hb))
    monkeypatch.setattr(ac, "OUT_DIR", str(tmp_path / "out"))

    def no_db(*a, **k):
        raise AssertionError("database touched on a quiet day")
    monkeypatch.setattr(ac, "measure", no_db)
    assert ac.run_takt(datetime.date(2027, 1, 12), write=True) == 0
    beat = json.loads(hb.read_text())
    assert beat["status"] == "skipped"
    assert beat["detail"] == "no takt day, next 2027-01-13"
    assert not (tmp_path / "out").exists()
    import yaml
    reg = yaml.safe_load((ROOT / "config" / "expectations.yaml").read_text())
    spec = next(p for p in reg["pipelines"] if p["name"] == "adopt_compare")
    line = "adopt compare: skipped: " + beat["detail"]
    assert any(re.search(rx, line) for rx in spec["silence_ok"].values())
    assert re.search(spec["run_marker"], line)
    assert "skipped" in spec["ok_status"]


class _FakeConn:
    def set_session(self, **k):
        pass

    def cursor(self):
        return object()


def _takt_run(tmp_path, monkeypatch, day, figures, act):
    psycopg2 = pytest.importorskip("psycopg2")
    monkeypatch.setattr(ac, "HEARTBEAT", str(tmp_path / "hb.json"))
    monkeypatch.setattr(ac, "OUT_DIR", str(tmp_path / "out"))
    monkeypatch.setattr(psycopg2, "connect", lambda *a, **k: _FakeConn())
    seen = []

    def fake_measure(cur, a, b):
        seen.append((a, b))
        return dict(figures[len(seen) - 1])
    monkeypatch.setattr(ac, "measure", fake_measure)
    monkeypatch.setattr(ac, "activation", lambda: dict(act))
    rc = ac.run_takt(day, write=True)
    return rc, seen


def test_takt_day_compares_with_previous_run_and_baseline(tmp_path, monkeypatch):
    base = {"activated_keys": 11, "gate_rate": "0 von 10 = 0.0 %", "foreign_usdc": 0.08}
    prev = {"activated_keys": 113, "gate_rate": "0 von 20 = 0.0 %", "foreign_usdc": 0.10}
    now = {"activated_keys": 120, "gate_rate": "1 von 30 = 3.3 %", "foreign_usdc": 0.25}
    act = {"activated_counted": 12, "activated_bounty": 9, "activated_organic": 3,
           "activated_partner": 0, "activated_usage": 0, "activation_as_of": "x"}
    rc, seen = _takt_run(tmp_path, monkeypatch, datetime.date(2027, 1, 13), [base, prev, now], act)
    assert rc == 0
    D = datetime.date
    assert seen == [(D(2026, 11, 6), D(2026, 12, 5)), (D(2026, 11, 16), D(2026, 12, 15)),
                    (D(2026, 12, 14), D(2027, 1, 12))]
    text = (tmp_path / "out" / "2027-01-13.md").read_text()
    assert "| Aktivierte Schlüssel | 11 | 113 | 120 | +7 | +109 |" in text
    assert "| Betrag fremder Zahler (USDC) | 0.08 | 0.10 | 0.25 | +0.15 | +0.17 |" in text
    # previous run 16.12. and baseline 06.12. come from the written-down states
    assert "| Aktivierte DIDs, gezählt (registry-proof) | 1 | 9 | 12 | +3 | +11 |" in text
    assert "| davon Eimer organic | 0 | 1 | 3 | +2 | +3 |" in text
    assert "Nächster Lauf: 10.02.2027" in text
    stored = json.loads((tmp_path / "out" / "2027-01-13.json").read_text())
    assert stored["activation"]["activated_counted"] == 12
    beat = json.loads((tmp_path / "hb.json").read_text())
    assert beat["status"] == "ok"
    import yaml
    reg = yaml.safe_load((ROOT / "config" / "expectations.yaml").read_text())
    spec = next(p for p in reg["pipelines"] if p["name"] == "adopt_compare")
    assert re.search(spec["output_marker"], "adopt compare: ok: " + beat["detail"])


def test_next_takt_run_reads_the_stored_previous_run(tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    (out / "2027-01-13.json").write_text(json.dumps({"activation": {
        "activated_counted": 12, "activated_bounty": 9, "activated_organic": 3,
        "activated_partner": 0, "activated_usage": 0}}))
    act = {"activated_counted": 15, "activated_bounty": 9, "activated_organic": 6,
           "activated_partner": 0, "activated_usage": 0}
    figs = [{"activated_keys": 1}] * 3
    rc, _ = _takt_run(tmp_path, monkeypatch, datetime.date(2027, 2, 10), figs, act)
    assert rc == 0
    text = (out / "2027-02-10.md").read_text()
    assert "| Aktivierte DIDs, gezählt (registry-proof) | 1 | 12 | 15 | +3 | +14 |" in text
    assert "`data/adopt_compare/2027-01-13.json`" in text


def test_takt_missing_previous_run_is_unreadable_not_zero(tmp_path, monkeypatch):
    act = {"activated_counted": 15, "activated_bounty": 9, "activated_organic": 6,
           "activated_partner": 0, "activated_usage": 0}
    rc, _ = _takt_run(tmp_path, monkeypatch, datetime.date(2027, 2, 10),
                      [{"activated_keys": 1}] * 3, act)
    text = (tmp_path / "out" / "2027-02-10.md").read_text()
    line = next(x for x in text.splitlines() if x.startswith("| Aktivierte DIDs"))
    assert "nicht lesbar: kein gespeicherter Lauf 2027-01-13" in line
    assert line.endswith("| – | +14 |")


def test_takt_unreadable_figure_is_partial_not_zero(tmp_path, monkeypatch):
    act = {k: "nicht lesbar: RuntimeError: psql" for k in ac.ACTIVATION_ORDER}
    figs = [{"activated_keys": 1}, {"activated_keys": 1},
            {"activated_keys": 1, "foreign_payers": "nicht lesbar: Error: x"}]
    rc, _ = _takt_run(tmp_path, monkeypatch, datetime.date(2027, 1, 13), figs, act)
    assert rc == 0
    text = (tmp_path / "out" / "2027-01-13.md").read_text()
    line = next(x for x in text.splitlines() if x.startswith("| Fremde Zahler"))
    assert "nicht lesbar" in line and line.endswith("| – | – |")
    beat = json.loads((tmp_path / "hb.json").read_text())
    assert beat["status"] == "partial" and "foreign_payers" in beat["detail"]


def test_takt_cron_line_runs_daily_after_the_one_off():
    snap = (ROOT / "ops" / "crontab.txt").read_text()
    lines = [x for x in snap.splitlines() if "adopt_compare.py" in x and not x.startswith("#")]
    assert len(lines) == 2
    assert lines[1].startswith("10 6 * * * ")
    assert "--takt --write" in lines[1]
