"""Invariant c-mail-koordinationsissue-per-label: trigger and silence probe (ops FIX-MAILAGENT-ISSUE-1223)."""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
import yaml

from agents import mail_agent as MA
from app import notify
from scripts import check_mail_agent_issue as C
from scripts import selftest

LINK = f"https://github.com/{MA.SICHERHEIT_REPO}/issues/%d#issuecomment-1"


class GH:
    token = "t"

    def __init__(self, nummern=(4711,), status=200, created="2026-12-26T00:00:00Z"):
        self.nummern, self.status, self.created = nummern, status, created

    def anfrage(self, methode, pfad, *, json_body=None, params=None, roh=False):
        assert methode == "GET" and pfad.endswith("/issues")          # the check never posts
        return self.status, [{"number": n, "created_at": self.created} for n in self.nummern]


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(MA, "_warten", lambda s: None)

    def kein_telegram(*a, **k):
        raise AssertionError("the check sends nothing")
    monkeypatch.setattr(notify, "send_telegram", kein_telegram)
    (tmp_path / "data" / "mail_agent").mkdir(parents=True, exist_ok=True)


def job(issue: int, ts: str) -> None:
    MA._schreiben_json(MA.DEFEKT_JOBS, {"<m1@example.org>": {
        "kuerzel": "DEFEKT-SDK-1226", "kommentar": LINK % issue, "ts": ts}})


def test_quiet_with_one_labelled_issue_and_links_into_it():
    job(4711, "2026-12-26T10:00:00+00:00")
    MA._schreiben_json(MA.VORSCHLAEGE, {
        "a" * 32: {"chat_kommentar": LINK % 4711, "chat_at": "2026-12-26T11:00:00+00:00"},
        "b" * 32: {"chat_kommentar": LINK % 31, "chat_at": "2026-12-25T11:00:00+00:00"},   # before the move
        "c" * 32: {"chat_kommentar": LINK % 31, "chat_at": "2026-12-26T00:03:00+00:00"},   # in its seconds
        "d" * 32: {"status": "offen"}})
    assert C.befunde(GH()) == []


def test_finds_links_into_the_old_issue_after_a_move():
    job(31, "2026-12-26T10:00:00+00:00")
    MA._schreiben_json(MA.VORSCHLAEGE, {"a" * 32: {"chat_kommentar": LINK % 31,
                                                   "chat_at": "2026-12-26T11:00:00+00:00"}})
    b = C.befunde(GH())
    assert len(b) == 2 and all("in #31" in x and "aktiv ist #4711" in x for x in b)


def test_links_from_before_the_fix_are_no_finding():
    job(31, "2026-12-23T23:00:00+00:00")
    assert C.befunde(GH(created="2026-12-23T20:00:00Z")) == []


@pytest.mark.parametrize("nummern,text", [((), "0 offene Issues"), ((31, 4711), "2 offene Issues")])
def test_finds_no_or_two_labelled_issues(nummern, text):
    b = C.befunde(GH(nummern))
    assert len(b) == 1 and text in b[0]


def test_finds_a_number_fixed_in_the_code(monkeypatch):
    """The defect of 23.12.2026, put back: every part of the probe reports it."""
    monkeypatch.setattr(MA, "_koord_basis", lambda gh: f"/repos/{MA.SICHERHEIT_REPO}/issues/31")
    monkeypatch.setattr(MA.Abgleich, "_issues_seit", lambda self, seit: [31])
    b = C.pruefe_probe()
    assert [x.split(":")[0] for x in b] == ["Probe Kommentar", "Probe Defekt-Job", "Probe Suche"]


def _als_messwert(monkeypatch, capsys, gh):
    monkeypatch.setattr(MA, "GitHub", lambda: gh)
    rc = C.main()
    return rc, capsys.readouterr().out


def test_the_self_test_reads_the_output(monkeypatch, capsys):
    """judge() takes the last line as a number; "befunde=0" would be red for ever."""
    inv = yaml.safe_load((Path(__file__).parent.parent / "docs" / "invariants"
                          / "c-mail-koordinationsissue-per-label.yaml").read_text(encoding="utf-8"))
    assert selftest.unjudgeable(inv) is None and "scripts/check_mail_agent_issue.py" in inv["abfrage"]["wert"]
    rc, out = _als_messwert(monkeypatch, capsys, GH())
    assert rc == 0 and selftest.unreadable(out) is None and selftest.judge(inv, out)[0]
    rc, out = _als_messwert(monkeypatch, capsys, GH((31, 4711)))
    assert rc == 1 and selftest.unreadable(out) is None and not selftest.judge(inv, out)[0]


def test_unreadable_is_never_zero(monkeypatch, capsys):
    rc, out = _als_messwert(monkeypatch, capsys, GH(status=502))
    assert rc == 2 and selftest.unreadable(out)
    ohne = GH()
    ohne.token = ""
    rc, out = _als_messwert(monkeypatch, capsys, ohne)
    assert rc == 2 and selftest.unreadable(out)


def test_cutoff_is_after_the_defect_was_found():
    assert C.AB == dt.datetime(2026, 12, 24, tzinfo=dt.timezone.utc)
