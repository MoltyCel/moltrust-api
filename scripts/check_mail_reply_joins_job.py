"""A reporter's reply joins the job of the report it answers.

On 24.12.2026 a reporter confirmed a fix by replying to the report. The mail
agent found neither path nor subject of the reply in a job and posted a second
urgent one (ops MELDER-ANTWORT-1224).

Two parts, one line per finding:

1. Probe: the deployed defekt_jobs_schritt() runs in an empty directory
   against a GitHub double. A reply to a report with an open or a finished job
   gives one note naming that job and no new job. A reply under a new subject
   and a report outside any thread still get a job of their own.
2. Records: no job posted since AB belongs to a mail that answers a mail with
   a job, and every mail joined to a job has its note. This half reads the
   stored thread headers itself and does not use the agent's matching.

The last line is the count. UNREADABLE when a record cannot be read, never 0.
Nothing is posted.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agents import mail_agent as MA  # noqa: E402

# Jobs posted before the fix was deployed are no finding; the date leaves a
# day for merge and deploy.
AB = "2026-12-26T00:00:00+00:00"
_ID = re.compile(r"<[^<>\s]+>")
_VORSATZ = re.compile(r"(?i)^\s*(?:(?:re|aw|antw|fwd?|wg)\s*(?:\[\d+\])?\s*:\s*)+")

ORDNER = f"{MA.ABLAGE_WURZEL}probe/"
BETREFF = "widget 9.9.9: probe subject for the reply check"
MELDUNG, ANTWORT = "<report@probe.invalid>", "<reply@probe.invalid>"
PFAD_1, PFAD_2 = f"{ORDNER}2026-12-26_widget-9-9-9.eml", f"{ORDNER}2026-12-27_widget-9-9-9.eml"
JOB = "DEFEKT-WIDGET-1226"


class Unlesbar(Exception):
    """A record of the mail agent is missing or broken."""


class ProbeGitHub:
    """One coordination issue without comments, a master order with one job."""

    token = "probe"  # nosec B105 - no credential, the double never leaves the process

    def __init__(self, statuszeile: str):
        self.auftrag = f"## Backlog\n\n## {JOB} — Probe\n\n{statuszeile}Eingang:\n- {PFAD_1}\n"
        self.texte: list[str] = []

    def anfrage(self, methode, pfad, *, json_body=None, params=None, roh=False):
        if methode == "POST":
            if pfad.endswith("/comments"):
                self.texte.append(json_body["body"])
            return 201, {"html_url": "probe"}
        if pfad.endswith("/contents/ops/moltrust-ops.md"):
            return 200, self.auftrag
        if pfad.endswith("/comments"):
            return 200, []
        issue = {"number": 900001, "title": "", "body": "", "created_at": "2026-01-01T00:00:00Z"}
        return 200, [issue] if pfad.endswith("/issues") else issue


@contextlib.contextmanager
def _leeres_verzeichnis():
    """The agent's records in a fresh directory, its reporter list a made-up one."""
    alt_root, alt_melder = os.environ.get("MOLTRUST_ROOT"), MA.MELDER
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["MOLTRUST_ROOT"] = tmp
        MA.MELDER = {"reporter@probe.invalid": "probe"}
        try:
            yield
        finally:
            MA.MELDER = alt_melder
            if alt_root is None:
                os.environ.pop("MOLTRUST_ROOT", None)
            else:
                os.environ["MOLTRUST_ROOT"] = alt_root


