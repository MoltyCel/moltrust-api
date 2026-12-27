"""One-off: write the drafts again that the scan blocked since 22.12.2026 (ops MAIL-VORLAGEN-1227).

Every draft of the mail agent from 22.12. to 27.12.2026 was blocked and offered
as it was. agents/mail_agent.py now writes a blocked draft again; this module
runs the old cases through that code once, a few per 15-minute run:

- still open: a new version in place of the old one, after a fresh thread
  check, offered on Telegram like any new draft;
- answered or withdrawn: written and scanned only, to see whether the new code
  gets a draft through. Nothing is stored or offered but the outcome.

The outcome per case goes to data/mail_agent/nachlauf-1227.json: result, blocking
rules per version, offered or not. No text, no address. A case that is in the
file is never run again; when all are in it, the step does nothing. It can be
removed once the job is closed.
"""
from __future__ import annotations

import contextlib
import logging
import os

from agents import mail_agent as MA

log = logging.getLogger("mail_agent")

DATEI = "nachlauf-1227.json"
SEIT = "2026-12-22T00:00:00+00:00"
JE_LAUF = 3             # up to three model calls each; a run has fifteen minutes
VERSUCHE = 3            # tries after a technical failure
OFFEN = ("offen", "wartet", "spaeter")


def faelle(d: dict) -> list[str]:
    """Blocked drafts made before the rewrite existed (they lack "versuche"), oldest first."""
    return sorted((vid for vid, v in d.items()
                   if v.get("entwurf") and not v.get("scan_ok") and "versuche" not in v
                   and not v.get("probe") and v.get("status") != "ersetzt"
                   and (v.get("erstellt_at") or "") >= SEIT),
                  key=lambda vid: d[vid]["erstellt_at"])


def _nur_pruefen(v: dict, *, env, modell, kb, hausregeln, scan, imap) -> dict | None:
    """Draft and scan for a settled mail, with the thread record of its time. Stores nothing."""
    konto = next((k for k in MA.KONTEN if k.name == v.get("konto")), None)
    pw = MA.passwort(konto, env) if konto else ""
    if not pw:
        return None
    c = imap(konto, pw)
    try:
        MA._sel(c, "INBOX")
        roh = MA._hole(c, v["uid"])
        mail = MA.zerlegen(roh, konto, "INBOX", v["uid"]) if roh else None
        if mail is None or mail.message_id != v.get("message_id"):
            return None
        vor = MA.vormails(c, "INBOX", mail, konto)
    finally:
        with contextlib.suppress(Exception):
            c.logout()
    e = MA.Einordnung(v["prioritaet"], v["kategorie"], v["begruendung"], v["kurzfassung"],
                      v["sprache"], True, v["quelle"])
    return MA.entwurf_geprueft(mail, e, modell, faden=v.get("faden"), kb=kb, scan=scan, vormails=vor,
                               hausregeln=hausregeln)


def _ein_fall(vid: str, v: dict, *, env, modell, kb, hausregeln, scan, imap, neu_fn) -> dict | None:
    """The outcome of one case, or None when it could not be run."""
    neu_id = None
    if v.get("status") in OFFEN:
        neu_id = neu_fn(vid, "", env=env, modell=modell, scan=scan, imap=imap)
    d = MA._lesen_json(MA.VORSCHLAEGE)
    if neu_id:
        felder = d[neu_id]
    elif (d.get(vid) or {}).get("status") in OFFEN:
        return None             # model, mailbox or thread check failed: next run
    else:
        felder = _nur_pruefen(v, env=env, modell=modell, kb=kb, hausregeln=hausregeln, scan=scan, imap=imap)
        if not felder:
            return None
    return {"ergebnis": "PASS" if felder["scan_ok"] else "BLOCKED",
            "regeln": [", ".join(x) or "bestanden" for x in felder["versuche"]],
            "angeboten": bool(neu_id and felder.get("angeboten_at")), "neu": neu_id,
            "status_alt": v.get("status"), "status_neu": (d.get(vid) or {}).get("status")}


def schritt(*, env=None, modell=None, scan=None, imap=None, kb_laden=None, neu_fn=None) -> str:
    """Run the next cases. Returns one line for the heartbeat, "" when there is nothing to do."""
    from app import nachtruhe
    d = MA._lesen_json(MA.VORSCHLAEGE)
    stand = MA._lesen_json(DATEI)
    erledigt = stand.setdefault("faelle", {})
    technik = stand.setdefault("technik", {})
    offen = [vid for vid in faelle(d) if vid not in erledigt and technik.get(vid, 0) < VERSUCHE]
    if not offen or nachtruhe.ist_nacht():
        return ""
    env = os.environ if env is None else env
    modell = modell or MA._modell_aus_env()
    imap = imap or MA._imap
    kb = (kb_laden or MA._kb_laden)()
    hausregeln = MA.sprachregeln_laden(MA.GitHub(env))
    for vid in offen[:JE_LAUF]:
        try:
            erg = _ein_fall(vid, d[vid], env=env, modell=modell, kb=kb, hausregeln=hausregeln, scan=scan,
                            imap=imap, neu_fn=neu_fn or MA.neue_fassung)
        except Exception as ex:
            log.warning(f"follow-up case {vid[:12]}: {type(ex).__name__}")
            erg = None
        if erg:
            erledigt[vid] = dict(erg, ts=MA._iso(), erstellt_at=d[vid]["erstellt_at"])
        else:
            technik[vid] = technik.get(vid, 0) + 1
        MA._schreiben_json(DATEI, stand)
    return f"Nachlauf 1227: {len(erledigt)} alte Entwürfe geprüft"
