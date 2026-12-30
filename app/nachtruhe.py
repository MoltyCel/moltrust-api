"""Quiet hours for Telegram (ops VORSCHLAG-BREMSE-1224).

Lars, 24.12.2026 01:17 MEZ: between 22:00 and 07:00 local time (Zurich, daylight
saving included) only an outage, money or a security incident reaches him at
once. Everything else is there at 08:00. The Mac follows the same rule in
moltrust-security ops/tg-senden.py.

app/notify.py asks grund() for every message it is about to post. Without a
reason the message goes into a queue on disk (halten()) and the sender is told
it was handled, so it neither retries nor logs a failure. scripts/endpoint_probe.py
runs every five minutes and calls zustellen(): from 08:00 on the queue goes out,
plain messages together as one, a draft on its own: its buttons act on that one
message, and the line Lars copies to release a social draft has to stay
copyable. An entry leaves the queue only after Telegram
took it.

Which kinds pass at night is a column of the table in app/meldungsarten.py. Two
more ways through: a message that starts a line with "DRINGEND Ausfall:" (or Geld,
Sicherheitsvorfall), for senders outside the repository, and an answer to
something Lars just did (reply_to): he is awake, and a bot that keeps silent
after a button press looks broken.

An image (the one of a social draft) follows the same rule as a text and is
held in the queue with its bytes: image and text belong together. While it has
not gone out, the text that names its draft waits too.

A queue that cannot be written holds nothing back: the message goes out at once.
"""
from __future__ import annotations

import base64
import contextlib
import datetime as dt
import fcntl
import html
import json
import logging
import os
import re
import time
from zoneinfo import ZoneInfo

_logger = logging.getLogger("moltrust.nachtruhe")

ZONE = ZoneInfo("Europe/Zurich")
NACHT_AB, NACHT_BIS, ZUSTELLEN_AB = 22, 7, 8
# Drafts without buttons (app/social_drafts.py). Joined with others they can run
# over one Telegram message, and a cut inside <pre> shows Lars the tags as text.
# A mail card may take several messages and only the last one has buttons (ops
# MAIL-AGENT-KARTE-1230); its parts have to stay in order and apart.
EINZELN = ("social-entwurf", "mail-entwurf")
_VORSCHLAG = re.compile(r"\bVorschlag ([0-9a-f]{12})\b")
DRINGEND = re.compile(r"^[ \t]*(?:[-!] ?)?DRINGEND (Ausfall|Geld|Sicherheitsvorfall)\b *[:,]", re.M)


def jetzt() -> dt.datetime:
    """Now in UTC. Tests set MOLTRUST_NACHTRUHE_JETZT (tests/conftest.py), or
    every test that sends would depend on the hour it runs at."""
    fest = os.environ.get("MOLTRUST_NACHTRUHE_JETZT", "").strip()
    if fest:
        return dt.datetime.fromisoformat(fest.replace("Z", "+00:00"))
    return dt.datetime.now(dt.timezone.utc)


def ist_nacht(now: dt.datetime | None = None) -> bool:
    h = (now or jetzt()).astimezone(ZONE).hour
    return h >= NACHT_AB or h < NACHT_BIS


def grund(art: str, text: str, *, antwort: bool = False) -> str:
    """Why this message may go out at night; empty when it has to wait."""
    from app import meldungsarten
    m = DRINGEND.search(text or "")
    if m:
        return m.group(1)
    if antwort:
        return "Antwort an Lars"
    return meldungsarten.nachts(art)


# ── The queue ──

def _verzeichnis() -> str:
    return (os.environ.get("MOLTRUST_NOTIFY_STATE_DIR", "").strip()
            or os.path.expanduser("~/selftest"))


def pfad() -> str:
    return os.path.join(_verzeichnis(), "nachtpost.jsonl")


