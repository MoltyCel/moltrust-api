#!/usr/bin/env python3
"""Was aus einem Escrow geworden ist, gegen das, was pool_spend behauptet.

    python3 scripts/escrow_reconcile.py            # Bericht, schreibt nichts
    python3 scripts/escrow_reconcile.py --apply    # abgeschlossene Zeilen fortschreiben
    python3 scripts/escrow_reconcile.py --json

Exit 0 jede Escrow-Zeile zugeordnet, 1 eine Zeile ohne Zuordnung, eine
Teilauszahlung oder ein geleertes Escrow ohne Beleg, 2 Datenbank, Markt oder
Kette nicht lesbar.

f-no-stale-escrow meldete am 16.10.2026 zwei Zeilen (#88, #89), und beide
liegen wirklich. Danebenliegend standen drei weitere auf `escrowed`, die die
Invariante noch nicht sah: die Runde-4-Aufgaben #95, #96 und #97 waren am
9.10. um 17:17 UTC abgerechnet, je zehn Empfaenger und die vollen 541000
Mikro-USDC aus dem Escrow heraus (Bloecke 52388451/53/55). Nur ihr Alter hielt
sie aus der Meldung heraus — 11,9 Tage gegen eine Frist von 14 —, und am
19.10. um 10:37 UTC waeren sie hineingelaufen.

Kein Pfad im Repo schreibt diesen Zustand je fort: Runde 3 wurde am 3.10. von
Hand nachgezogen, Runde 4 nicht. Eine Buchhaltung, die von Hand nachgezogen
wird, laeuft irgendwann auseinander, und dann meldet die Invariante drei
Betraege als liegend, die seit einer Woche bei den Arbeitern sind — und wer
das einmal gesehen hat, liest die vierte Meldung nicht mehr.

Die Zuordnung Zeile -> Aufgabe kommt nicht aus einer gepflegten Liste.
`pool_spend.tx_hash` ist die Escrow-Transaktion; ihre Logs tragen die Task-ID
als erstes Topic. Jeder Kandidat wird beim Markt nachgefragt und nur
angenommen, wenn dessen `escrowTxHash` wieder genau diese Transaktion nennt.
Eine Liste im Code waere eine zweite Wahrheit neben task_watch.py und haette
die Runde-2-Aufgabe nicht gekannt, die dort nie stand.

Eine Aufstockung nennt der Markt nicht: `escrowTxHash` bleibt die Anlage. Sie
steht unter ihrer Einzahlung im Buch, mit der Task-ID im Zweck
(scripts/taskmarket_pay.py). Der Zweck ist Text. Er gilt nur, wenn der Markt die
Aufgabe kennt und die Transaktion der Zeile genau ihren Betrag aus der Wallet
des Auftraggebers bewegt. Alle Zeilen einer Aufgabe werden zusammen beurteilt,
denn ausgezahlt und erstattet wird ihre Summe.

Geschrieben wird nur `spent` oder `refunded`, nur auf Zeilen, die noch
`escrowed` sind, und nur wenn die Kette die Abrechnung bestaetigt: jede
Award-Transaktion existiert, ist erfolgreich, und sie bewegt mindestens den
Escrow-Betrag in USDC. Eine Teilauszahlung wird gemeldet und nicht
geschrieben — wie eine Praemie aufgeteilt wird, ist keine Buchhaltungsfrage.
`refunded` braucht die Rueckzahlung selbst: den Eingang in voller Hoehe vom
Escrow-Vertrag, in dessen Transaktion der Vertrag diese Aufgabe nennt. Bis zum
23.12.2026 entschied der Status des Marktes. Der heisst nach dem Ablauf
`expired`, und so standen 5,41 USDC aus Runde 2 fuenf Wochen nach ihrer
Rueckkehr noch als „liegt wirklich" im Bericht.
Eine Kampagne kennt keine Awards, sie zahlt je Eintrag. Dort zaehlen die
Ueberweisungen des Escrow-Vertrags, die er selbst dieser Aufgabe zuschreibt.
Bis zum 24.12.2026 las das Skript nur `awards`, und 7,50 USDC standen als
ungeklaert da, obwohl alle 150 Einheiten bezahlt waren. Ist eine Kampagne nur
zum Teil ausgezahlt und geschlossen, traegt die Zeile zwei Zustaende: das wird
mit beiden Betraegen gemeldet und nicht geschrieben.
Nichts hier nimmt an, zahlt, erstattet, verlaengert oder loescht.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from collections import Counter

USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
# Transfer(address,address,uint256)
XFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
ZERO32 = "0x" + "0" * 64
HEX32 = re.compile(r"0x[0-9a-f]{64}\b")

# `task update` kostet 0.001 USDC plus die Erhoehung, in einer Zahlung. Die
# Gebuehr steht damit in der Zeile der Aufstockung und nie im Escrow
# (docs.taskmarket.dev, „Paid Routes", gelesen am 24.12.2026). `campaign
# top-up` kostet nur die Einheiten.
GEBUEHR = 1000

# GET /tasks/{taskId}/campaign/entries, https://api.taskmarket.dev/openapi.json,
# gelesen am 24.12.2026: ohne Anmeldung, hoechstens 100 je Seite. Direkt und
# nicht ueber die CLI, weil 1.13.0 den Befehl `campaign entries` nicht hat.
MARKT_API = "https://api.taskmarket.dev/api"
MAX_SEITEN = 40

# Die Zustaende, die diese Datei schreiben darf. `escrowed` steht nicht darin:
# ein Escrow entsteht beim Anlegen der Aufgabe, nicht beim Abgleich.
SCHREIBBAR = ("spent", "refunded")

# Die einzige schreibende Anweisung, als Konstante. Zustand und Zeilennummer
# gehen als psql-Variablen hinein, nicht in den Text — eine zusammengesetzte
# SQL-Zeile waere hier ohne Not und bandit haette recht, sie zu melden. Der
# zweite Teil der WHERE-Klausel macht den Lauf wiederholbar: eine Zeile, die
# jemand zwischendurch fortgeschrieben hat, wird nicht ein zweites Mal
# angefasst.
UPDATE_SQL = ("UPDATE pool_spend SET state = :'neu' "
              "WHERE id = :zid AND state = 'escrowed'")


def rpc(method, params):
    # Kein Rueckfall auf einen oeffentlichen Knoten (CLAUDE.md, 09.10.2026).
    # Fehlt die Variable, bricht der Aufruf ab: ein stiller Wechsel auf
    # mainnet.base.org verdeckt, dass der eigene Knoten nicht antwortet, und
    # sieht in jedem anderen Signal gesund aus. Hier entscheidet die Antwort,
    # ob eine Geldbuchung fortgeschrieben wird.
    url = os.environ.get("BASE_RPC")
    if not url:
        raise SystemExit("BASE_RPC fehlt — ohne eigenen Knoten keine Auskunft")
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                       "params": params}).encode()
    req = urllib.request.Request(url, data=body,
                                 headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310  # nosec B310
        return json.loads(r.read()).get("result")


def cli(*args, timeout=120):
    env = dict(os.environ)
    env["PATH"] = os.path.expanduser("~/.npm-global/bin") + ":" + env.get("PATH", "")
    out = subprocess.run(["taskmarket", *args], capture_output=True, text=True,
                         timeout=timeout, env=env)
    try:
        return json.loads(out.stdout)
    except ValueError:
        pass
    # Einen Fehler nennt die CLI auf stderr, als letzte JSON-Zeile.
    for zeile in reversed((out.stderr or "").splitlines()):
        try:
            return dict(json.loads(zeile))
        except (ValueError, TypeError):
            continue
    return {}


def markt_aufgabe(task_id):
    """Die Aufgabe beim Markt, oder None, wenn er sie nicht kennt.

    Jede andere Antwort ohne Aufgabe wirft. Ein Markt, der nicht antwortet, sah
    vorher aus wie eine Zeile ohne Aufgabe, und die Wache blieb gruen.
    """
    antwort = cli("task", "get", task_id)
    if antwort.get("data"):
        return antwort["data"]
    grund = str(antwort.get("error") or "")
    if "data" in antwort or "not found" in grund.lower():
        return None
    raise RuntimeError(f"Markt nicht lesbar ({grund[:80] or 'keine Antwort'})")


def psql(sql):
    out = subprocess.run(
        ["psql", "-h", "localhost", "-U", "moltstack", "-d", "moltstack",
         "-X", "-A", "-t", "-F", "\t", "-c", sql],
        capture_output=True, text=True, timeout=120)
    if out.returncode:
        raise SystemExit(f"psql: {out.stderr[:200]}")
    return [ln.split("\t") for ln in out.stdout.strip().split("\n") if ln.strip()]


def fortschreiben(zeile_id, neu):
    """Den Zustand einer Escrow-Zeile fortschreiben, sonst nichts.

    Kein Betrag, kein Zweck, kein tx_hash: `tx_hash` bleibt die
    Escrow-Transaktion, weil die Zeile von ihr handelt. Die Abrechnung steht
    im Bericht und nicht an ihrer Stelle.

    Die Anweisung geht ueber stdin (`-f -`) und nicht ueber `-c`: psql setzt
    seine `-v`-Variablen in einem `-c`-Text nicht ein, sondern schickt ihn so,
    wie er dasteht, an den Server — `syntax error at or near ":"`. Mit `-c`
    stand die Buchung damit nie, waehrend der Lauf sich beendete; dass der
    Fehler laut war, ist Glueck und kein Entwurf.
    """
    if neu not in SCHREIBBAR:
        raise SystemExit(f"Zustand {neu!r} wird hier nicht geschrieben")
    out = subprocess.run(
        ["psql", "-h", "localhost", "-U", "moltstack", "-d", "moltstack",
         "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1",
         "-v", "neu=" + neu, "-v", "zid=" + str(int(zeile_id)), "-f", "-"],
        input=UPDATE_SQL, capture_output=True, text=True, timeout=120)
    if out.returncode:
        raise SystemExit(f"psql: {out.stderr[:200]}")
    return out.stdout.strip()


def offene_zeilen():
    return [{"id": int(r[0]), "usdc": r[1], "mikro": mikro(r[1]),
             "tx": (r[2] or "").strip(), "alter_tage": float(r[3]),
             "zweck": r[4]}
            for r in psql("""
        SELECT id, usdc, coalesce(tx_hash, ''),
               round((extract(epoch from (now()-spent_at))/86400)::numeric, 2),
               regexp_replace(purpose, '[[:space:]]+', ' ', 'g')
          FROM pool_spend WHERE state = 'escrowed' ORDER BY spent_at, id""")]


def mikro(usdc_text):
    """Mikro-USDC aus der numeric(18,6)-Spalte, ohne Fliesskomma.

    `float(x) * 1e6` auf 0.541 ergibt 540999.9999999999 und damit nach int()
    eine Zeile, die um ein Mikro nicht abgerechnet ist. Der Betrag entscheidet
    hier, ob eine Buchung fortgeschrieben wird, also wird er nicht geschaetzt.
    """
    ganz, _, bruch = str(usdc_text).strip().partition(".")
    return int(ganz) * 1_000_000 + int((bruch + "000000")[:6] or 0)


def task_id_kandidaten(receipt):
    """Was in den Logs der Escrow-Transaktion eine Task-ID sein kann.

    Das erste Topic jedes Logs, ohne die, die keine ID sein koennen: die
    Nullstelle und alles, was eine linksgefuellte Adresse ist — in der
    USDC-Transfer-Zeile steht dort der Absender. Welches Ereignis die ID
    traegt, steht hier absichtlich nicht: die Signatur ihres Diamanten ist
    nicht unsere, und eine falsch geratene Signatur liest sich wie eine Zeile
    ohne Zuordnung. Bestaetigt wird jeder Kandidat beim Markt.
    """
    aus = []
    for log in receipt.get("logs") or []:
        topics = log.get("topics") or []
        if len(topics) < 2:
            continue
        t = topics[1].lower()
        if t == ZERO32 or t.startswith("0x" + "0" * 24):
            continue
        if t not in aus:
            aus.append(t)
    return aus


def aufgabe_zu(tx_hash, hole_receipt=None, hole_task=None):
    """Die Aufgabe, deren Escrow genau diese Transaktion ist, oder None."""
    hole_receipt = hole_receipt or (lambda h: rpc("eth_getTransactionReceipt", [h]))
    hole_task = hole_task or markt_aufgabe
    receipt = hole_receipt(tx_hash)
    if not receipt:
        return None
    for kandidat in task_id_kandidaten(receipt):
        d = hole_task(kandidat)
        if d and str(d.get("escrowTxHash", "")).lower() == tx_hash.lower():
            return d
    return None


def aufgabe_aus_zweck(zeile, hole_receipt=None, hole_task=None):
    """Die Aufgabe, zu der diese Zeile eingezahlt hat, oder None.

    Der Beleg einer Einzahlung nennt keine Aufgabe, das tut nur der Zweck.
    Deshalb muss die Transaktion zu beidem passen: zum Betrag der Zeile und zur
    Wallet des Auftraggebers.
    """
    hole_receipt = hole_receipt or (lambda h: rpc("eth_getTransactionReceipt", [h]))
    hole_task = hole_task or markt_aufgabe
    kandidaten = [k for k in dict.fromkeys(HEX32.findall(_klein(zeile.get("zweck"))))
                  if k != _klein(zeile["tx"])]
    receipt = hole_receipt(zeile["tx"]) if kandidaten else None
    if not receipt or str(receipt.get("status")) != "0x1":
        return None
    zahler = {von for von, _, mikro_usdc in _usdc_transfers(receipt) if mikro_usdc == zeile["mikro"]}
    for kandidat in kandidaten:
        d = hole_task(kandidat)
        if d and _klein(d.get("id")) == kandidat and _klein(d.get("requester")) in zahler:
            return d
    return None


def escrow_betrag(task, zeilen):
    """(Mikro-USDC im Escrow, Gebuehren in den Zeilen, ob der Markt das bestaetigt).

    Ohne Aufstockung ist es der Betrag der Zeile, wie er dasteht. Sonst zaehlt je
    Aufstockung hoechstens eine Gebuehr als nicht eingezahlt, und nur, wenn die
    Rechnung dann das Preisgeld ergibt, das der Markt nennt. Geht sie nicht auf,
    fehlt eine Zeile oder das Preisgeld wurde gesenkt: dann bleibt die Summe
    stehen, und geschrieben wird nichts.
    """
    summe = sum(z["mikro"] for z in zeilen)
    dazu = sum(_klein(z["tx"]) != _klein(task.get("escrowTxHash")) for z in zeilen)
    if not dazu:
        return summe, 0, True
    for gebuehren in range(0, dazu * GEBUEHR + 1, GEBUEHR):
        if str(summe - gebuehren) == str(task.get("reward")):
            return summe - gebuehren, gebuehren, True
    return summe, 0, False


def abrechnung_gedeckt(task, receipts, mikro_soll):
    """(gedeckt, text) — ob die Kette die Awards des Marktes traegt.

    Verlangt wird je Abrechnungs-Transaktion ein erfolgreicher Receipt, der
    mindestens den Escrow-Betrag in USDC bewegt. Mindestens und nicht genau:
    eine Transaktion kann mehrere Aufgaben abrechnen, und dann liegt die Summe
    darueber. Nach unten gibt es keinen Spielraum — weniger bewegt heisst
    weniger ausgezahlt, und das ist keine abgeschlossene Buchung.
    """
    txs, brutto = [], 0
    for a in task.get("awards") or []:
        brutto += int(a.get("grossAmount") or 0)
        h = a.get("settlementTxHash")
        if h and h not in txs:
            txs.append(h)
    if brutto != mikro_soll:
        return False, f"Awards summieren {brutto}, Escrow ist {mikro_soll}"
    if not txs:
        return False, "Awards ohne Abrechnungs-Transaktion"
    for h in txs:
        r = receipts.get(h)
        if not r:
            return False, f"kein Receipt zu {h[:12]}"
        if str(r.get("status")) != "0x1":
            return False, f"{h[:12]} ist nicht erfolgreich ({r.get('status')})"
        bewegt = sum(int(l["data"], 16) for l in (r.get("logs") or [])
                     if str(l.get("address", "")).lower() == USDC
                     and (l.get("topics") or [""])[0] == XFER)
        if bewegt < mikro_soll:
            return False, f"{h[:12]} bewegt {bewegt} statt {mikro_soll}"
    return True, (f"{len(task['awards'])} Awards, {brutto} Mikro-USDC, "
                  f"tx {' '.join(h[:12] for h in txs)}")


def transferverlauf(wallet):
    """Alle Token-Transfers der Wallet auf Base, nachweislich vollstaendig.

    Der Leser kommt aus wallet_reconcile.py, damit es nur einen gibt.
    `chain_outflows` steht davor, weil es den Verlauf gegen den Kontostand haelt
    und wirft, wenn der Index nachhaengt. Ohne diese Probe hiesse „noch nicht
    indexiert" hier „nicht zurueckgezahlt".
    """
    import wallet_reconcile as wr  # erst hier: nur Zeilen ohne Award brauchen ihn
    wr.chain_outflows(wallet)
    return wr._ankr_transfers(wallet, wr.ankr_multichain_url())


def _klein(wert):
    return str(wert or "").lower()


def _usdc_transfers(receipt):
    """(von, an, mikro) je USDC-Transfer eines Receipts."""
    for log in receipt.get("logs") or []:
        topics = [_klein(t) for t in log.get("topics") or []]
        if _klein(log.get("address")) == USDC and len(topics) == 3 and topics[0] == XFER:
            yield "0x" + topics[1][-40:], "0x" + topics[2][-40:], int(log["data"], 16)


def _vertrag_nennt(receipt, vertrag, task_id):
    """Die Logs, in denen dieser Vertrag diese Aufgabe nennt."""
    return [log for log in receipt.get("logs") or []
            if _klein(log.get("address")) == vertrag
            and len(log.get("topics") or []) > 1 and _klein(log["topics"][1]) == task_id]


def escrow_vertraege(task, escrow_receipt):
    """Die Vertraege, bei denen die Einzahlung zu dieser Aufgabe ankam."""
    task_id = _klein(task.get("id"))
    vertraege = {an for _, an, _ in _usdc_transfers(escrow_receipt)
                 if _vertrag_nennt(escrow_receipt, an, task_id)}
    if not vertraege or not task.get("requester"):
        raise RuntimeError("Escrow-Vertrag oder Auftraggeber nicht bestimmbar")
    return vertraege


def kampagne_eintraege(task_id):
    """Alle bezahlten Eintraege einer Kampagne, ueber alle Seiten.

    Am Seitendeckel wirft die Funktion: eine halbe Liste hiesse weniger
    ausgezahlt, als es war.
    """
    eintraege, cursor = [], None
    for _ in range(MAX_SEITEN):
        abfrage = {"state": "paid", "order": "asc", "limit": "100"}
        if cursor:
            abfrage["cursor"] = cursor
        url = (f"{MARKT_API}/tasks/{urllib.parse.quote(task_id, safe='')}/campaign/entries?"
               f"{urllib.parse.urlencode(abfrage)}")
        req = urllib.request.Request(url, headers={"accept": "application/json",
                                                   "user-agent": "escrow-reconcile/1.0"})
        with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310  # nosec B310 - feste https-Adresse
            seite = json.loads(r.read())
        eintraege += seite["entries"]
        if not seite["hasMore"]:
            return eintraege
        cursor = seite["nextCursor"]
    raise RuntimeError(f"mehr als {MAX_SEITEN} Seiten Eintraege, Liste unvollstaendig")


def kampagne_ausgezahlt(task, escrow_receipt, hole_receipt, hole_eintraege):
    """{mikro, zahl, txs}: was eine Kampagne laut Kette an Teilnehmer auszahlte.

    Vom Markt kommen nur die Hashes. Gezaehlt wird ein USDC-Transfer vom
    Escrow-Vertrag, zu dem der Vertrag in derselben Transaktion diese Aufgabe
    mit diesem Empfaenger und diesem Betrag nennt, je Nennung einmal. Was an
    den Auftraggeber geht, ist eine Rueckgabe und keine Auszahlung.

    Wirft, wenn die Liste kuerzer ist als der Zaehler des Marktes oder ein
    Beleg fehlt: „nicht gelesen" ist nicht „nicht ausgezahlt".
    """
    task_id, wallet = _klein(task.get("id")), _klein(task.get("requester"))
    vertraege = escrow_vertraege(task, escrow_receipt)
    eintraege = hole_eintraege(task_id)
    soll = int((task.get("campaign") or {}).get("settledCount") or 0)
    if len(eintraege) < soll:
        raise RuntimeError(f"{len(eintraege)} von {soll} bezahlten Eintraegen gelesen")
    mikro_summe, zahl, txs = 0, 0, []
    for tx in dict.fromkeys(e.get("settledTxHash") for e in eintraege):
        receipt = hole_receipt(tx) if tx else None
        if not receipt:
            raise RuntimeError(f"kein Receipt zu {str(tx)[:12]}, Auszahlung nicht pruefbar")
        if str(receipt.get("status")) != "0x1":
            continue
        genannt = Counter((v, _klein(log.get("data"))) for v in vertraege
                          for log in _vertrag_nennt(receipt, v, task_id))
        for von, an, betrag in _usdc_transfers(receipt):
            beleg = (von, f"0x{an[2:]:0>64}{betrag:064x}")
            if an == wallet or not genannt[beleg]:
                continue
            genannt[beleg] -= 1
            mikro_summe, zahl = mikro_summe + betrag, zahl + 1
            if tx not in txs:
                txs.append(tx)
    return {"mikro": mikro_summe, "zahl": zahl, "txs": txs}


def rueckzahlung_zu(task, escrow_receipt, mikro_soll, hole_receipt, hole_verlauf):
    """Die Transaktion, die dieses Escrow an den Auftraggeber zurueckgab, oder None.

    Der Markt nennt keinen Hash der Rueckzahlung, und sein Status ist nur ein
    Wort: ein abgelaufenes Escrow heisst dort `expired`, ob es zurueck ist oder
    nicht. Gesucht wird deshalb im Verlauf der Wallet: ein USDC-Eingang in
    voller Hoehe, von dem Vertrag, bei dem die Einzahlung ankam. Zwei gleich
    hohe Escrows unterscheidet der Betrag nicht. Darum muss der Vertrag in
    derselben Transaktion diese Aufgabe mit diesem Betrag und diesem Empfaenger
    nennen.

    Ein Eingang, dessen Receipt nicht lesbar ist, wirft: er kann die
    Rueckzahlung sein, und „nicht gelesen" ist nicht „nicht zurueck".
    """
    task_id, wallet = _klein(task.get("id")), _klein(task.get("requester"))
    vertraege = escrow_vertraege(task, escrow_receipt)
    for t in hole_verlauf(wallet):
        von = _klein(t.get("fromAddress"))
        if (_klein(t.get("contractAddress")) != USDC or _klein(t.get("toAddress")) != wallet
                or von not in vertraege or int(t.get("valueRawInteger") or 0) != mikro_soll):
            continue
        tx = t.get("transactionHash")
        receipt = hole_receipt(tx)
        if not receipt:
            raise RuntimeError(f"kein Receipt zu {str(tx)[:12]}, Rueckzahlung nicht pruefbar")
        if str(receipt.get("status")) != "0x1" or (von, wallet, mikro_soll) not in _usdc_transfers(receipt):
            continue
        for log in _vertrag_nennt(receipt, von, task_id):
            empfaenger = {"0x" + _klein(x)[-40:] for x in log["topics"][2:]}
            # Als Text verglichen: ein Ereignis ohne Daten traegt „0x", keine Zahl.
            if wallet in empfaenger and _klein(log.get("data")) == f"0x{mikro_soll:064x}":
                return tx
    return None


def markt_haelt_noch(task):
    """Ob der Markt fuer diese Aufgabe noch Geld im Escrow fuehrt."""
    if task.get("status") in ("cancelled", "canceled", "refunded"):
        return False
    return str((task.get("escrow") or {}).get("booked")) != "0"


def ist_kampagne(task):
    return (task or {}).get("mode") == "campaign"


def kampagne_befund(zeile, task, ausgezahlt):
    """(neuer_zustand oder None, text) fuer eine Kampagne mit Auszahlungen."""
    ist, soll = ausgezahlt["mikro"], zeile["mikro"]
    if ist == soll:
        txs = ausgezahlt["txs"]
        return "spent", (f"Kampagne ausgezahlt — {ausgezahlt['zahl']} Auszahlungen, {ist} "
                         f"Mikro-USDC, {len(txs)} tx von {txs[0][:12]} bis {txs[-1][:12]}")
    stand = f"Kampagne, {ist} von {soll} Mikro-USDC ausgezahlt"
    if ist > soll:
        return None, f"{stand} — mehr, als diese Zeile traegt"
    if markt_haelt_noch(task):
        return None, f"{stand}, {zeile['alter_tage']:.1f} Tage — der Rest liegt wirklich"
    zurueck = (task.get("campaign") or {}).get("refunded")
    return None, (f"{stand}, der Rest liegt nicht mehr im Escrow (laut Markt {zurueck} "
                  f"erstattet) — ein Zustand traegt beides nicht, die Zeile ist zu teilen")


def befund(zeile, task, receipts, rueckzahlung=None, ausgezahlt=None):
    """(neuer_zustand oder None, text) fuer eine Escrow-Zeile.

    `rueckzahlung` ist die belegte Transaktion aus rueckzahlung_zu,
    `ausgezahlt` das Ergebnis aus kampagne_ausgezahlt. Der Status des Marktes
    allein setzt keine Zeile auf `refunded` oder `spent`.
    """
    if task is None:
        return None, "keine Aufgabe zu dieser Escrow-Transaktion gefunden"
    ref = task.get("referenceCode") or "?"
    status = str(task.get("status") or "?")
    phase = str(task.get("phase") or "?")
    awards = task.get("awards") or []
    if awards:
        gedeckt, wie = abrechnung_gedeckt(task, receipts, zeile["mikro"])
        if gedeckt:
            return "spent", f"{ref}: {status}/{phase}, abgerechnet — {wie}"
        return None, f"{ref}: {status}/{phase}, Awards ohne volle Deckung — {wie}"
    if ausgezahlt and ausgezahlt["mikro"]:
        neu, wie = kampagne_befund(zeile, task, ausgezahlt)
        return neu, f"{ref}: {status}/{phase}, {wie}"
    if rueckzahlung:
        return "refunded", (f"{ref}: {status}/{phase}, kein Award — Escrow zurueck, "
                            f"tx {rueckzahlung[:12]}")
    if not markt_haelt_noch(task):
        return None, (f"{ref}: {status}/{phase}, kein Award — der Markt fuehrt nichts mehr im "
                      f"Escrow, auf der Kette steht keine volle Rueckzahlung")
    return None, (f"{ref}: {status}/{phase}, kein Award, {zeile['alter_tage']:.1f} "
                  f"Tage — Escrow liegt wirklich")


def beurteile(zeile, hole_receipt=None, hole_task=None, hole_verlauf=None, hole_eintraege=None,
              task=None):
    """(neuer_zustand oder None, text, task, ungeklaert) fuer ein Escrow.

    `zeile` traegt den Betrag im Escrow und die Transaktion der Anlage. Wirft,
    wenn Markt, Knoten oder Verlauf keine Auskunft geben.
    """
    hole_receipt = hole_receipt or (lambda h: rpc("eth_getTransactionReceipt", [h]))
    hole_verlauf = hole_verlauf or transferverlauf
    task = task or aufgabe_zu(zeile["tx"], hole_receipt, hole_task)
    receipts, zurueck, ausgezahlt = {}, None, None
    awards = (task or {}).get("awards") or []
    for a in awards:
        h = a.get("settlementTxHash")
        if h and h not in receipts:
            receipts[h] = hole_receipt(h)
    if task and not awards:
        einzahlung = hole_receipt(zeile["tx"]) or {}
        if ist_kampagne(task):
            ausgezahlt = kampagne_ausgezahlt(task, einzahlung, hole_receipt,
                                             hole_eintraege or kampagne_eintraege)
        if not (ausgezahlt and ausgezahlt["mikro"]):
            zurueck = rueckzahlung_zu(task, einzahlung, zeile["mikro"], hole_receipt, hole_verlauf)
    neu, text = befund(zeile, task, receipts, zurueck, ausgezahlt)
    zu_viel = bool(ausgezahlt) and ausgezahlt["mikro"] > zeile["mikro"]
    ungeklaert = neu is None and (task is None or bool(awards) or zu_viel
                                  or not markt_haelt_noch(task))
    return neu, text, task, ungeklaert


class NichtLesbar(RuntimeError):
    """Markt, Knoten oder Verlauf gaben zu einer Zeile keine Auskunft."""

    def __init__(self, zeile, grund):
        super().__init__(f"{type(grund).__name__}: {grund}")
        self.zeile_id = zeile["id"]


def usdc(mikro_usdc):
    return f"{mikro_usdc // 1_000_000}.{mikro_usdc % 1_000_000:06d}"


def _beurteile_aufgabe(task, zeilen):
    """(neuer_zustand oder None, text, ungeklaert) fuer alle Zeilen einer Aufgabe."""
    betrag, gebuehren, bestaetigt = escrow_betrag(task, zeilen)
    if not bestaetigt:
        return None, (f"{task.get('referenceCode') or '?'}: die Zeilen "
                      f"{' '.join('#' + str(z['id']) for z in zeilen)} ergeben {usdc(betrag)} USDC, der Markt "
                      f"nennt {usdc(int(task.get('reward') or 0))} — eine Buchung fehlt oder das Preisgeld "
                      f"wurde gesenkt"), True
    escrow = {**zeilen[0], "mikro": betrag, "tx": task["escrowTxHash"],
              "alter_tage": max(z["alter_tage"] for z in zeilen)}
    neu, text, _, ungeklaert = beurteile(escrow, task=task)
    if len(zeilen) > 1:
        text += (f"; {' '.join('#' + str(z['id']) for z in zeilen)} zusammen {usdc(betrag)} USDC im Escrow"
                 + (f", dazu {usdc(gebuehren)} Gebuehr" if gebuehren else ""))
    return neu, text, ungeklaert


def beurteile_alle(zeilen):
    """Je Zeile (zeile, neuer_zustand oder None, text, task, ungeklaert).

    Der eine Weg fuer Abgleich und Wache (check_escrow_abschluss.py). Die Zeilen
    einer Aufgabe bekommen dasselbe Urteil. Wirft NichtLesbar mit der Zeile, an
    der eine Quelle keine Auskunft gab.
    """
    gruppen = {}
    for z in zeilen:
        try:
            task = aufgabe_zu(z["tx"]) or aufgabe_aus_zweck(z)
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - Markt oder Knoten
            raise NichtLesbar(z, exc) from exc
        gruppen.setdefault(_klein(task["id"]) if task else z["id"], (task, []))[1].append(z)
    urteil = {}
    for task, gruppe in gruppen.values():
        try:
            neu, text, ungeklaert = (_beurteile_aufgabe(task, gruppe) if task
                                     else (*befund(gruppe[0], None, {}), True))
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - Markt, Knoten oder Verlauf
            raise NichtLesbar(gruppe[0], exc) from exc
        urteil.update({z["id"]: (z, neu, text, task, ungeklaert) for z in gruppe})
    return [urteil[z["id"]] for z in zeilen]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true",
                    help="abgeschlossene Zeilen in pool_spend fortschreiben")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    try:
        zeilen = offene_zeilen()
    except SystemExit as exc:
        print(f"Datenbank nicht lesbar: {exc}", file=sys.stderr)
        return 2

    bericht = [{**z, "neu": None, "text": "Zeile ohne tx_hash", "ungeklaert": True}
               for z in zeilen if not z["tx"]]
    try:
        urteile = beurteile_alle([z for z in zeilen if z["tx"]])
    except NichtLesbar as exc:
        # Vor dem ersten Schreiben: ein halb gelesener Lauf schreibt nichts.
        print(f"#{exc.zeile_id} nicht lesbar: {exc}", file=sys.stderr)
        return 2
    bericht += [{**z, "neu": neu, "text": text, "ungeklaert": offen,
                 "ref": (task or {}).get("referenceCode")}
                for z, neu, text, task, offen in urteile]
    ungeklaert = sum(b["ungeklaert"] for b in bericht)

    geschrieben = []
    if args.apply:
        for b in bericht:
            if b["neu"] not in SCHREIBBAR:
                continue
            geschrieben.append({"id": b["id"], "neu": b["neu"],
                                "psql": fortschreiben(b["id"], b["neu"])})

    if args.json:
        print(json.dumps({"zeilen": bericht, "geschrieben": geschrieben,
                          "angewandt": args.apply}, indent=2))
    else:
        if not bericht:
            print("Keine Escrow-Zeile in pool_spend.")
        for b in bericht:
            marke = {"spent": "ABGERECHNET", "refunded": "ERSTATTET"}.get(
                b["neu"], "UNGEKLAERT" if b["ungeklaert"] else "LIEGT")
            print(f"[{marke}] #{b['id']} {b['usdc']} USDC — {b['text']}")
        if args.apply:
            print(f"\nFortgeschrieben: {len(geschrieben)} Zeile(n) "
                  f"{geschrieben or '—'}")
        elif any(b["neu"] in SCHREIBBAR for b in bericht):
            print("\nNichts geschrieben. --apply schreibt die abgerechneten "
                  "und erstatteten Zeilen fort.")
    return 1 if ungeklaert else 0


if __name__ == "__main__":
    sys.exit(main())
