"""Mail agent: a reporter's reply joins the job of its thread (ops MELDER-ANTWORT-1224).

Occasion: on 24.12.2026 a reporter confirmed a fix by replying to the report
that DEFEKT-MOLTGUARD-1223 had handled. The agent looked only for the path,
the file name and the subject of the new mail, found none of them in a job,
and posted a second urgent job. The reply named the report in References.

The opposite must not happen either: on 22.12.2026 a reply in a thread
carried a new defect. Such a mail has to reach somebody even when the first
job is done, and a reply under a new subject stays a report of its own.

Addresses and subjects are made up. Nothing here reaches a network.
"""
from __future__ import annotations

import pytest

from agents import mail_agent as MA

ORDNER = "ops/redteam/extern/beispiel/"
SLUG = "moltguard-9-9-9-holder-binding-ignores-a-revoked-key"
BETREFF = "moltguard 9.9.9: holder binding ignores a revoked key"
MELDUNG, ANTWORT = "<flaw-1@example.org>", "<reply-1@example.org>"
UNSERE = "<ours-1@moltrust.ch>"
PFAD_1 = f"{ORDNER}2026-12-26_{SLUG}.eml"
PFAD_2 = f"{ORDNER}2026-12-27_{SLUG}.eml"
JOB = "DEFEKT-MOLTGUARD-1226"


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(MA, "MELDER", {"reporter@example.org": "beispiel", "zwei@example.org": "zweite"})
    (tmp_path / "data" / "mail_agent").mkdir(parents=True, exist_ok=True)
    return tmp_path


class GH:
    """GitHub double: one coordination issue, the master order, recorded comments."""

    token = "t"

    def __init__(self, auftrag=None, post=201):
        self.auftrag = auftrag if auftrag is not None else block()
        self.post_status = post
        self.texte: list[str] = []

    @property
    def jobs(self):
        return [t for t in self.texte if t.startswith("Neuer Job:")]

    @property
    def hinweise(self):
        return [t for t in self.texte if t.startswith(MA.KOMMENTAR_PREFIX + " ")]

    def anfrage(self, methode, pfad, *, json_body=None, params=None, roh=False):
        if methode == "GET" and pfad.endswith("/contents/ops/moltrust-ops.md"):
            return 200, self.auftrag
        if methode == "GET" and pfad.endswith("/comments"):
            return 200, []
        if methode == "GET" and "/issues" in pfad:
            issue = {"number": 31, "title": "Ops-Koordination", "body": "", "comments": 0,
                     "created_at": "2026-12-08T00:00:00Z"}
            return 200, [issue] if pfad.endswith("/issues") else issue
        if methode == "POST" and pfad.endswith("/comments"):
            if self.post_status == 201:
                self.texte.append(json_body["body"])
            return self.post_status, {"html_url": f"https://example.invalid/{len(self.texte)}"}
        if methode == "POST" and pfad.endswith("/labels"):
            return 200, []
        raise AssertionError(f"unerwartet {methode} {pfad}")


def block(zeile=""):
    return f"## Backlog\n\n## {JOB} — Melder-Mail\n\n{zeile}Ziel: x\n\nEingang:\n- {PFAD_1}\n"


def mail(mid, pfad, betreff, ts, ref="", absender="reporter@example.org"):
    """A filed reporter mail with its proposal, as one run leaves them behind."""
    ab = MA._lesen_json("ablage.json")
    ab[mid] = {"pfad": pfad, "commit": "d76c3fb7aa", "ts": ts, "betreff": betreff, "absender": absender,
               "pr": "https://github.com/MoltyCel/moltrust-security/pull/99"}
    MA._schreiben_json("ablage.json", ab)
    d = MA._lesen_json(MA.VORSCHLAEGE)
    d[f"v{len(d)}"] = {"message_id": mid, "references": ref, "in_reply_to": ref.split()[-1] if ref else "",
                       "absender": absender, "betreff": betreff, "quelle": "regel (Melderliste)",
                       "erstellt_at": ts, "empfaenger": "hello@moltrust.ch"}
    MA._schreiben_json(MA.VORSCHLAEGE, d)


def meldung_mit_job():
    mail(MELDUNG, PFAD_1, BETREFF, "2026-12-26T10:00:00+00:00")
    MA._schreiben_json(MA.DEFEKT_JOBS, {MELDUNG: {"kuerzel": JOB, "pfad": PFAD_1, "kommentar": "u",
                                                  "ts": "2026-12-26T10:01:00+00:00"}})


def antwort(ref=f"{MELDUNG} {UNSERE}", betreff="Re: " + BETREFF, pfad=PFAD_2, **kw):
    mail(ANTWORT, pfad, betreff, "2026-12-27T00:10:00+00:00", ref=ref, **kw)


