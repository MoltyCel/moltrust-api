#!/usr/bin/env python3
"""The AGENTS-1000 registration round (ops AGENTS-1000-1221): rule, no money.

A taskmarket campaign pays a fixed unit price per valid entry. One pure
function, `auswertung`, takes the entries of the campaign together with what
the register knows about each DID and returns, per entry, settle or reject
with the failed condition. It reads no database, holds no key, sends nothing.
Settling and rejecting on the market sign with the escrow wallet and stay
with Lars.

The rule:

- The DID was registered through /identity/register-pop with source
  `SOURCE` and is not revoked. register-pop issues a credential; the one-call
  /identity/register-usage does not, so a DID from there never qualifies.
- At least one credential was issued to the DID.
- The key bound to the DID made at least one API-key call within
  `CALL_WINDOW_DAYS` days of registration. The window is the one of
  `Q_ROUND_COHORT` in scripts/wm3_growth.py; a test checks the two agree.
- Not test: platform test, a system agent, or the agent_counts.sql name
  heuristic (test, probe, ambassador).
- Independence as in round 5: own payout address, own public key, own DID. One
  already used by an earlier entry is refused. The market takes one entry per
  worker address and lets each name any payout address, so it does not see a
  shared one. At most `MAX_PAID_PER_OPERATOR` paid entries
  per declared operator_did, in entry order. The same /24 is noted, never
  refused.
- An operator_did on config/ausgeschlossene-betreiber.json is refused, and so
  is a payout address in OWN_ADDRESSES (app/own_addresses.py; the current
  BASE_ADDR is on that list).
- Entries are settled in entry order until `BUDGET_UNITS` are paid.

Each refusal has a class in `KLASSEN`, and each class names the words of its
condition in the public text, so the pre-check (scripts/runde_vorpruefung.py,
H7) finds a class the text does not announce.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import sys
from decimal import Decimal

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.own_addresses import OWN_ADDRESSES  # noqa: E402
from scripts import gruppen as G  # noqa: E402

# --- The constants of the rule ----------------------------------------------
# Every figure the public text names comes from here; `messwerte()` gives the
# pre-check (H2) the line of each.

#: The agent_source value the task text tells agents to send.
SOURCE = "agents1000-1"
#: Price of one valid entry.
UNIT_PRICE_USDC = Decimal("0.05")
#: Units funded at creation. UNIT_PRICE_USDC * BUDGET_UNITS is the escrow.
BUDGET_UNITS = 200
#: Days after registration in which the API-key call has to happen.
CALL_WINDOW_DAYS = 7
#: Paid entries per declared operator_did.
MAX_PAID_PER_OPERATOR = 3

_DID = re.compile(r"^did:moltrust:[0-9a-f]{16}$")
_HEX_KEY = re.compile(r"^[0-9a-fA-F]{64}$")
_TEST_NAME = ("test", "probe", "ambassador")

KLASSEN = {
    "artefakt_ungueltig": {
        "text": "The entry is not one JSON artifact with a did:moltrust and an "
                "Ed25519 public key",
        "im_text": [r"JSON artifact", r"public_key"],
    },
    "nicht_registriert": {
        "text": "The DID is unknown, was not registered through register-pop "
                "with the source, or its public key differs",
        "im_text": [r"register-pop", r"source agents1000-1"],
    },
    "widerrufen": {
        "text": "The DID is revoked",
        "im_text": [r"not revoked"],
    },
    "kein_credential": {
        "text": "No credential was issued to the DID",
        "im_text": [r"credential was issued"],
    },
    "kein_aufruf": {
        "text": f"No API-key call within {CALL_WINDOW_DAYS} days of registration",
        "im_text": [r"authenticated", rf"within {CALL_WINDOW_DAYS} days of registering"],
    },
    "test": {
        "text": "Platform test, system agent, or test/probe/ambassador in the name",
        "im_text": [r'platform is not "test"', r"probe", r"ambassador"],
    },
    "schluessel_doppelt": {
        "text": "The public key was used by an earlier entry",
        "im_text": [r"own public key"],
    },
    "did_doppelt": {
        "text": "The DID was used by an earlier entry",
        "im_text": [r"own DID"],
    },
    "auszahlung_doppelt": {
        "text": "The payout address was used by an earlier entry",
        "im_text": [r"own payout address"],
    },
    "betreiber_voll": {
        "text": f"{MAX_PAID_PER_OPERATOR} paid entries already share the operator_did",
        "im_text": [r"At most three paid entries share one operator_did"],
    },
    "betreiber_ausgeschlossen": {
        "text": "The operator_did or the payout address is on the exclusion list",
        "im_text": [r"exclusion list"],
    },
    "eigene_adresse": {
        "text": "The payout address is one of ours",
        "im_text": [r"not one of our own"],
    },
}


def artefakt(roh) -> dict | None:
    """The entry's artifact as {did, public_key, operator_did}, or None."""
    if isinstance(roh, (str, bytes)):
        try:
            roh = json.loads(roh)
        except (ValueError, TypeError):
            return None
    if not isinstance(roh, dict):
        return None
    did = str(roh.get("did") or "").strip()
    key = str(roh.get("public_key") or "").strip().lower()
    if not _DID.match(did) or not _HEX_KEY.match(key):
        return None
    op = str(roh.get("operator_did") or "").strip().lower() or None
    return {"did": did, "public_key": key, "operator_did": op}


