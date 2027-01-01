#!/usr/bin/env python3
"""The weekly registration rounds on taskmarket (ops AGENTS-LAUFEND-1229).

    python3 scripts/agents_woche.py lines                 # digest lines, read only
    python3 scripts/agents_woche.py report agents-w01     # JSON per entry, read only
    python3 scripts/agents_woche.py payouts               # addresses paid twice, read only
    python3 scripts/agents_woche.py create agents-w01     # checks and command, pays nothing
    python3 scripts/agents_woche.py create agents-w01 --pay

One round is a taskmarket campaign of `BUDGET_UNITS` entries at
`UNIT_PRICE_USDC`. The rule per entry is the one of the AGENTS-1000 round
(scripts/agents1000_runde.py) with one condition added: API-key calls on at
least `MIN_CALL_DAYS` different UTC days inside the same call window. The
AGENTS-1000 rounds asked for one call, and an agent that calls once and never
returns met them.

An entry whose call window is still open is neither valid nor rejected. It
reads `offen` and keeps its unit, on the market as well.

Limits (Lars, 28.12.2026): one round per week, at most `MAX_ROUNDS` rounds and
`MAX_TOTAL_USDC` together. `create` reads the book and refuses a round that
breaks one of them, and it refuses when the pre-check of the text is not green.
With --pay it runs the CLI through scripts/taskmarket_pay.py, which books the
escrow in the same step. That call signs with the escrow wallet: Lars runs it.

`lines` counts, per round that stands in the book:

    entries    entries on the market
    valid      entries that meet every condition
    rejected   entries that fail one, by reason; decided by our rule, whether
               or not the market has been told yet
    open       entries whose call window is still open
    returned   registrations with this round's source that called on at least
               two different days, whether or not they entered
    after day 7  registrations that called after their call window, out of
               those whose window has closed
    paid       settled entries times the unit price, and the escrow

A market or database that does not answer costs that round its line and says
so. It never prints a zero for something it could not read.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from scripts import agents1000_runde as A  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent

#: Start of every weekly source. app/sql/registry_export.sql lists it under
#: paid_rounds, so these registrations stand in the bucket bounty.
ROUND_PREFIX = "agents-w0"
#: Rounds released by Lars on 28.12.2026. A fifth needs a new decision.
MAX_ROUNDS = 4
#: The sources, one per round.
ROUNDS = tuple(f"{ROUND_PREFIX}{n}" for n in range(1, MAX_ROUNDS + 1))
#: Price of one valid entry.
UNIT_PRICE_USDC = Decimal("0.05")
#: Units per round.
BUDGET_UNITS = 50
#: Escrow of all rounds together.
MAX_TOTAL_USDC = Decimal("10.00")
#: Days between two rounds.
DAYS_BETWEEN_ROUNDS = 7
#: Different UTC days with an API-key call inside the call window.
MIN_CALL_DAYS = 2
#: Hours in which the market takes entries.
DURATION_HOURS = 168
#: Hours after that in which we can still settle. A worker that registers just
#: before the end has its whole call window left, and the market's default of
#: 168 would end with it.
DECISION_WINDOW_HOURS = 240
CLI_VERSION = "1.85.0"

KEIN_ZWEITER_TAG = "kein_zweiter_tag"

# Short words for the digest, one per refusal class.
LABEL = {
    "artefakt_ungueltig": "no usable artifact",
    "nicht_registriert": "not registered with the source",
    "widerrufen": "revoked",
    "kein_credential": "no credential",
    "kein_aufruf": "no call",
    KEIN_ZWEITER_TAG: "no second day",
    "test": "test",
    "schluessel_doppelt": "key used twice",
    "did_doppelt": "DID used twice",
    "auszahlung_doppelt": "payout address used twice",
    "betreiber_voll": "operator full",
    "betreiber_ausgeschlossen": "excluded",
    "eigene_adresse": "own address",
}


def klassen(runde: str) -> dict:
    """The refusal classes of a weekly round, with the words the text owes."""
    raus = dict(A.KLASSEN)
    raus["nicht_registriert"] = dict(
        raus["nicht_registriert"], im_text=[r"register-pop", rf"source {re.escape(runde)}\b"])
    raus[KEIN_ZWEITER_TAG] = {
        "text": f"API-key calls on fewer than {MIN_CALL_DAYS} different UTC days",
        "im_text": [r"on two different UTC days"],
    }
    return raus


def messwerte() -> list:
    """The figures the public text may name, each with its source line (H2)."""
    quelle = pathlib.Path(__file__).read_text(encoding="utf-8").splitlines()

    def zeile(name):
        for i, z in enumerate(quelle, 1):
            if z.startswith(f"{name} ="):
                return f"scripts/agents_woche.py:{i}"
        return "scripts/agents_woche.py"

    # Window and operator limit are the ones of the AGENTS-1000 round.
    uebernommen = [m for m in A.messwerte() if "usdc" not in m["einheit"]]
    return uebernommen + [
        {"wert": UNIT_PRICE_USDC, "einheit": ("usdc",), "quelle": zeile("UNIT_PRICE_USDC")},
        {"wert": Decimal(MIN_CALL_DAYS), "einheit": ("different",), "quelle": zeile("MIN_CALL_DAYS")},
    ]


# --- the rule ------------------------------------------------------------------

def grund_fuer(runde: str):
    """The condition check of one round: the AGENTS-1000 rule with this
    round's source, then the second day."""
    def grund(eintrag, register, ausgeschlossen):
        klasse = A.grund(eintrag, register, ausgeschlossen, source=runde)
        if klasse is None and int(register.get("call_days") or 0) < MIN_CALL_DAYS:
            return KEIN_ZWEITER_TAG
        return klasse
    return grund


