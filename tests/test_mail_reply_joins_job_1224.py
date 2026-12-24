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
