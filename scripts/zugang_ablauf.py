"""Warn Lars before a credential with a fixed expiry runs out.

Three sources:

- config/zugaenge.yaml, for credentials whose expiry nobody can ask for.
- every GitHub token in ~/.moltrust_secrets, recognised by its prefix. GitHub
  names the expiry of the calling token in a response header, so a renewed or a
  new token is covered without an entry anywhere (ops ZUGANG-ABLAUF-1221).
- the stored LinkedIn token (app/linkedin_oauth.py), which carries its expiry.
  LinkedIn gives this app no refresh token, so only Lars can renew it, in the
  browser (ops DEFEKT-LINKEDIN-ABLAUF-1223).

For each credential it sends one Telegram message (art zugang-abgelaufen,
channel ALERTS) once VORLAUF_TAGE days or fewer are left, and one more from the
day of expiry on. What was sent is kept per credential and expiry date in
data/zugang_ablauf_gemeldet.json, so a missed run is made up by the next one
and an undelivered message is tried again. On every other day it prints one
line per credential with the days left. Runs daily from cron; the heartbeat
(data/zugang_ablauf_heartbeat.json) is `partial` when an expiry could not be
read. Names and dates are printed, never a value.

TLS certificates are not read here: app/tls_ablauf.py and the invariant
c-tls-restlaufzeit cover them.

    python3 scripts/zugang_ablauf.py              # today, sends
    python3 scripts/zugang_ablauf.py --trocken    # today, sends and writes nothing
    python3 scripts/zugang_ablauf.py --heute 2027-01-31   # the same for a date
    python3 scripts/zugang_ablauf.py --unter 5    # invariant: how many have fewer days left
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time

import requests
import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import entscheidungen, linkedin_oauth, notify  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REGISTER = os.path.join(ROOT, "config", "zugaenge.yaml")
SECRETS = os.path.expanduser("~/.moltrust_secrets")
DATEN = os.path.join(ROOT, "data")
VORLAUF_TAGE = 7

GITHUB_URL = "https://api.github.com/rate_limit"   # does not count against the limit
GITHUB_KOPF = "github-authentication-token-expiration"
GITHUB_TOKEN = re.compile(r"^(github_pat_|gh[pous]_)")
GITHUB_ERNEUERN = ("Auf GitHub unter Settings, Developer settings, Personal access tokens das "
                   "Token neu erzeugen und den Wert in ~/.moltrust_secrets auf dem Server unter "
                   "demselben Namen ersetzen. Wird es nicht mehr gebraucht: die Zeile dort entfernen.")

LINKEDIN_NAME = "LinkedIn-Token"


class Unlesbar(Exception):
    """An expiry that could not be read. The text carries no secret."""


def lesen(path: str = REGISTER) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        daten = yaml.safe_load(fh) or {}
    out = []
    for z in daten.get("zugaenge") or []:
        ablauf = z["ablauf"]
        if isinstance(ablauf, str):
            ablauf = dt.date.fromisoformat(ablauf)
        out.append({**z, "ablauf": ablauf})
    return out


def github_token(path: str = SECRETS) -> dict[str, str]:
    """{variable name: value} of every GitHub token in the secrets file."""
    out = {}
    with open(path, encoding="utf-8") as fh:
        for zeile in fh:
            name, eq, wert = zeile.strip().removeprefix("export ").partition("=")
            wert = wert.strip().strip("\"'")
            if eq and not name.startswith("#") and GITHUB_TOKEN.match(wert):
                out[name.strip()] = wert
    return out


def kopf_datum(kopf: str | None) -> dt.date | None:
    """'2027-02-02 05:55:49 UTC', or the same with an offset such as '+0100'."""
    if not kopf:
        return None
    try:
        t = dt.datetime.strptime(kopf.strip().replace(" UTC", " +0000"), "%Y-%m-%d %H:%M:%S %z")
    except ValueError:
        raise Unlesbar("GitHub nennt ein Ablaufdatum in unbekannter Form") from None
    return t.astimezone(dt.timezone.utc).date()


def github_ablauf(token: str, *, versuche: int = 3, pause: float = 5.0) -> dt.date | None:
    """The day (UTC) the token expires, None for a token without expiry."""
    grund = ""
    for n in range(versuche):
        if n:
            time.sleep(pause)
        try:
            r = requests.get(GITHUB_URL, timeout=20, allow_redirects=False,
                             headers={"Authorization": f"Bearer {token}",
                                      "Accept": "application/vnd.github+json"})
        except requests.RequestException as e:
            grund = f"GitHub nicht erreichbar ({type(e).__name__})"
            continue
        if r.status_code == 200:
            return kopf_datum(r.headers.get(GITHUB_KOPF))
        if r.status_code == 401:
            raise Unlesbar("GitHub lehnt das Token ab (HTTP 401), abgelaufen oder widerrufen")
        grund = f"GitHub antwortet mit HTTP {r.status_code}"
    raise Unlesbar(grund)


def linkedin_zugang() -> dict | None:
    """The stored LinkedIn token, or None when there is nothing for Lars to do:
    no token, or one that scripts/linkedin_auth_check.py renews by itself."""
    try:
        st = linkedin_oauth.status()
    except Exception as e:
        # Database, driver or a broken date. Whatever it is, the warnings for
        # the other credentials still go out and this one counts as unreadable.
        raise Unlesbar(f"Token-Speicher nicht erreichbar ({type(e).__name__})") from None
    if st["state"] == "unreadable":
        raise Unlesbar("der Token-Speicher lässt sich nicht öffnen")
    if st["state"] == "none" or st.get("refreshable"):
        return None
    if not st.get("access_expires_at"):
        raise Unlesbar("im gespeicherten Token steht kein Ablaufdatum")
    ablauf = dt.datetime.fromisoformat(st["access_expires_at"]).astimezone(dt.timezone.utc)
    return {"name": LINKEDIN_NAME, "beschreibung": "danach gehen keine Posts mehr über die LinkedIn-API",
            "ablauf": ablauf.date(), "erneuern": linkedin_oauth.REAUTH_STEPS,
            "befehl": linkedin_oauth.REAUTH_COMMAND,
            "optionen": {"A": "neu autorisiert", "B": "liegen lassen"}}


def sammeln(register: str, secrets: str, abrufen) -> tuple[list[dict], list[str], list[str]]:
    """(credentials with an expiry, names without one, 'name: reason' unreadable)."""
    zugaenge, ohne, unlesbar = lesen(register), [], []
    try:
        token = github_token(secrets)
    except OSError as e:
        token = {}
        unlesbar.append(f"Secrets-Datei: nicht lesbar ({type(e).__name__})")
    for name, wert in sorted(token.items()):
        try:
            ablauf = abrufen(wert)
        except Unlesbar as e:
            unlesbar.append(f"{name}: {e}")
            continue
        if ablauf is None:
            ohne.append(name)
        else:
            zugaenge.append({"name": name, "beschreibung": "GitHub-Token auf dem Server",
                             "ablauf": ablauf, "erneuern": GITHUB_ERNEUERN})
    try:
        linkedin = linkedin_zugang()
    except Unlesbar as e:
        unlesbar.append(f"{LINKEDIN_NAME}: {e}")
    else:
        zugaenge += [linkedin] if linkedin else []
    return sorted(zugaenge, key=lambda z: (z["ablauf"], z["name"])), ohne, unlesbar


def schluessel(z: dict) -> str:
    """Under which name the sent messages are kept: a new expiry starts over."""
    return f"{z['name']} {z['ablauf']}"


def stufe(z: dict, heute: dt.date) -> str | None:
    """Which of the two messages is due: 'vorlauf', 'ablauf' or none yet."""
    rest = (z["ablauf"] - heute).days
    if rest <= 0:
        return "ablauf"
    return "vorlauf" if rest <= VORLAUF_TAGE else None


def text(z: dict, heute: dt.date, antwort: str | None = None) -> str:
    """The message. `antwort` is the answer line from entscheidungen.einzelpunkt
    (ops MELD-RUECKKANAL); without it (a probe run, an unwritable register)
    the message keeps the old way through a Console tab. A `befehl` stands on a
    line of its own, to be copied; with it the message has the four lines a
    HANDELN message may have (app/notify.py, kurz_fassen)."""
    rest = (z["ablauf"] - heute).days
    if rest < 0:
        wann = "ist abgelaufen"
    elif rest == 0:
        wann = "läuft heute ab"
    else:
        wann = "läuft morgen ab" if rest == 1 else f"läuft in {rest} Tagen ab"
    return (f"{z['name']} {wann} ({z['ablauf']:%d.%m.%Y}): {z['beschreibung']}.\n"
            f"Erneuern: {' '.join(z['erneuern'].split())}\n"
            + (f"{z['befehl']}\n" if z.get("befehl") else "")
            + (antwort or "Antwort an einen Console-Tab, wenn er übernehmen soll."))


def gemeldet_lesen(path: str) -> dict:
    """What was sent, per '<name> <expiry>'. Unreadable counts as nothing sent:
    a second message costs less than none."""
    try:
        with open(path, encoding="utf-8") as fh:
            daten = json.load(fh)
    except (OSError, ValueError):
        return dict()
    return daten if isinstance(daten, dict) else dict()


def schreiben(path: str, daten: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(daten, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def zu_kurz(zugaenge: list[dict], unlesbar: list[str], heute: dt.date, tage: int) -> list[str]:
    kurz = [z for z in zugaenge if (z["ablauf"] - heute).days < tage]
    return [f"{z['name']}: noch {(z['ablauf'] - heute).days} Tage bis {z['ablauf']}"
            for z in kurz] + unlesbar


def main(argv=None, *, send=None, jetzt: dt.datetime | None = None, abrufen=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--heute", help="Datum YYYY-MM-DD; prüft nur, sendet nicht")
    ap.add_argument("--trocken", action="store_true",
                    help="prüft heute, sendet und schreibt nichts")
    ap.add_argument("--unter", type=int, metavar="TAGE",
                    help="zählt Zugänge mit weniger Resttagen und unlesbare, sendet nicht")
    ap.add_argument("--register", default=REGISTER)
    ap.add_argument("--secrets", default=SECRETS)
    ap.add_argument("--daten", default=DATEN, help="Verzeichnis für Heartbeat und Sendestand")
    a = ap.parse_args(argv)
    jetzt = jetzt or dt.datetime.now(dt.timezone.utc)
    heute = dt.date.fromisoformat(a.heute) if a.heute else jetzt.date()
    probe = bool(a.heute or a.trocken)
    send = send or notify.send_telegram
    zugaenge, ohne, unlesbar = sammeln(a.register, a.secrets, abrufen or github_ablauf)

    if a.unter is not None:
        befunde = zu_kurz(zugaenge, unlesbar, heute, a.unter)
        for zeile in befunde:
            print(zeile)
        print(len(befunde))
        return 1 if befunde else 0

    print(f"zugang ablauf: Lauf {jetzt:%Y-%m-%dT%H:%M:%SZ}, Stichtag {heute}")
    stand_pfad = os.path.join(a.daten, "zugang_ablauf_gemeldet.json")
    stand = gemeldet_lesen(stand_pfad)
    gesendet, stumm = 0, []
    for z in zugaenge:
        rest = (z["ablauf"] - heute).days
        s = stufe(z, heute)
        if s is None:
            print(f"{z['name']}: {rest} Tage bis {z['ablauf']}, nichts zu melden")
            continue
        if s in stand.get(schluessel(z), []):
            print(f"{z['name']}: {rest} Tage bis {z['ablauf']}, schon gemeldet")
            continue
        if probe:
            print(f"{z['name']}: würde melden — {text(z, heute).splitlines()[0]}")
            continue
        try:
            antwort = entscheidungen.einzelpunkt(
                "zugang-abgelaufen", text(z, heute).splitlines()[0],
                volltext=text(z, heute), optionen=z.get("optionen"), now=jetzt)
        except OSError:
            antwort = None   # register not writable: the message still goes out
        ok = send(text(z, heute, antwort), channel=notify.ALERTS, art="zugang-abgelaufen")
        print(f"{z['name']}: gemeldet ({'ok' if ok else 'nicht zugestellt'})")
        if not ok:
            stumm.append(z["name"])
            continue
        gesendet += 1
        stand[schluessel(z)] = [*stand.get(schluessel(z), []), s]
        schreiben(stand_pfad, stand)
    for name in ohne:
        print(f"{name}: ohne Ablaufdatum")
    for zeile in unlesbar:
        print(f"Ablauf nicht lesbar: {zeile}")

    # No names here: the supervise workflow prints the heartbeat into a public log.
    if zugaenge:
        detail = (f"{len(zugaenge)} Zugänge mit Ablaufdatum, nächster Termin "
                  f"{zugaenge[0]['ablauf']}, {gesendet} gemeldet")
    else:
        detail = "keine Zugänge mit Ablaufdatum gefunden"
    if unlesbar:
        detail += f", {len(unlesbar)} nicht lesbar"
    if stumm:
        detail += f", {len(stumm)} nicht zugestellt"
    status = "error" if stumm else "partial" if unlesbar else "ok"
    print(f"zugang ablauf: {status}: {detail}")
    if not probe:
        schreiben(os.path.join(a.daten, "zugang_ablauf_heartbeat.json"),
                  dict(timestamp=jetzt.isoformat(timespec="seconds"), status=status, detail=detail))
    return notify.MUTE_EXIT_CODE if stumm else 0


if __name__ == "__main__":
    sys.exit(main())