def ergebnis(runde: str, eintraege, register: dict, **kw) -> dict:
    """Counts and rows of one round, all from one evaluation."""
    zeilen = A.auswertung(eintraege, register, einheiten=BUDGET_UNITS, grund_fn=grund_fuer(runde),
                          wartbar=("kein_aufruf", KEIN_ZWEITER_TAG), **kw)
    absagen: dict[str, int] = {}
    for z in zeilen:
        if z["entscheidung"] == "reject":
            absagen[z["klasse"]] = absagen.get(z["klasse"], 0) + 1
    return {"source": runde, "eintraege": len(zeilen),
            "gueltig": sum(1 for z in zeilen if z["entscheidung"] in ("settle", "wartet")),
            "offen": sum(1 for z in zeilen if z["entscheidung"] == "offen"),
            "absagen_je_klasse": absagen, "zeilen": zeilen}


# --- database --------------------------------------------------------------------

# One JSON document per registration. The window is the one of Q_ROUND_COHORT in
# scripts/wm3_growth.py. usage_daily_keys holds one row per UTC day and key, so
# two keys on one day are one day.
Q_REGISTER = """
SELECT json_build_object(
  'did', a.did, 'source', s.source, 'public_key', a.public_key_hex,
  'revoked', a.revoked_at IS NOT NULL, 'platform', a.platform,
  'agent_type', a.agent_type, 'display_name', a.display_name,
  'credentials', (SELECT count(*) FROM credentials c WHERE c.subject_did = a.did),
  'call_days', (SELECT count(DISTINCT k.day) FROM usage_daily_keys k
                 WHERE k.did = a.did AND k.day >= a.created_at::date
                   AND k.day <= (a.created_at + interval '7 days')::date),
  'late_days', (SELECT count(DISTINCT k.day) FROM usage_daily_keys k
                 WHERE k.did = a.did
                   AND k.day > (a.created_at + interval '7 days')::date),
  'window_closed', CURRENT_DATE > (a.created_at + interval '7 days')::date)
  FROM agents a JOIN agent_source s ON s.did = a.did
 WHERE starts_with(s.source, 'agents-w0')"""

Q_BUCH = """
SELECT json_build_object('purpose', purpose, 'usdc', usdc::text, 'state', state,
                         'spent_at', spent_at::date)
  FROM pool_spend
 WHERE pool = 'taskmarket' AND starts_with(purpose, 'agents-w0')
 ORDER BY id"""


def dokumente(run, sql: str) -> list[dict]:
    """The rows of a query that selects one JSON document each. psql_rows cuts
    at '|', and a display name may hold one."""
    return [json.loads("|".join(zeile)) for zeile in run(sql)]


def register_lesen(run) -> dict:
    raus = {}
    for d in dokumente(run, Q_REGISTER):
        d["call_in_window"] = d["call_days"] > 0
        raus[d["did"]] = d
    return raus


