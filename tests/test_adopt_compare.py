"""30-day comparison (ops ADOPT-7-MEASURE): windows, page, no 0 for a missing figure.

No database: the cursor is a stand-in that answers per query key.
"""
import datetime
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import adopt_compare as ac  # noqa: E402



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


def test_scheduled_skips_on_any_other_day(capsys):
    assert ac.main(["--scheduled", "1999-01-01"]) == 0
    assert "skipped" in capsys.readouterr().out


def test_cron_line_matches_the_script():
    snap = (ROOT / "ops" / "crontab.txt").read_text()
    line = next(x for x in snap.splitlines() if "adopt_compare.py" in x and not x.startswith("#"))
    assert line.startswith("0 6 8 1 * ")
    assert "--scheduled 2027-01-08" in line
