"""Mail agent: a filed reporter mail becomes one defect job (ops MELDER-AUTOJOB-1219, 19.12.2026).

Occasion: until 19.12.2026 every job for a reporter mail was written by hand
in the chat; measured over the 15 reporter mails since 14.12., the job came
a median of 7 h after the mail. The agent now posts "Neuer Job: DEFEKT-…"
itself, once per mail. Addresses, names and subjects below are made up.
Nothing here reaches a network.
"""
from __future__ import annotations

import datetime as dt
import re

import pytest

from agents import mail_agent as MA

NACH = "2026-12-20T10:00:00+00:00"          # after DEFEKT_AB
PFAD = "ops/redteam/extern/beispiel/2026-12-20_moltrust-sdk-9-9-9-verify-accepts-empty-proof.eml"
SCHLUESSEL = "<flaw-1@example.org>"
BETREFF = "@moltrust/sdk 9.9.9: verify() accepts an empty proof"


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(MA, "MELDER", {"reporter@example.org": "beispiel"})
    (tmp_path / "data" / "mail_agent").mkdir(parents=True, exist_ok=True)
    return tmp_path


class GH:
    """GitHub double: comments of #31, the master order, recorded POSTs."""

    def __init__(self, kommentare=(), auftrag="# Masterauftrag\n\n## Backlog\n", status=200, post=201):
        self.token = "t"
        self.kom = [{"body": b} for b in kommentare]
        self.auftrag = auftrag
        self.status = status
        self.post_status = post
        self.posts: list[dict] = []

    def anfrage(self, methode, pfad, *, json_body=None, params=None, roh=False):
        if methode == "GET" and pfad.endswith("/issues"):      # the coordination issue, by label
            return 200, [{"number": 31, "created_at": "2026-01-01T00:00:00Z"}]
        if methode == "GET" and pfad.endswith("/issues/31/comments"):
            return (self.status, self.kom) if self.status == 200 else (self.status, None)
        if methode == "GET" and pfad.endswith("/contents/ops/moltrust-ops.md"):
            return 200, self.auftrag
        if methode == "POST" and pfad.endswith("/issues/31/comments"):
            self.posts.append(json_body)
            return self.post_status, {"html_url": f"https://github.com/x/y/issues/31#issuecomment-{len(self.posts)}"}
        raise AssertionError(f"unerwartet {methode} {pfad}")


def ablegen(ts=NACH, pfad=PFAD, schluessel=SCHLUESSEL, betreff=BETREFF):
    d = MA._lesen_json("ablage.json")
    d[schluessel] = {"pfad": pfad, "commit": "d76c3fb7aa", "ts": ts,
                     "pr": "https://github.com/MoltyCel/moltrust-security/pull/99",
                     "absender": "reporter@example.org", "betreff": betreff}
    MA._schreiben_json("ablage.json", d)


# ── short name ──

def test_thema_from_the_slug_without_house_name_and_version():
    assert MA.defekt_thema(PFAD) == "SDK"
    assert MA.defekt_thema("ops/redteam/extern/beispiel/2026-12-20_moltguard-1-6-0-wallet-attest.eml") == "MOLTGUARD"
    assert MA.defekt_thema("ops/redteam/extern/beispiel/2026-12-20_moltrust-ch-salesdemo-open-route.eml") == "SALESDEMO"


def test_thema_never_carries_a_persons_name():
    p = "ops/redteam/extern/erika/2026-12-20_erika-mustermann-widget-leaks-keys.eml"
    assert MA.defekt_thema(p, "erika.mustermann@example.org", "Erika Mustermann") == "WIDGET"
    # Gegenprobe: without the name the first word wins
    assert MA.defekt_thema("ops/redteam/extern/beispiel/2026-12-20_erika-widget.eml") == "ERIKA"


def test_kuerzel_date_from_path_and_next_free_number():
    assert MA.defekt_kuerzel(PFAD) == "DEFEKT-SDK-1220"
    assert MA.defekt_kuerzel(PFAD, vergeben={"DEFEKT-SDK-1220"}) == "DEFEKT-SDK-1220-2"


# ── the job comment ──