def buch_je_runde(buch: list[dict]) -> dict:
    """{round: [rows]} in the order of the book."""
    raus: dict[str, list] = {}
    for z in buch:
        raus.setdefault(z["purpose"].split(" ", 1)[0], []).append(z)
    return raus


def aufgabe(zeilen: list[dict]) -> str | None:
    """The task of a round, from the purpose scripts/taskmarket_pay.py wrote."""
    for z in zeilen:
        m = re.search(r"\(Escrow, (0x[0-9a-fA-F]{64})\b", z["purpose"])
        if m:
            return m.group(1).lower()
    return None


# --- market ------------------------------------------------------------------------

# GET /tasks/{taskId}, /campaign/entries and /campaign/entries/{worker}/manifest,
# https://api.taskmarket.dev/openapi.json, read on 29.12.2026: no login, at most
# 100 entries per page.
MARKET = "https://api.taskmarket.dev/api/tasks/"
#: Where the market keeps the files of an entry. An address elsewhere is not opened.
FILE_HOST = ".r2.cloudflarestorage.com"
MAX_PAGES = 40
MAX_FILE_BYTES = 64 * 1024
MAX_ANSWER_BYTES = 8 * 1024 * 1024
_ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")


class MarketUnreadable(RuntimeError):
    """The market did not give a complete answer."""


