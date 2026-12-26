"""The mail agent posts into the one issue that carries the coordination label.

Until 23.12.2026 agents/mail_agent.py held the number 31. The coordination
moves to a new issue at 2000 comments; from then on every security report and
defect job of the agent would have gone into the archive (ops
FIX-MAILAGENT-ISSUE-1223).

Three parts, one line per finding:

1. Probe: the deployed kommentar(), _job_posten() and Abgleich run against a
   GitHub double whose coordination issue has a made-up number. A number fixed
   in the code again does not follow it.
2. Label: exactly one open issue carries it, read live with the agent's token.
3. Records: no stored comment link made since the active issue opened points to
   another issue. This half does not depend on the posting code.

The last line is the count. UNREADABLE when GitHub does not answer or the
token is missing, never 0. Nothing is posted.
"""
from __future__ import annotations

import datetime as dt
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agents import mail_agent as MA  # noqa: E402

PROBE_NEU, PROBE_ALT = 900002, 900001
# Links the old code wrote before this fix was deployed are no finding: the
# issue moved on 23.12.2026, and until the deploy the agent posted into #31.
AB = dt.datetime(2026, 12, 28, tzinfo=dt.timezone.utc)
# A post that read the label just before a move still ends in the old issue.
KULANZ = dt.timedelta(minutes=5)
_LINK = re.compile(r"/issues/(\d+)#issuecomment")


def _zeit(s) -> dt.datetime | None:
    try:
        t = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


class ProbeGitHub:
    """Answers like GitHub right after a move; records where the agent posts and reads."""

    token = "probe"  # nosec B105 - no credential, the double never leaves the process

    def __init__(self):
        jetzt = dt.datetime.now(dt.timezone.utc)
        self.neu = {"number": PROBE_NEU, "created_at": jetzt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "title": f"Ops-Koordination (Fortsetzung von #{PROBE_ALT}, dort 2000 Kommentare)", "body": ""}
        self.alt = {"number": PROBE_ALT, "created_at": "2026-01-01T00:00:00Z", "title": "", "body": ""}
        self.posts: list[str] = []
        self.gelesen: list[str] = []

    def anfrage(self, methode, pfad, *, json_body=None, params=None, roh=False):
        if methode == "POST":
            self.posts.append(pfad)
            return 201, {"html_url": "probe"}
        if pfad.endswith("/issues"):
            return 200, [self.neu] if (params or {}).get("labels") == MA.KOORD_LABEL else []
        if pfad.endswith("/comments"):
            self.gelesen.append(pfad)
            return 200, []
        return 200, self.neu if pfad.endswith(f"/{PROBE_NEU}") else self.alt


def pruefe_probe() -> list[str]:
    basis = f"/repos/{MA.SICHERHEIT_REPO}/issues"
    out = []
    for name, post in (("Kommentar", lambda g: MA.kommentar(f"{MA.KOMMENTAR_PREFIX} Probe", g)),
                       ("Defekt-Job", lambda g: MA._job_posten("Neuer Job: DEFEKT-PROBE-1223 (Probe)", g))):
        g = ProbeGitHub()
        post(g)
        fremd = [p for p in g.posts if not p.startswith(f"{basis}/{PROBE_NEU}/")]
        if fremd or not g.posts:
            out.append(f"Probe {name}: ging an {fremd or 'kein Issue'}, erwartet #{PROBE_NEU}")
    g = ProbeGitHub()
    MA.Abgleich(g).kommentare()
    soll = [f"{basis}/{PROBE_ALT}/comments", f"{basis}/{PROBE_NEU}/comments"]
    if g.gelesen != soll:
        out.append(f"Probe Suche: las {g.gelesen}, erwartet #{PROBE_ALT} und #{PROBE_NEU}")
    return out


def pruefe_ablage(aktiv: dict) -> list[str]:
    """Stored comment links since the active issue opened that name another issue."""
    offen_seit = _zeit(aktiv.get("created_at"))
    if offen_seit is None:
        raise MA.KoordFehler("Koordinationsissue ohne Anlagezeit")
    ab = max(offen_seit + KULANZ, AB)
    links = [(f"Defekt-Job {j.get('kuerzel')}", j.get("kommentar"), j.get("ts"))
             for j in MA._lesen_json(MA.DEFEKT_JOBS).values()]
    links += [(f"Vorschlag {vid[:12]}", v.get("chat_kommentar"), v.get("chat_at"))
              for vid, v in MA._lesen_json(MA.VORSCHLAEGE).items()]
    out = []
    for name, url, ts in links:
        m, t = _LINK.search(str(url or "")), _zeit(ts)
        if m and t and t >= ab and int(m.group(1)) != int(aktiv["number"]):
            out.append(f"{name}: Kommentar in #{m.group(1)} ({str(ts)[:16]}), aktiv ist #{aktiv['number']}")
    return out


def befunde(gh) -> list[str]:
    out = pruefe_probe()
    try:
        aktiv = MA.koord_issue(gh)
    except MA.KoordUnklar as e:
        return out + [str(e)]
    return out + pruefe_ablage(aktiv)


def main() -> int:
    gh = MA.GitHub()
    if not gh.token:
        print(f"UNREADABLE: {MA.MAIL_TOKEN_VAR} fehlt")
        return 2
    try:
        b = befunde(gh)
    except MA.KoordFehler as e:
        print(f"UNREADABLE: {e}")
        return 2
    for zeile in b:
        print(zeile)
    print(len(b))
    return 1 if b else 0


if __name__ == "__main__":
    sys.exit(main())