# ── the defect: a reply opened a second job ──

def test_reply_naming_the_report_joins_its_job():
    meldung_mit_job()
    antwort()
    gh = GH()
    MA.defekt_jobs_schritt(gh)
    assert gh.jobs == []
    assert len(gh.hinweise) == 1 and JOB in gh.hinweise[0] and PFAD_2 in gh.hinweise[0]


def test_reply_joins_a_finished_job_too():
    meldung_mit_job()
    antwort()
    gh = GH(auftrag=block("ERLEDIGT 2026-12-26 (Beleg)\n\n"))
    MA.defekt_jobs_schritt(gh)
    assert gh.jobs == []
    assert len(gh.hinweise) == 1 and JOB in gh.hinweise[0] and PFAD_2 in gh.hinweise[0]


def test_reply_to_our_answer_alone_joins_by_subject():
    # 22.12.2026: the reply named only our own mail, whose ID the agent never saw.
    meldung_mit_job()
    antwort(ref=UNSERE, betreff="AW: Re: " + BETREFF)
    gh = GH()
    MA.defekt_jobs_schritt(gh)
    assert gh.jobs == [] and len(gh.hinweise) == 1


# ── a new defect in a reply is not lost ──

def test_note_on_a_finished_job_is_a_job_draft():
    """moltrust-security ops/vorschlaege.py (finde) takes this form as a
    proposal: it stays open until the coordinator settles it."""
    meldung_mit_job()
    antwort()
    gh = GH(auftrag=block("ERLEDIGT 2026-12-26 (Beleg)\n\n"))
    MA.defekt_jobs_schritt(gh)
    erste = gh.hinweise[0].split("\n", 1)[0]
    assert erste.startswith("Mail-Agent: Sicherheitsmeldung eingegangen") and "Job-Entwurf" in gh.hinweise[0]


@pytest.mark.parametrize("auftrag", [
    "## Backlog\n",                                                   # block gone
    f"## Backlog\n\n- {JOB} — ERLEDIGT 2026-12-26\n",                 # archived
    f"## {JOB} — Melder-Mail\n\nENTFALLEN 2026-12-26 (Grund)\n",
])
def test_job_that_nobody_works_on_gets_the_draft_form(auftrag):
    meldung_mit_job()
    antwort()
    gh = GH(auftrag=auftrag)
    MA.defekt_jobs_schritt(gh)
    assert gh.jobs == [] and "Job-Entwurf" in gh.hinweise[0]


def test_note_on_an_open_job_is_no_draft():
    meldung_mit_job()
    antwort()
    gh = GH()
    MA.defekt_jobs_schritt(gh)
    assert "Job-Entwurf" not in gh.hinweise[0]


def test_reply_under_a_new_subject_gets_its_own_job():
    meldung_mit_job()
    antwort(betreff="Re: widget 1.0.0: a second, unrelated defect",
            pfad=f"{ORDNER}2026-12-27_widget-1-0-0-a-second-unrelated-defect.eml")
    gh = GH()
    MA.defekt_jobs_schritt(gh)
    assert len(gh.jobs) == 1 and gh.hinweise == []


def test_same_subject_without_thread_headers_is_no_reply():
    meldung_mit_job()
    antwort(ref="", betreff=BETREFF)
    gh = GH()
    MA.defekt_jobs_schritt(gh)
    assert gh.hinweise == []


def test_job_written_by_hand_for_the_reply_wins():
    meldung_mit_job()
    antwort()
    gh = GH(auftrag=block() + f"\n## DEFEKT-HAND-1227 — Nachmeldung\n\nEingang:\n- {PFAD_2}\n")
    MA.defekt_jobs_schritt(gh)
    j = MA._lesen_json(MA.DEFEKT_JOBS)[ANTWORT]
    assert gh.texte == [] and j["kuerzel"] == "DEFEKT-HAND-1227" and j["vorhanden"] is True


def test_another_reporter_does_not_join():
    meldung_mit_job()
    antwort(absender="zwei@example.org", pfad=f"ops/redteam/extern/zweite/2026-12-27_{SLUG}.eml")
    gh = GH()
    MA.defekt_jobs_schritt(gh)
    assert len(gh.jobs) == 1 and gh.hinweise == []


# ── once per mail, and never before the first job stands ──

def test_note_is_posted_once_and_recorded():
    meldung_mit_job()
    antwort()
    gh = GH()
    MA.defekt_jobs_schritt(gh)
    assert MA.defekt_jobs_schritt(gh) == [] and len(gh.texte) == 1
    j = MA._lesen_json(MA.DEFEKT_JOBS)[ANTWORT]
    assert j["kuerzel"] == JOB and j["faden"] == MELDUNG and j["kommentar"].endswith("/1")