def grund(eintrag: dict, register: dict | None, ausgeschlossen: set, source: str = SOURCE) -> str | None:
    """The first failed condition of one entry on its own, or None.

    `register` is what the database knows about the DID: source, public_key,
    revoked, credentials (count), call_in_window (bool), platform, agent_type,
    display_name. None means the DID is not in the register.
    """
    a = eintrag.get("artefakt")
    if a is None:
        return "artefakt_ungueltig"
    if (register is None or register.get("source") != source
            or (register.get("public_key") or "").lower() != a["public_key"]):
        return "nicht_registriert"
    if register.get("revoked"):
        return "widerrufen"
    if not register.get("credentials"):
        return "kein_credential"
    name = (register.get("display_name") or "").lower()
    if (register.get("platform") == "test" or register.get("agent_type") == "system"
            or any(w in name for w in _TEST_NAME)):
        return "test"
    if not register.get("call_in_window"):
        return "kein_aufruf"
    payout = (eintrag.get("payout") or "").lower()
    if (a["operator_did"] in ausgeschlossen) or (payout in ausgeschlossen):
        return "betreiber_ausgeschlossen"
    if payout in OWN_ADDRESSES:
        return "eigene_adresse"
    return None


def auswertung(eintraege, register: dict, *, ausgeschlossen=None,
               einheiten: int = BUDGET_UNITS, grund_fn=grund, wartbar=()) -> list[dict]:
    """Settle or reject, per entry, in entry order.

    `eintraege`: [{"worker", "payout", "entered_at", "artefakt" (raw), "net24"}]
    as the market lists them. `register`: {did: facts} for `grund`. Returns
    one row per entry: worker, payout, did, entscheidung (settle, reject,
    wartet), klasse (the refusal class or None) and, for a shared /24, the
    note `netz_geteilt`. `wartet` is a valid entry beyond the budget.

    `grund_fn` replaces the condition check (scripts/agents_woche.py adds one).
    A class in `wartbar` can still be met while the register says
    `window_closed` is False: that entry is `offen`, not rejected.
    """
    if ausgeschlossen is None:
        ausgeschlossen = G.ausgeschlossene()
    ausgeschlossen = {str(x).strip().lower() for x in ausgeschlossen}
    schluessel, dids, auszahlungen, netze = set(), set(), set(), {}
    je_betreiber: dict[str, int] = {}
    bezahlt = 0
    raus = []
    for e in sorted(eintraege, key=lambda x: str(x.get("entered_at") or "")):
        e = dict(e, artefakt=artefakt(e.get("artefakt")))
        a = e["artefakt"]
        fakten = register.get(a["did"]) if a else None
        klasse = grund_fn(e, fakten, ausgeschlossen)
        # The DID first: a DID carries its one key, so a repeated DID would
        # otherwise always read as a repeated key.
        if klasse is None and a["did"] in dids:
            klasse = "did_doppelt"
        if klasse is None and a["public_key"] in schluessel:
            klasse = "schluessel_doppelt"
        payout = (e.get("payout") or "").lower()
        if klasse is None and payout in auszahlungen:
            klasse = "auszahlung_doppelt"
        op = a["operator_did"] if a else None
        if klasse is None and op and je_betreiber.get(op, 0) >= MAX_PAID_PER_OPERATOR:
            klasse = "betreiber_voll"
        if a:
            schluessel.add(a["public_key"])
            dids.add(a["did"])
        if payout:
            auszahlungen.add(payout)
        if klasse is None:
            entscheidung = "settle" if bezahlt < einheiten else "wartet"
            if entscheidung == "settle":
                bezahlt += 1
                if op:
                    je_betreiber[op] = je_betreiber.get(op, 0) + 1
        elif klasse in wartbar and fakten.get("window_closed") is False:
            entscheidung = "offen"
        else:
            entscheidung = "reject"
        netz = e.get("net24")
        notiz = "netz_geteilt" if netz and netz in netze else None
        if netz:
            netze.setdefault(netz, e.get("worker"))
        raus.append({"worker": e.get("worker"), "payout": e.get("payout"),
                     "did": a["did"] if a else None, "entscheidung": entscheidung,
                     "klasse": klasse, "notiz": notiz})
    return raus


def ergebnis(eintraege, register: dict, **kw) -> dict:
    """Counts and rows for the report, all from one `auswertung`."""
    zeilen = auswertung(eintraege, register, **kw)
    klassen: dict[str, int] = {}
    for z in zeilen:
        if z["klasse"]:
            klassen[z["klasse"]] = klassen.get(z["klasse"], 0) + 1
    settle = sum(1 for z in zeilen if z["entscheidung"] == "settle")
    return {"source": SOURCE, "eintraege": len(zeilen), "settle": settle,
            "reject": sum(klassen.values()),
            "wartet": sum(1 for z in zeilen if z["entscheidung"] == "wartet"),
            "kosten_usdc": str(UNIT_PRICE_USDC * settle),
            "absagen_je_klasse": klassen, "zeilen": zeilen}


def messwerte() -> list:
    """The figures the public text may name, each with its source line (H2)."""
    quelle = pathlib.Path(__file__).read_text(encoding="utf-8").splitlines()

    def zeile(name):
        for i, z in enumerate(quelle, 1):
            if z.startswith(f"{name} ="):
                return f"scripts/agents1000_runde.py:{i}"
        return "scripts/agents1000_runde.py"

    return [
        {"wert": UNIT_PRICE_USDC, "einheit": ("usdc",), "quelle": zeile("UNIT_PRICE_USDC")},
        {"wert": Decimal(CALL_WINDOW_DAYS), "einheit": ("days", "day"),
         "quelle": zeile("CALL_WINDOW_DAYS")},
        {"wert": Decimal(MAX_PAID_PER_OPERATOR), "einheit": ("paid",),
         "quelle": zeile("MAX_PAID_PER_OPERATOR")},
    ]