@contextlib.contextmanager
def _sperre():
    os.makedirs(_verzeichnis(), exist_ok=True)
    with open(pfad() + ".lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def lesen() -> list[dict]:
    """Held messages, oldest first. A line that cannot be read is delivered as
    raw text rather than dropped."""
    try:
        with open(pfad(), encoding="utf-8") as fh:
            zeilen = [z for z in fh.read().split("\n") if z.strip()]
    except FileNotFoundError:
        return []
    out = []
    for n, z in enumerate(zeilen):
        try:
            d = json.loads(z)
            d["id"], d["ts"], d["text"], d["kanal"]
        except (ValueError, KeyError, TypeError):
            d = {"id": -1 - n, "ts": "", "kanal": "alerts", "art": "?", "text": z[:1000], "roh": z}
        out.append(d)
    return out


def halten(*, kanal: str, art: str, text: str, parse_mode: str | None,
           reply_markup: dict | None, bild: bytes | None = None) -> int | None:
    """Queue one message; with `bild` it is an image and `text` its caption.
    Returns a negative stand-in for the message id, None when the queue cannot
    be written. Telegram ids are positive, so a caller that keeps the id can
    never edit a foreign message with it."""
    d = {"id": -time.time_ns() // 1000, "ts": jetzt().isoformat(timespec="seconds"),
         "kanal": kanal, "art": art, "text": text, "parse_mode": parse_mode,
         "reply_markup": reply_markup}
    if bild is not None:
        d["bild"] = base64.b64encode(bild).decode("ascii")
    try:
        with _sperre():
            with open(pfad(), "a", encoding="utf-8") as fh:
                fh.write(json.dumps(d, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(pfad(), 0o600)
    except OSError as e:
        _logger.warning("nachtruhe: queue not writable (%s), message goes out now",
                        type(e).__name__)
        return None
    return d["id"]


def _entfernen(weg: list[dict]) -> None:
    schluessel = {d.get("roh") or d["id"] for d in weg}
    with _sperre():
        rest = [d for d in lesen() if (d.get("roh") or d["id"]) not in schluessel]
        neu = pfad() + ".neu"
        with open(neu, "w", encoding="utf-8") as fh:
            for d in rest:
                fh.write((d.get("roh") or json.dumps(d, ensure_ascii=False)) + "\n")
        os.chmod(neu, 0o600)
        os.replace(neu, pfad())


# ── 08:00 ──

def _knopf(d: dict, praefix: str) -> str | None:
    """The part after the last "|" of the first button with this prefix."""
    for zeile in (d.get("reply_markup") or {}).get("inline_keyboard") or []:
        for k in zeile:
            daten = str(k.get("callback_data") or "")
            if daten.startswith(praefix):
                return daten.rsplit("|", 1)[-1]
    return None


def _noch_offen(d: dict) -> bool:
    """False for a mail draft that was settled during the night: Lars answered
    the mail himself. Anything unreadable counts as open."""
    if d.get("art") != "mail-entwurf":
        return True
    try:
        from agents import mail_agent
        alle = mail_agent._lesen_json(mail_agent.VORSCHLAEGE)
        vid = _knopf(d, mail_agent.PREFIX)
        if vid is None and (m := _VORSCHLAG.search(d["text"][:1500])):
            # A part without buttons names its card in the heading.
            vid = next((x for x in alle if x.startswith(m.group(1))), None)
        v = alle.get(vid)
        return v is None or v.get("status") in ("offen", "wartet", "spaeter")
    except Exception as e:  # noqa: BLE001 - a broken lookup must not drop a draft
        _logger.warning("nachtruhe: mail draft state unreadable: %s", type(e).__name__)
        return True


def _nummer_nachtragen(d: dict, message_id: int | None) -> None:
    """Give the sender the real id for the stand-in, where it uses the id later:
    a reply to a LinkedIn draft is matched by it, a mail draft is edited by it."""
    if not message_id:
        return
    try:
        if d.get("art") == "linkedin-entwurf":
            from agents import linkedin_post
            from app import notify
            key = _knopf(d, "li|")
            if key:
                linkedin_post.note_message(key, message_id, notify.chat_id_for(d["kanal"]))
        elif d.get("art") == "mail-entwurf":
            from agents import mail_agent
            vid = _knopf(d, mail_agent.PREFIX)
            with mail_agent._vorschlaege_gesperrt() as alle:
                if vid in alle:
                    alle[vid]["telegram_message_id"] = message_id
    except Exception as e:  # noqa: BLE001 - the message is out; only the link is missing
        _logger.warning("nachtruhe: id not handed back to %s: %s", d.get("art"), type(e).__name__)


def _uhr(d: dict) -> str:
    try:
        return dt.datetime.fromisoformat(d["ts"]).astimezone(ZONE).strftime("%H:%M")
    except (ValueError, KeyError):
        return "ohne Zeit"


def _einzeln(d: dict) -> bool:
    return bool(d.get("reply_markup") or d.get("bild")) or d.get("art") in EINZELN


def uebersicht(eintraege: list[dict]) -> str:
    """One HTML message for everything that is not a draft."""
    teile = [f"<b>Tagesübersicht Server</b>, über Nacht zurückgehalten ({len(eintraege)}):"]
    for d in eintraege:
        text = d["text"] if d.get("parse_mode") == "HTML" else html.escape(d["text"])
        teile.append(f"\n<b>{_uhr(d)}</b> {text}")
    return "\n".join(teile)


def zustellen(now: dt.datetime | None = None) -> int:
    """Deliver the queue between 08:00 and 22:00. Returns how many entries left it."""
    from app import notify
    now = now or jetzt()
    ort = now.astimezone(ZONE)
    if ist_nacht(now) or ort.hour < ZUSTELLEN_AB:
        return 0
    offen = lesen()
    if not offen:
        return 0
    weg = [d for d in offen if not _noch_offen(d)]
    for d in weg:
        _logger.info("nachtruhe: %s settled during the night, not sent", d.get("art"))
    offen = [d for d in offen if d not in weg]
    # One overview per chat: the four channels may share one chat or not.
    je_chat: dict[str, list[dict]] = {}
    for d in offen:
        if not _einzeln(d):
            je_chat.setdefault(notify.chat_id_for(d["kanal"]), []).append(d)
    for gruppe in je_chat.values():
        if notify.nachtpost_senden(uebersicht(gruppe), channel=gruppe[0]["kanal"], art="nachtpost",
                                   parse_mode="HTML")[0]:
            weg += gruppe
    ohne_bild: list[str] = []      # drafts whose image did not go out in this run
    for d in offen:
        if not _einzeln(d) or any(nummer in d["text"] for nummer in ohne_bild):
            continue
        bild = base64.b64decode(d["bild"]) if d.get("bild") else None
        ok, mid = notify.nachtpost_senden(d["text"], channel=d["kanal"], art="nachtpost",
                                          parse_mode=d.get("parse_mode"), reply_markup=d.get("reply_markup"),
                                          bild=bild)
        if ok:
            weg.append(d)
            _nummer_nachtragen(d, mid)
        elif bild is not None:
            ohne_bild.append(d["text"].split()[-1])     # "Bild zu BEITRAG-..."
    if weg:
        _entfernen(weg)
    return len(weg)


def ueberfaellig(now: dt.datetime | None = None) -> list[dict]:
    """Entries that should have gone out at the last 08:00 and did not. Half an
    hour of grace: the probe runs every five minutes, Telegram may be down."""
    now = now or jetzt()
    ort = now.astimezone(ZONE)
    termin = ort.replace(hour=ZUSTELLEN_AB, minute=0, second=0, microsecond=0)
    if ort < termin + dt.timedelta(minutes=30):
        termin -= dt.timedelta(days=1)
    out = []
    for d in lesen():
        try:
            if dt.datetime.fromisoformat(d["ts"]) < termin:
                out.append(d)
        except ValueError:
            out.append(d)
    return out
