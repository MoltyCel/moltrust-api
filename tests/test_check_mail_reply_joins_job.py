"""Invariant c-mail-melder-antwort-am-job: trigger and silence probe (ops MELDER-ANTWORT-1224)."""
from __future__ import annotations

import os

import pytest

from agents import mail_agent as MA
from scripts import check_mail_reply_joins_job as C

ERST, ANTWORT = "<flaw-1@example.org>", "<reply-1@example.org>"
BETREFF = "widget 9.9.9: verify() accepts an empty proof"
NACH, VOR = "2026-12-27T10:00:00+00:00", "2026-12-24T00:16:32+00:00"


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    (tmp_path / "data" / "mail_agent").mkdir(parents=True, exist_ok=True)


def saetze(job, *, betreff=f"Re: {BETREFF}", ref=ERST, mit_vorschlag=True):
    MA._schreiben_json(MA.DEFEKT_JOBS, {ERST: {"kuerzel": "DEFEKT-WIDGET-1226", "kommentar": "u", "ts": VOR},
                                        ANTWORT: {"kuerzel": "DEFEKT-WIDGET-1227", **job}})
    MA._schreiben_json("ablage.json", {ERST: {"betreff": BETREFF}, ANTWORT: {"betreff": betreff}})
    MA._schreiben_json(MA.VORSCHLAEGE, {"v": {"message_id": ANTWORT, "references": ref}} if mit_vorschlag else {})


def test_the_deployed_step_passes_the_probe():
    assert C.pruefe_probe() == []


def test_probe_reports_a_second_job_for_a_reply(monkeypatch):
    def alt(gh, **_):
        gh.anfrage("POST", "/x/comments", json_body={"body": "Neuer Job: DEFEKT-WIDGET-1227 (dringend, Vorrang)"})
    monkeypatch.setattr(MA, "defekt_jobs_schritt", alt)
    b = C.pruefe_probe()
    assert len(b) == 2 and all("1 neue Jobs und 0 Hinweise" in z for z in b)


def test_probe_reports_a_step_that_joins_everything(monkeypatch):
    def alles(gh, **_):
        gh.anfrage("POST", "/x/comments", json_body={"body": f"Mail-Agent: {C.JOB} {C.PFAD_2}"})
    monkeypatch.setattr(MA, "defekt_jobs_schritt", alles)
    assert len(C.pruefe_probe()) == 2


def test_probe_leaves_the_agents_records_and_list_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(MA, "MELDER", {"a@example.org": "beispiel"})
    C.pruefe_probe()
    assert MA.MELDER == {"a@example.org": "beispiel"} and os.environ["MOLTRUST_ROOT"] == str(tmp_path)
    assert os.listdir(tmp_path / "data" / "mail_agent") == []


def test_records_report_a_job_for_a_reply():
    saetze({"kommentar": "u", "ts": NACH})
    b = C.pruefe_ablage()
    assert len(b) == 1 and "neuer Job für eine Antwort auf DEFEKT-WIDGET-1226" in b[0]


def test_records_report_a_joined_mail_without_note_and_a_missing_header():
    saetze({"faden": ERST, "ts": NACH})
    assert ["ohne Hinweis" in z for z in C.pruefe_ablage()] == [True]
    saetze({"kommentar": "u", "ts": NACH}, mit_vorschlag=False)
    assert ["nicht gespeichert" in z for z in C.pruefe_ablage()] == [True]


@pytest.mark.parametrize("job, kw", [
    ({"kommentar": "u", "ts": VOR}, {}),                                          # before the fix
    ({"faden": ERST, "kommentar": "u", "ts": NACH}, {}),                          # joined, with note
    ({"vorhanden": True, "ts": NACH}, {}),                                        # job written by hand
    ({"kommentar": "u", "ts": NACH}, {"ref": ""}),                                # no thread
    ({"kommentar": "u", "ts": NACH}, {"betreff": "Re: gadget 1.0.0: another"}),   # new subject
])
def test_records_stay_silent(job, kw):
    saetze(job, **kw)
    assert C.pruefe_ablage() == []


def test_missing_record_is_unreadable_and_not_zero(capsys, monkeypatch):
    monkeypatch.setattr(C, "pruefe_probe", lambda: [])
    assert C.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE: defekt-jobs.json")


def test_last_line_is_the_bare_count(capsys, monkeypatch):
    monkeypatch.setattr(C, "pruefe_probe", lambda: [])
    saetze({"kommentar": "u", "ts": NACH})
    assert C.main() == 1
    assert capsys.readouterr().out.splitlines()[-1] == "1"
