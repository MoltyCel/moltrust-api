"""c-invariant-output-is-a-number names a check whose output the runner cannot read.

Trigger and silence for scripts/check_invariant_output_numeric.py (ops
FIX-MAIL-WACHEN-ROT-1223, 23.12.2026). The details in the reports come from
selftest.judge() and detail_aus_wert() themselves, so a change of their wording
turns these tests red instead of the check blind.
"""
from __future__ import annotations

import datetime as dt
import json

import pytest
import yaml

from scripts import check_invariant_output_numeric as C
from scripts import selftest

NOW = dt.datetime(2026, 12, 23, 21, 37, tzinfo=dt.timezone.utc)


def _inv(inv_id, op="eq", want=0, **extra):
    return {"id": inv_id, "erwartung": {"operator": op, "wert": want}, **extra}


def _result(inv, output, status=None, suffix=""):
    """A result line as scripts/selftest.py writes it for this output."""
    ok, detail = selftest.judge(inv, output)
    res = {"id": inv["id"], "status": status or ("OK" if ok else "FAIL")}
    if not ok and inv.get("detail_aus_wert"):
        detail, total, shown = selftest.detail_aus_wert(output)
        res.update(detail_eintraege_gesamt=total, detail_eintraege_gezeigt=shown)
    return {**res, "detail": detail + suffix}


def _reports(folder, *runs):
    """runs: (hours before NOW, [results]); one file per day, as the runner keeps them."""
    days = {}
    for hours, results in runs:
        at = NOW - dt.timedelta(hours=hours)
        days.setdefault(at.date().isoformat(), []).append(
            {"finished": at.isoformat(timespec="seconds"), "ergebnisse": results})
    for day, docs in days.items():
        (folder / f"{day}.json").write_text(json.dumps(docs), encoding="utf-8")


def _run(tmp_path, monkeypatch, capsys, catalogue):
    monkeypatch.setattr(selftest, "load_catalogue", lambda: catalogue)
    rc = C.main(str(tmp_path), NOW)
    out = capsys.readouterr().out
    own = yaml.safe_load(open(f"{selftest.CATALOGUE}/c-invariant-output-is-a-number.yaml", encoding="utf-8"))
    return rc, out, selftest.unreadable(out), selftest.judge(own, out)[0]


def test_the_defect_of_23_12_is_named(tmp_path, monkeypatch, capsys):
    mail, good = _inv("c-mail-kein-echo"), _inv("c-good")
    _reports(tmp_path, (1, [_result(mail, "befunde=0"), _result(good, "all fine\n0")]))
    rc, out, unreadable, green = _run(tmp_path, monkeypatch, capsys, [mail, good])
    assert rc == 0 and unreadable is None and green is False
    assert out.splitlines() == ["2 Invarianten mit Zahlenvergleich gelesen",
                                "c-mail-kein-echo: letzte Zeile ist keine Zahl: 'befunde=0'", "1"]


def test_normal_operation_is_silent(tmp_path, monkeypatch, capsys):
    """Silence probe: a green check, a red one with its number, one that names its
    findings, a cut list, an unreadable source, an error, a text comparison."""
    cat = [_inv("green"), _inv("red"), _inv("lte", "lte", 85), _inv("float", "lte", 1),
           _inv("lines", detail_aus_wert=True), _inv("cut", detail_aus_wert=True),
           _inv("unreadable"), _inv("error"), _inv("text", "contains", "ok"), _inv("empty", "empty", "")]
    text = _inv("text", "contains", "ok")
    _reports(tmp_path, (1, [
        _result(cat[0], "0"), _result(cat[1], "a finding\n3"), _result(cat[2], "91"),
        _result(cat[3], "2.75"), _result(cat[4], "first\nsecond\n2"),
        _result(cat[5], "\n".join(f"finding {i} " + "x" * 80 for i in range(40)) + "\n40"),
        {"id": "unreadable", "status": "FAIL", "detail": "unlesbarer Messwert: no token"},
        {"id": "error", "status": "ERROR", "detail": "Zeitüberschreitung"},
        _result(text, "nothing"), _result(cat[9], "a line")]))
    rc, out, unreadable, green = _run(tmp_path, monkeypatch, capsys, cat)
    assert rc == 0 and unreadable is None and green is True
    assert out.splitlines() == ["8 Invarianten mit Zahlenvergleich gelesen", "0"]