def test_job_text_follows_the_pattern_and_names_only_source_and_form():
    t = MA.defekt_text("DEFEKT-SDK-1220", PFAD, {"pr": "https://github.com/a/b/pull/99", "commit": "d76c3fb7aa"})
    zeilen = t.split("\n")
    assert zeilen[0] == "Neuer Job: DEFEKT-SDK-1220 (dringend, Vorrang)"
    block = t.split("<<<JOB", 1)[1].split("JOB>>>", 1)[0]
    assert "Ziel:" in block and "Akzeptanzkriterien:" in block
    assert f"- {PFAD} (abgelegt über PR #99, d76c3fb)" in block
    assert "verify() accepts" not in t and "@" not in t       # nothing of the subject, nobody mentioned
    assert not t.startswith(MA.KOMMENTAR_PREFIX)


def test_job_text_refuses_a_foreign_path_or_name():
    with pytest.raises(ValueError):
        MA.defekt_text("DEFEKT-SDK-1220", "ops/moltrust-ops.md", {})
    with pytest.raises(ValueError):
        MA.defekt_text("FIX-SDK-1220", PFAD, {})


def test_job_posten_only_takes_defekt_jobs():
    with pytest.raises(ValueError):
        MA._job_posten("Neuer Job: ANDERS-1220 (x)", GH())
    with pytest.raises(ValueError):
        MA._job_posten("Mail-Agent: etwas", GH())


# ── one job per mail ──

def test_positive_filed_mail_gets_one_job():
    ablegen()
    gh = GH()
    out = MA.defekt_jobs_schritt(gh)
    assert out == ["Defekt-Job DEFEKT-SDK-1220 angelegt"]
    assert len(gh.posts) == 1 and gh.posts[0]["body"].startswith("Neuer Job: DEFEKT-SDK-1220 ")
    j = MA._lesen_json(MA.DEFEKT_JOBS)[SCHLUESSEL]
    assert j["kuerzel"] == "DEFEKT-SDK-1220" and j["kommentar"].endswith("issuecomment-1")
    # second run, and a run that sees its own comment in the issue: no second job
    assert MA.defekt_jobs_schritt(gh) == []
    assert MA.defekt_jobs_schritt(GH(kommentare=[gh.posts[0]["body"]])) == []
    assert len(gh.posts) == 1


def test_negative_job_comment_with_the_path_exists():
    ablegen()
    gh = GH(kommentare=[f"Neuer Job: DEFEKT-HAND-1220 (dringend)\n\n<<<JOB\nEingang:\n- {PFAD}\nJOB>>>"])
    assert MA.defekt_jobs_schritt(gh) == [f"Defekt-Job: {MA.datei_kurz(PFAD)} hat schon DEFEKT-HAND-1220"]
    assert gh.posts == []
    assert MA._lesen_json(MA.DEFEKT_JOBS)[SCHLUESSEL]["vorhanden"] is True


def test_negative_job_names_the_mail_only_by_subject():
    # 19.12.2026: DEFEKT-MOLTGUARD-1219 and DEFEKT-SALESGUARD-1219 named their mail by subject.
    ablegen()
    kom = ("Neuer Job: ERSTER-1220\n\n## ERSTER-1220 — anderes\n\n"
           "## DEFEKT-HAND-1220 — Meldung\nEingang: Mail „@moltrust/sdk 9.9.9: verify() accepts an empty proof“")
    gh = GH(kommentare=[kom])
    assert MA.defekt_jobs_schritt(gh) == [f"Defekt-Job: {MA.datei_kurz(PFAD)} hat schon DEFEKT-HAND-1220"]
    assert gh.posts == []


def test_negative_finished_job_in_the_master_order():
    ablegen()
    auftrag = f"## Backlog\n\n## DEFEKT-ALT-1220 — x\n\nERLEDIGT 2026-12-20\n\nEingang:\n- {PFAD}\n"
    gh = GH(auftrag=auftrag)
    MA.defekt_jobs_schritt(gh)
    assert gh.posts == []
    assert MA._lesen_json(MA.DEFEKT_JOBS)[SCHLUESSEL]["kuerzel"] == "DEFEKT-ALT-1220"


def test_filing_comment_alone_is_no_job():
    ablegen()
    gh = GH(kommentare=[f"Mail-Agent: 1 Melder-Mail(s) aus hello@moltrust.ch abgelegt\n\n- `{PFAD}`",
                        f"Koordinator: Mail {PFAD} gesehen"])
    assert MA.defekt_jobs_schritt(gh) == ["Defekt-Job DEFEKT-SDK-1220 angelegt"]