class AnswerTooLarge(ValueError):
    """More bytes than the caller allows."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def holen(url: str, grenze: int = MAX_ANSWER_BYTES):
    """One JSON answer from the market or its file store, size limited."""
    teile = urllib.parse.urlsplit(url)
    if not (url.startswith(MARKET) or (teile.scheme == "https" and teile.port is None
                                       and (teile.hostname or "").endswith(FILE_HOST))):
        raise MarketUnreadable("address outside the market")
    req = urllib.request.Request(url, headers={"User-Agent": "campaign-reader/1.0"})
    for versuch in range(4):
        try:
            with _OPENER.open(req, timeout=20) as r:  # nosec B310 - https, host checked above
                roh = r.read(grenze + 1)
            if len(roh) > grenze:
                raise AnswerTooLarge(url.split("?", 1)[0])
            return json.loads(roh)
        except urllib.error.HTTPError as e:
            if e.code != 429 and e.code < 500:
                raise MarketUnreadable(f"HTTP {e.code}") from e
        except OSError:
            pass  # asked again below; the last attempt ends in the raise
        time.sleep(2 * (versuch + 1))
    raise MarketUnreadable("no answer")


def artefakt_lesen(task: str, worker: str, holen_fn=holen):
    """The entry's JSON artifact, or None when it carries none that is JSON.
    A market that does not answer raises: that is not an invalid entry."""
    if not _ADDRESS.match(worker or ""):
        raise MarketUnreadable("entry without a worker address")
    m = holen_fn(f"{MARKET}{task}/campaign/entries/{worker}/manifest")
    for a in m["artifacts"]:
        kandidat = a.get("details")
        if not (isinstance(kandidat, dict) and "did" in kandidat) and a.get("downloadUrl"):
            try:
                kandidat = holen_fn(a["downloadUrl"], MAX_FILE_BYTES)
            except (ValueError, RecursionError):
                continue  # too large or not JSON: the worker's file, not our reading
        if isinstance(kandidat, dict) and "did" in kandidat:
            return kandidat
    return None


def eintraege_lesen(task: str, holen_fn=holen) -> tuple[dict, list[dict]]:
    """(campaign, entries as the market lists them). Raises unless every entry was seen."""
    kampagne = holen_fn(MARKET + task)["campaign"]
    roh, cursor = [], None
    for _ in range(MAX_PAGES):
        seite = holen_fn(f"{MARKET}{task}/campaign/entries?limit=100&order=asc"
                         + (f"&cursor={urllib.parse.quote(cursor)}" if cursor else ""))
        roh += seite["entries"]
        if not seite["hasMore"]:
            break
        cursor = seite["nextCursor"]
    else:
        raise MarketUnreadable("page limit reached")
    if len(roh) < int(kampagne["enteredCount"]):
        raise MarketUnreadable(f"{len(roh)} of {kampagne['enteredCount']} entries")
    return kampagne, roh


def markt_lesen(task: str, holen_fn=holen) -> tuple[dict, list[dict]]:
    """(campaign, entries with their artifact)."""
    kampagne, roh = eintraege_lesen(task, holen_fn)
    # Two requests per entry: one after the other took 61 s for 50 entries.
    with ThreadPoolExecutor(max_workers=4) as pool:
        artefakte = list(pool.map(lambda e: artefakt_lesen(task, e["worker"], holen_fn), roh))
    return kampagne, [{"worker": e["worker"], "payout": e["payout"], "entered_at": e["enteredAt"],
                       "markt": e["state"], "artefakt": a} for e, a in zip(roh, artefakte)]


# --- one round, read once -----------------------------------------------------------

def lesen(runde: str, buch: list[dict], register: dict, markt=markt_lesen) -> dict:
    """Everything the digest and the report say about one round."""
    eigene = [r for r in register.values() if r["source"] == runde]
    zu = [r for r in eigene if r["window_closed"]]
    aus = {"runde": runde, "task": aufgabe(buch),
           "escrow_usdc": str(sum((Decimal(z["usdc"]) for z in buch), Decimal(0))),
           "registriert": len(eigene),
           "wiedergekehrt": sum(1 for r in eigene if r["call_days"] >= MIN_CALL_DAYS),
           "fenster_zu": len(zu), "nach_tag_7": sum(1 for r in zu if r["late_days"] > 0)}
    if not aus["task"]:
        raise MarketUnreadable("no task id in the book")
    kampagne, eintraege = markt(aus["task"])
    aus["bezahlt_usdc"] = str(int(kampagne["settledCount"]) * UNIT_PRICE_USDC)
    aus["phase"] = kampagne["phase"]
    zustand = {e["worker"]: e["markt"] for e in eintraege}
    aus["entries"] = ergebnis(runde, eintraege, {r["did"]: r for r in eigene})
    for z in aus["entries"]["zeilen"]:
        z["markt"] = zustand[z["worker"]]
    return aus


def zeile(d: dict) -> str:
    e = d["entries"]
    gruende = ", ".join(f"{LABEL[k]} {n}" for k, n in sorted(e["absagen_je_klasse"].items()))
    return (f"Round {d['runde']}: entries {e['eintraege']}, valid {e['gueltig']}, "
            f"rejected {sum(e['absagen_je_klasse'].values())}" + (f" ({gruende})" if gruende else "")
            + f", open {e['offen']}, registered {d['registriert']}, returned {d['wiedergekehrt']}, "
            f"after day {A.CALL_WINDOW_DAYS} {d['nach_tag_7']}/{d['fenster_zu']}, "
            f"paid {Decimal(d['bezahlt_usdc']):.2f} of {Decimal(d['escrow_usdc']):.2f} USDC")


def digest_lines(run, markt=markt_lesen) -> list[str]:
    """One line per round in the book, none before the first round."""
    lesefehler = (subprocess.CalledProcessError, MarketUnreadable, KeyError, TypeError, ValueError)
    try:
        buch = buch_je_runde(dokumente(run, Q_BUCH))
        register = register_lesen(run) if buch else {}
    except lesefehler as e:
        return [f"Weekly rounds: not available ({type(e).__name__})"]
    raus = []
    for runde, zeilen in buch.items():
        try:
            raus.append(zeile(lesen(runde, zeilen, register, markt)))
        except lesefehler as e:
            raus.append(f"Round {runde}: not available ({type(e).__name__})")
    return raus


# --- what was paid ---------------------------------------------------------------------

def doppelt_bezahlt(buch: list[dict], eintraege=None) -> list[str]:
    """One line per round that paid an address more than once. Settling is a
    command by hand with a list of workers, so this asks the market what was
    paid and does not repeat our own decision."""
    raus = []
    for runde, zeilen in buch_je_runde(buch).items():
        task = aufgabe(zeilen)
        if not task:
            raise MarketUnreadable(f"{runde}: no task id in the book")
        _, roh = (eintraege or eintraege_lesen)(task)
        bezahlt = [e["payout"].lower() for e in roh if e["state"] == "paid"]
        mehr = len(bezahlt) - len(set(bezahlt))
        if mehr:
            raus.append(f"{runde}: {mehr} of {len(bezahlt)} paid entries share a payout address")
    return raus


# --- creating a round ----------------------------------------------------------------

def hindernisse(runde: str, buch: list[dict], heute: dt.date) -> list[str]:
    """Why this round may not be created today. Empty means it may."""
    if runde not in ROUNDS:
        return [f"{runde} is not one of {', '.join(ROUNDS)}"]
    je = buch_je_runde(buch)
    raus = []
    if runde in je:
        raus.append(f"{runde} is in the book already")
    fehlt = [r for r in ROUNDS[:ROUNDS.index(runde)] if r not in je]
    if fehlt:
        raus.append(f"{fehlt[0]} comes first")
    if len(je) >= MAX_ROUNDS:
        raus.append(f"{MAX_ROUNDS} rounds are the limit")
    # What came back from an earlier escrow does not raise the limit.
    summe = sum((Decimal(z["usdc"]) for z in buch), Decimal(0)) + UNIT_PRICE_USDC * BUDGET_UNITS
    if summe > MAX_TOTAL_USDC:
        raus.append(f"{summe} USDC together, the limit is {MAX_TOTAL_USDC}")
    if buch:
        letzte = max(dt.date.fromisoformat(z["spent_at"]) for z in buch)
        frei = letzte + dt.timedelta(days=DAYS_BETWEEN_ROUNDS)
        if heute < frei:
            raus.append(f"the last round is from {letzte}, the next may start on {frei}")
    return raus


def befehl(runde: str, text: str) -> list[str]:
    """The arguments of scripts/taskmarket_pay.py, which runs the CLI and books
    the escrow. `--settler none`: without it the platform pays every entry
    within seconds, before our check (campaign of 22.12.2026)."""
    aufruf = (f"scripts/taskmarket_pay.py --purpose {runde} -- "
              f"npx -y @lucid-agents/taskmarket@{CLI_VERSION} task create --mode campaign --campaign-type open "
              f"--unit-price {UNIT_PRICE_USDC} --budget-units {BUDGET_UNITS} "
              f"--duration {DURATION_HOURS} --decision-window {DECISION_WINDOW_HOURS} --settler none")
    # The text stays one argument, whatever it contains.
    return [*aufruf.split()[1:], "--description", text, "--yes"]


def anlegen(runde: str, zahlen: bool, run) -> int:
    from scripts import runde_vorpruefung as V

    heute = dt.datetime.now(dt.timezone.utc).date()
    gegen = hindernisse(runde, dokumente(run, Q_BUCH), heute)
    if gegen:
        print("Not created: " + "; ".join(gegen), file=sys.stderr)
        return 1
    text = (ROOT / "config" / "rounds" / f"{runde}.txt").read_text(encoding="utf-8").rstrip("\n")
    schlecht = [f"{b['id']} {b['text']}" for b in V.pruefe(text, runde=runde) if b["stand"] != V.GRUEN]
    if schlecht:
        print("Not created, pre-check: " + "; ".join(schlecht), file=sys.stderr)
        return 1
    print(f"{runde}: {BUDGET_UNITS} units at {UNIT_PRICE_USDC} USDC, limits and pre-check ok")
    if not zahlen:
        print("Nothing paid. Create it with --pay.")
        return 0
    os.environ["TASKMARKET_NETWORK"] = "base"
    from scripts import taskmarket_pay
    return taskmarket_pay.main(befehl(runde, text))


def main(argv=None) -> int:
    from scripts.wm3_growth import psql_rows

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="was", required=True)
    sub.add_parser("lines")
    sub.add_parser("payouts")
    sub.add_parser("report").add_argument("runde", choices=ROUNDS)
    neu = sub.add_parser("create")
    neu.add_argument("runde", choices=ROUNDS)
    neu.add_argument("--pay", action="store_true")
    a = ap.parse_args(argv)
    if a.was == "create":
        return anlegen(a.runde, a.pay, psql_rows)
    if a.was == "lines":
        print("\n".join(digest_lines(psql_rows)))
        return 0
    if a.was == "payouts":
        try:
            befunde = doppelt_bezahlt(dokumente(psql_rows, Q_BUCH))
        except (subprocess.CalledProcessError, MarketUnreadable, KeyError, TypeError, ValueError) as e:
            print(f"UNREADABLE: {type(e).__name__}")
            return 2
        print("\n".join([*befunde, str(len(befunde))]))
        return 0
    buch = buch_je_runde(dokumente(psql_rows, Q_BUCH)).get(a.runde)
    if not buch:
        print(f"{a.runde} is not in the book", file=sys.stderr)
        return 1
    print(json.dumps(lesen(a.runde, buch, register_lesen(psql_rows)), indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