def test_failed_note_is_retried_next_run():
    meldung_mit_job()
    antwort()
    MA.defekt_jobs_schritt(GH(post=500))
    assert ANTWORT not in MA._lesen_json(MA.DEFEKT_JOBS)
    gh = GH()
    MA.defekt_jobs_schritt(gh)
    assert gh.jobs == [] and len(gh.hinweise) == 1


def test_report_and_reply_in_one_run_give_one_job_and_one_note():
    mail(MELDUNG, PFAD_1, BETREFF, "2026-12-26T10:00:00+00:00")
    antwort()
    gh = GH(auftrag="## Backlog\n")
    MA.defekt_jobs_schritt(gh)
    assert len(gh.jobs) == 1 and len(gh.hinweise) == 1 and JOB in gh.hinweise[0]


def test_reply_waits_while_the_report_has_no_job_yet():
    mail(MELDUNG, PFAD_1, BETREFF, "2026-12-26T10:00:00+00:00")
    antwort()
    MA.defekt_jobs_schritt(GH(auftrag="## Backlog\n", post=500))
    assert MA._lesen_json(MA.DEFEKT_JOBS) == {}


@pytest.mark.parametrize("ref_1, ref_2", [
    (UNSERE, UNSERE),                 # two replies to our mail, the report itself never filed
    (UNSERE, MELDUNG),
    (ANTWORT, MELDUNG),               # forged: each names the other
])
def test_two_replies_never_wait_for_each_other(ref_1, ref_2):
    ts = "2026-12-27T00:10:00+00:00"
    mail(MELDUNG, PFAD_1, "Re: " + BETREFF, ts, ref=ref_1)
    mail(ANTWORT, PFAD_2, "Re: " + BETREFF, ts, ref=ref_2)
    ab = MA._lesen_json("ablage.json")
    ab[MELDUNG]["references"], ab[ANTWORT]["references"] = ref_1, ref_2
    MA._schreiben_json("ablage.json", ab)
    gh = GH(auftrag="## Backlog\n")
    for _ in range(2):
        MA.defekt_jobs_schritt(gh)
    assert set(MA._lesen_json(MA.DEFEKT_JOBS)) == {MELDUNG, ANTWORT}
    assert gh.jobs and len(gh.texte) == 2


def test_report_from_before_the_job_step_is_found_in_the_master_order():
    # Its job was written by hand; the agent's record does not have it.
    mail(MELDUNG, PFAD_1, BETREFF, "2026-12-18T10:00:00+00:00")
    antwort()
    gh = GH()
    MA.defekt_jobs_schritt(gh)
    assert gh.jobs == [] and JOB in gh.hinweise[0]


def test_reply_to_a_reply_joins_the_first_job():
    meldung_mit_job()
    antwort()
    MA.defekt_jobs_schritt(GH())
    mail("<reply-2@example.org>", f"{ORDNER}2026-12-28_{SLUG}.eml", "Re: " + BETREFF,
         "2026-12-28T10:00:00+00:00", ref=ANTWORT)
    gh = GH()
    MA.defekt_jobs_schritt(gh)
    assert gh.jobs == [] and JOB in gh.hinweise[0]


# ── the note carries nothing of the mail, and the queue keeps the thread ──

def test_note_carries_no_subject_and_no_address():
    meldung_mit_job()
    antwort()
    gh = GH()
    MA.defekt_jobs_schritt(gh)
    assert "holder binding" not in gh.hinweise[0] and "@" not in gh.hinweise[0]


def test_queue_and_filing_keep_the_thread_headers():
    roh = (f"From: reporter@example.org\r\nTo: hello@moltrust.ch\r\nSubject: Re: {BETREFF}\r\n"
           f"Date: Sun, 27 Dec 2026 00:10:00 +0000\r\nMessage-ID: {ANTWORT}\r\n"
           f"In-Reply-To: {UNSERE}\r\nReferences: {MELDUNG}\r\n {UNSERE}\r\n\r\nText\r\n").encode()
    konto = MA.KONTEN[0]
    zustand: dict = {}
    MA.ablage_vormerken(zustand, MA.zerlegen(roh, konto, "INBOX", 7))
    offen = zustand["ablage_offen"]
    assert MELDUNG in offen[0]["references"] and UNSERE in offen[0]["references"]
    MA._ablage_abschliessen(konto, zustand, offen, {"pfade": [PFAD_2], "commit": "d76c3fb7aa", "pr": "u"},
                            lambda t: "u")
    assert MELDUNG in MA._lesen_json("ablage.json")[ANTWORT]["references"]