def test_a_check_that_shows_its_output_is_caught_too(tmp_path, monkeypatch, capsys):
    """detail_aus_wert replaces "kein Zahlenwert" by the output, so the prefix alone is blind here."""
    inv = _inv("lines", detail_aus_wert=True)
    res = _result(inv, "0 of 4 stale\nbefunde=0")
    assert not res["detail"].startswith(C.NO_NUMBER)
    _reports(tmp_path, (1, [res]))
    _, out, _, green = _run(tmp_path, monkeypatch, capsys, [inv])
    assert green is False and "lines: letzte Zeile ist keine Zahl: 'befunde=0'" in out


@pytest.mark.parametrize("suffix", [" · bekannter Zustand, grün erwartet 2027-01-01: reason",
                                    " · ÜBERFÄLLIG: grün erwartet war 2026-12-01, der Zustand hält an"])
def test_a_known_state_does_not_hide_or_fake_it(tmp_path, monkeypatch, capsys, suffix):
    broken, fine = _inv("broken", detail_aus_wert=True), _inv("fine", detail_aus_wert=True)
    _reports(tmp_path, (1, [_result(broken, "n=1", suffix=suffix), _result(fine, "x\n1", suffix=suffix)]))
    _, out, _, _ = _run(tmp_path, monkeypatch, capsys, [broken, fine])
    assert out.splitlines()[1:] == ["broken: letzte Zeile ist keine Zahl: 'n=1'", "1"]


def test_the_newest_result_counts(tmp_path, monkeypatch, capsys):
    """Fixed since: silent. A daily check from yesterday's run is still read."""
    fixed, daily = _inv("fixed"), _inv("daily")
    _reports(tmp_path, (26, [_result(daily, "n=0")]), (2, [_result(fixed, "n=0")]),
             (1, [_result(fixed, "0")]))
    _, out, _, _ = _run(tmp_path, monkeypatch, capsys, [fixed, daily])
    assert out.splitlines()[1:] == ["daily: letzte Zeile ist keine Zahl: 'n=0'", "1"]


def test_a_check_that_left_the_catalogue_is_not_named(tmp_path, monkeypatch, capsys):
    gone, kept = _inv("gone"), _inv("kept")
    _reports(tmp_path, (1, [_result(gone, "n=0"), _result(kept, "0")]))
    _, out, _, green = _run(tmp_path, monkeypatch, capsys, [kept])
    assert green is True and "gone" not in out


def test_no_report_is_unreadable_and_not_green(tmp_path, monkeypatch, capsys):
    inv = _inv("x")
    rc, _, unreadable, _ = _run(tmp_path, monkeypatch, capsys, [inv])
    assert rc == 2 and "no run report" in unreadable
    _reports(tmp_path, (31, [_result(inv, "0")]))
    rc, _, unreadable, _ = _run(tmp_path, monkeypatch, capsys, [inv])
    assert rc == 2 and "no run report" in unreadable


@pytest.mark.parametrize("content", ["[{", '[{"ergebnisse": []}]', '{"a": 1}'])
def test_a_broken_report_is_unreadable(tmp_path, monkeypatch, capsys, content):
    (tmp_path / f"{NOW.date().isoformat()}.json").write_text(content, encoding="utf-8")
    rc, _, unreadable, _ = _run(tmp_path, monkeypatch, capsys, [_inv("x")])
    assert rc == 2 and unreadable.startswith("2026-12-23.json: ")


def test_reports_without_a_numeric_invariant_are_unreadable(tmp_path, monkeypatch, capsys):
    text = _inv("text", "contains", "ok")
    _reports(tmp_path, (1, [_result(text, "ok")]))
    rc, _, unreadable, _ = _run(tmp_path, monkeypatch, capsys, [text])
    assert rc == 2 and "no result of a numeric invariant" in unreadable


def test_the_check_reads_its_own_result_without_a_loop(tmp_path, monkeypatch, capsys):
    """Its finding ends on a number, so the next run does not name the check itself."""
    own = yaml.safe_load(open(f"{selftest.CATALOGUE}/c-invariant-output-is-a-number.yaml", encoding="utf-8"))
    _reports(tmp_path, (1, [_result(own, "9 Invarianten mit Zahlenvergleich gelesen\nx: …: 'n=0'\n1")]))
    _, out, _, green = _run(tmp_path, monkeypatch, capsys, [own])
    assert green is True, out