def test_taken_name_gets_a_number():
    ablegen()
    gh = GH(kommentare=["Neuer Job: DEFEKT-SDK-1220 (dringend)\n\n<<<JOB\nEingang:\n- anderer Pfad\nJOB>>>"])
    assert MA.defekt_jobs_schritt(gh) == ["Defekt-Job DEFEKT-SDK-1220-2 angelegt"]


def test_issue_unreadable_posts_nothing():
    ablegen()
    gh = GH(status=502)
    assert MA.defekt_jobs_schritt(gh) == ["Defekt-Job wartet: Koordinationsissue nicht lesbar (HTTP 502)"]
    assert gh.posts == [] and MA._lesen_json(MA.DEFEKT_JOBS) == {}


def test_failed_post_is_retried_next_run():
    ablegen()
    assert MA.defekt_jobs_schritt(GH(post=500)) == ["Defekt-Job DEFEKT-SDK-1220 nicht gepostet, nächster Lauf"]
    assert MA._lesen_json(MA.DEFEKT_JOBS) == {}
    gh = GH()
    assert MA.defekt_jobs_schritt(gh) == ["Defekt-Job DEFEKT-SDK-1220 angelegt"]


def test_filings_before_the_start_get_no_job():
    ablegen(ts="2026-12-19T13:00:24+00:00")
    gh = GH()
    assert MA.defekt_jobs_schritt(gh) == [] and gh.posts == []


def test_coordinator_reads_it_as_a_job():
    """The coordinator's rule (ops/koordinator-ops.txt, NEUE JOBS AUFNEHMEN): first
    non-empty line starts with "Neuer Job:", the short name is the first word
    after it, the block lies between <<<JOB and JOB>>>."""
    t = MA.defekt_text("DEFEKT-SDK-1220", PFAD, {})
    erste = next(z for z in t.split("\n") if z.strip())
    assert erste.startswith("Neuer Job:")
    assert erste[len("Neuer Job:"):].split()[0].rstrip(",") == "DEFEKT-SDK-1220"
    assert re.search(r"<<<JOB\n.*Ziel:.*Akzeptanzkriterien:.*\nJOB>>>", t, re.S)


# ── invariant c-mail-melder-job ──

def vorschlag(erstellt, quelle="regel (Melderliste)", mid=SCHLUESSEL):
    d = MA._lesen_json(MA.VORSCHLAEGE)
    d[f"v{len(d)}"] = {"quelle": quelle, "erstellt_at": erstellt, "message_id": mid,
                       "empfaenger": "hello@moltrust.ch", "kategorie": "Sicherheitsmeldung"}
    MA._schreiben_json(MA.VORSCHLAEGE, d)


JETZT = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.timezone.utc)


def test_invariant_reports_a_reporter_mail_without_job_after_60_min():
    vorschlag("2026-12-20T10:58:00+00:00")
    b = MA.pruefe_melder_job(JETZT)
    assert len(b) == 1 and "ohne Job" in b[0]


def test_invariant_silent_within_60_min_with_job_and_for_other_mail():
    vorschlag("2026-12-20T11:01:00+00:00")                       # 59 min
    vorschlag("2026-12-20T09:00:00+00:00", mid="<other@example.org>", quelle="modell")
    vorschlag("2026-12-19T12:00:00+00:00", mid="<old@example.org>")   # before DEFEKT_AB
    assert MA.pruefe_melder_job(JETZT) == []
    vorschlag("2026-12-20T09:00:00+00:00", mid="<flaw-2@example.org>")
    MA._schreiben_json(MA.DEFEKT_JOBS, {"<flaw-2@example.org>": {"kuerzel": "DEFEKT-SDK-1220",
                                                                  "kommentar": "u"}})
    assert MA.pruefe_melder_job(JETZT) == []


def test_invariant_reports_a_hanging_claim():
    MA._schreiben_json(MA.DEFEKT_JOBS, {SCHLUESSEL: {"kuerzel": "DEFEKT-SDK-1220",
                                                      "claim": "2026-12-20T10:00:00+00:00"}})
    assert MA.pruefe_melder_job(JETZT) == ["Defekt-Job DEFEKT-SDK-1220 hängt im Anlegen seit 2026-12-20T10:00"]


def test_cli_flag_exit_code(capsys):
    assert MA.main(["--pruefe-melder-job"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "0"