def _probe(statuszeile: str, betreff: str, bezug: str) -> tuple[int, int]:
    """(new jobs, notes naming the job and the reply) for one reply."""
    with _leeres_verzeichnis():
        ablage, vorschlaege = {}, {}
        for mid, pfad, b, ref, ts in ((MELDUNG, PFAD_1, BETREFF, "", "2026-12-26T10:00:00+00:00"),
                                      (ANTWORT, PFAD_2, betreff, bezug, "2026-12-27T10:00:00+00:00")):
            ablage[mid] = {"pfad": pfad, "commit": "0" * 40, "ts": ts, "betreff": b, "pr": "",
                           "absender": "reporter@probe.invalid", "references": ref}
            vorschlaege[mid] = {"message_id": mid, "references": ref, "in_reply_to": ref,
                                "absender": "reporter@probe.invalid", "betreff": b}
        MA._schreiben_json("ablage.json", ablage)
        MA._schreiben_json(MA.VORSCHLAEGE, vorschlaege)
        MA._schreiben_json(MA.DEFEKT_JOBS, {MELDUNG: {"kuerzel": JOB, "pfad": PFAD_1, "kommentar": "probe"}})
        gh = ProbeGitHub(statuszeile)
        MA.defekt_jobs_schritt(gh)
        return (sum(t.startswith("Neuer Job:") for t in gh.texte),
                sum(t.startswith(MA.KOMMENTAR_PREFIX) and JOB in t and PFAD_2 in t for t in gh.texte))


def pruefe_probe() -> list[str]:
    fertig = "ERLEDIGT 2026-12-26 (Probe)\n\n"
    out = []
    for name, args, soll in (
            ("Antwort, Job offen", ("", f"Re: {BETREFF}", MELDUNG), (0, 1)),
            ("Antwort, Job erledigt", (fertig, f"Re: {BETREFF}", MELDUNG), (0, 1)),
            ("neuer Betreff im Faden", ("", "Re: gadget 1.0.0: a second probe subject", MELDUNG), (1, 0)),
            ("Meldung ohne Faden", ("", "gadget 1.0.0: a second probe subject", ""), (1, 0))):
        ist = _probe(*args)
        if ist != soll:
            out.append(f"Probe {name}: {ist[0]} neue Jobs und {ist[1]} Hinweise, "
                       f"erwartet {soll[0]} und {soll[1]}")
    return out


def _satz(name: str) -> dict:
    try:
        with open(MA._pfad(name), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError) as e:
        raise Unlesbar(f"{name}: {type(e).__name__}") from e
    if not isinstance(d, dict):
        raise Unlesbar(f"{name}: kein Objekt")
    return d


def _kern(betreff) -> str:
    return re.sub(r"[^a-z0-9]+", "", _VORSATZ.sub("", str(betreff or "")).lower())


def pruefe_ablage() -> list[str]:
    jobs, ablage, vorschlaege = _satz(MA.DEFEKT_JOBS), _satz("ablage.json"), _satz(MA.VORSCHLAEGE)
    kopf = {str(v.get("message_id") or "").strip().lower(): v for v in vorschlaege.values()}
    out = []
    for mid, j in jobs.items():
        if str(j.get("ts") or j.get("claim") or "") < AB:
            continue
        name = f"{j.get('kuerzel')} ({str(j.get('pfad') or mid).rsplit('/', 1)[-1][:60]})"
        if j.get("faden"):
            if not j.get("kommentar"):
                out.append(f"{name}: Antwort ohne Hinweis am Job")
            continue
        if j.get("vorhanden"):
            continue
        e, v = ablage.get(mid) or {}, kopf.get(mid)
        if v is None and "references" not in e:
            out.append(f"{name}: Fadenangabe der Mail nicht gespeichert")
            continue
        v = v or {}
        bezug = " ".join(str(x or "") for x in (e.get("references"), v.get("references"), v.get("in_reply_to")))
        for r in _ID.findall(bezug.lower()):
            erste = ablage.get(r) or {}
            if r != mid and r in jobs and _kern(erste.get("betreff")) == _kern(e.get("betreff")):
                out.append(f"{name}: neuer Job für eine Antwort auf {jobs[r].get('kuerzel')}")
                break
    return out


def main() -> int:
    try:
        b = pruefe_probe() + pruefe_ablage()
    except Unlesbar as e:
        print(f"UNREADABLE: {e}")
        return 2
    for zeile in b:
        print(zeile)
    print(len(b))
    return 1 if b else 0


if __name__ == "__main__":
    sys.exit(main())
