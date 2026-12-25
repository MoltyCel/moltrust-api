"""Eine vollstaendig ausgezahlte Kampagne gilt im Buch als ausgegeben.

Eine Kampagne zahlt je Eintrag einen festen Preis und kennt keine Awards. Der
Abgleich las nur `awards` und meldete TSK-RXW7WB5T (Zeile 131, 7,50 USDC) am
23.12.2026 als ungeklaert, obwohl alle 150 Einheiten bezahlt waren. Die Wache
daneben blieb gruen, und ab dem 05.01.2027 haette f-no-stale-escrow die Zeile
als liegendes Escrow gezaehlt.

Beide Programme laufen hier bis zur Ausgabe. Ersetzt sind die Lesestellen:
Buch, Markt, Knoten, Verlauf und der HTTP-Abruf der Eintraege. Aufgabe, Vertrag
und die Form der Ereignisse sind die von Base, die Empfaenger sind erfunden.
"""
import io
import json
import urllib.parse

import pytest

from tests.test_escrow_rueckzahlung import (  # Belege und Aufrufe wie bei der Rueckzahlung
    VERTRAG, WALLET, abgleich, aufgabe, einzahlung, er, transfer, usdc_log, wache, wort, wr, zeile_zu)

ID = "0xb138c569478d89d611e874ef6bf11016be0c33ac99ad45484049208bc36f5ffd"
ANDERE = "0x" + "7" * 64
ESCROW = "0x338cea238fd4c2c82eff735a92667be7b42628ee6642e3f1ab7b836d46996ce9"
ZEILE = {"id": 131, "usdc": "7.500000", "mikro": 7500000, "tx": ESCROW,
         "alter_tage": 1.3, "zweck": "agents1000-1 Escrow, Kampagne 0xb138c569"}
PREIS = 50000


def adresse(n):
    return "0x" + format(0xabc0000 + n, "040x")


def auszahlung(empfaenger, *, task_id=ID, status="0x1", von=VERTRAG, preis=PREIS, genannt=None):
    """Der Receipt einer Abrechnung: je Empfaenger ein Transfer und ein Ereignis."""
    logs = []
    for an in empfaenger:
        logs.append(usdc_log(von, an, preis))
        logs.append({"address": von, "topics": ["0x731d", task_id, wort(an)],
                     "data": wort(an) + format(preis if genannt is None else genannt, "064x")})
    logs.append({"address": von, "topics": ["0x9410", task_id],
                 "data": "0x" + format(preis * len(empfaenger), "064x")})
    return {"status": status, "logs": logs}


@pytest.fixture
def welt(monkeypatch):
    """Die Kampagne am 23.12.2026: 150 Eintraege, bezahlt in 110 Transaktionen."""
    w = {"zeilen": [ZEILE], "kette": {ESCROW: einzahlung(ID, 7500000)}, "eintraege": [],
         "verlauf": [transfer("0x1", "0x" + "8" * 40, WALLET, 10000000),
                     transfer("0x2", WALLET, "0x" + "3" * 40, 7500000)],
         "geschrieben": [], "abrufe": [], "seite": 100}
    w["aufgabe"] = aufgabe("TSK-RXW7WB5T", ID, ESCROW, 7500000,
                           status="completed", phase="resolved", booked=0)
    w["aufgabe"]["mode"] = "campaign"
    # 70 Transaktionen mit einer Auszahlung, 40 mit zweien.
    gruppen = [[n] for n in range(70)] + [[70 + 2 * n, 71 + 2 * n] for n in range(40)]
    for nummer, gruppe in enumerate(gruppen):
        tx = "0x" + format(0xf000 + nummer, "064x")
        w["kette"][tx] = auszahlung([adresse(n) for n in gruppe])
        w["eintraege"] += [{"payout": adresse(n), "state": "paid", "amount": str(PREIS),
                            "settledTxHash": tx} for n in gruppe]

    def markt_stand():
        bezahlt = len(w["eintraege"])
        w["aufgabe"]["campaign"] = {
            "unitPrice": str(PREIS), "totalFunded": "7500000", "refunded": w.get("erstattet", "0"),
            "settledCount": w.get("settledCount", bezahlt), "enteredCount": 150}
        return w["aufgabe"]

    def urlopen(anfrage, timeout=None):
        """GET /tasks/{id}/campaign/entries, seitenweise wie der Markt."""
        url = urllib.parse.urlparse(anfrage.full_url)
        w["abrufe"].append(anfrage.full_url)
        if w.get("markt_weg"):
            raise OSError("HTTP 503")
        assert (url.scheme, url.netloc) == ("https", "api.taskmarket.dev")
        assert url.path == f"/api/tasks/{ID}/campaign/entries"
        ab = int(dict(urllib.parse.parse_qsl(url.query)).get("cursor", 0))
        bis = ab + w["seite"]
        mehr = bis < len(w["eintraege"])
        return io.BytesIO(json.dumps({"entries": w["eintraege"][ab:bis], "hasMore": mehr,
                                      "nextCursor": str(bis) if mehr else None}).encode())

    def stand(wallet):
        return sum(int(t["valueRawInteger"]) * (1 if t["toAddress"] == wallet.lower() else -1)
                   for t in w["verlauf"]) / 1e6

    monkeypatch.setattr(er, "offene_zeilen", lambda: [dict(z) for z in w["zeilen"]])
    monkeypatch.setattr(er, "rpc", lambda methode, p: w["kette"].get(p[0]))
    monkeypatch.setattr(er, "cli", lambda *a, **k: {"data": markt_stand() if a[2] == ID else None})
    monkeypatch.setattr(er.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(er, "fortschreiben",
                        lambda zid, neu: w["geschrieben"].append((zid, neu)) or "UPDATE 1")
    monkeypatch.setattr(wr, "ankr_multichain_url", lambda: "https://rpc.ankr.com/multichain/test")
    monkeypatch.setattr(wr, "_ankr_transfers", lambda wallet, url: list(w["verlauf"]))
    monkeypatch.setattr(wr, "usdc_balance", stand)
    return w


def laeuft_noch(welt, bezahlt):
    """Der Stand, nachdem die ersten `bezahlt` Eintraege abgerechnet sind."""
    del welt["eintraege"][bezahlt:]
    rest = 7500000 - bezahlt * PREIS
    welt["aufgabe"].update(status="open", phase="active", escrow={"booked": str(rest), "tracked": True})


# --- Der Befund ---------------------------------------------------------------

def test_eine_ausgezahlte_kampagne_ist_ausgegeben(welt, monkeypatch, capsys):
    code, aus = abgleich(monkeypatch, capsys)
    zeile = zeile_zu(aus.out, 131)
    assert zeile.startswith("[ABGERECHNET]")
    assert "150 Auszahlungen" in zeile and "7500000" in zeile
    assert code == 0


def test_die_wache_meldet_eine_ausgezahlte_kampagne(welt, capsys):
    wache.main()
    assert capsys.readouterr().out.startswith("ABWEICHUNG #131 spent")


def test_apply_schreibt_die_ausgezahlte_kampagne_fort(welt, monkeypatch, capsys):
    abgleich(monkeypatch, capsys, "--apply")
    assert welt["geschrieben"] == [(131, "spent")]


# --- Schweigeprobe: die Kampagne laeuft noch -------------------------------------

@pytest.mark.parametrize("bezahlt", [0, 1, 50, 148])  # 149 und 150 teilen sich eine Transaktion
def test_eine_laufende_kampagne_liegt(welt, monkeypatch, capsys, bezahlt):
    laeuft_noch(welt, bezahlt)
    code, aus = abgleich(monkeypatch, capsys, "--apply")
    zeile = zeile_zu(aus.out, 131)
    assert zeile.startswith("[LIEGT]")
    if bezahlt:
        assert f"{bezahlt * PREIS} von 7500000" in zeile
    assert welt["geschrieben"] == []
    assert code == 0

    wache.main()
    assert capsys.readouterr().out.startswith("gleich 1 ")


# --- Teils ausgezahlt, der Rest ist zurueck --------------------------------------

def test_eine_teils_ausgezahlte_kampagne_wird_gemeldet_und_nicht_geschrieben(welt, monkeypatch, capsys):
    # Geschlossen nach 100 von 150. Eine Zeile traegt einen Zustand, nicht zwei.
    del welt["eintraege"][100:]
    welt["erstattet"] = "2500000"
    code, aus = abgleich(monkeypatch, capsys, "--apply")
    zeile = zeile_zu(aus.out, 131)
    assert zeile.startswith("[UNGEKLAERT]")
    assert "5000000 von 7500000" in zeile and "2500000" in zeile
    assert welt["geschrieben"] == []
    assert code == 1

    wache.main()
    assert capsys.readouterr().out.startswith("ABWEICHUNG #131 ")


def test_eine_geschlossene_kampagne_ohne_auszahlung_ist_erstattet(welt, monkeypatch, capsys):
    welt["eintraege"].clear()
    zurueck = "0x" + "e" * 64
    welt["kette"][zurueck] = {"status": "0x1", "logs": [
        usdc_log(VERTRAG, WALLET, 7500000),
        {"address": VERTRAG, "topics": ["0xe4ec", ID, wort(WALLET)],
         "data": "0x" + format(7500000, "064x")}]}
    welt["verlauf"].append(transfer(zurueck, VERTRAG, WALLET, 7500000))
    abgleich(monkeypatch, capsys, "--apply")
    assert welt["geschrieben"] == [(131, "refunded")]


# --- Was keine Auszahlung dieser Kampagne ist -------------------------------------

@pytest.mark.parametrize("was, beleg", [
    ("andere Aufgabe", {"task_id": ANDERE}),
    ("gescheitert", {"status": "0x0"}),
    ("anderer Absender", {"von": "0x" + "9" * 40}),
    ("weniger ueberwiesen als der Markt nennt", {"preis": PREIS - 1}),
    ("anderer Betrag im Ereignis", {"genannt": PREIS + 1}),
])
def test_ein_anderer_transfer_zaehlt_nicht_als_auszahlung(welt, monkeypatch, capsys, was, beleg):
    letzte = welt["eintraege"][-1]["settledTxHash"]
    welt["kette"][letzte] = auszahlung([adresse(148), adresse(149)], **beleg)
    code, aus = abgleich(monkeypatch, capsys, "--apply")
    assert zeile_zu(aus.out, 131).startswith("[UNGEKLAERT]"), was
    assert welt["geschrieben"] == [], was
    assert code == 1


def test_eine_rueckgabe_an_uns_ist_keine_auszahlung(welt, monkeypatch, capsys):
    letzte = welt["eintraege"][-1]["settledTxHash"]
    welt["kette"][letzte] = auszahlung([adresse(148), WALLET.lower()])
    abgleich(monkeypatch, capsys, "--apply")
    assert welt["geschrieben"] == []


def test_ein_ereignis_belegt_nur_einen_transfer(welt, monkeypatch, capsys):
    # Zwei gleiche Transfers an denselben Empfaenger, vom Vertrag einmal genannt.
    letzte = welt["eintraege"][-1]["settledTxHash"]
    beleg = auszahlung([adresse(148)])
    beleg["logs"].insert(0, usdc_log(VERTRAG, adresse(148), PREIS))
    welt["kette"][letzte] = beleg
    abgleich(monkeypatch, capsys, "--apply")
    assert welt["geschrieben"] == []


def test_mehr_ausgezahlt_als_die_zeile_traegt_ist_offen(welt, monkeypatch, capsys):
    # So sieht eine aufgestockte Kampagne aus: das Geld kam aus zwei Zeilen.
    welt["zeilen"] = [{**ZEILE, "usdc": "5.000000", "mikro": 5000000}]
    code, aus = abgleich(monkeypatch, capsys, "--apply")
    assert zeile_zu(aus.out, 131).startswith("[UNGEKLAERT]")
    assert welt["geschrieben"] == []
    assert code == 1


# --- Nicht lesbar ist kein Ergebnis ------------------------------------------------

def stoere(welt, was):
    if was == "Markt antwortet nicht":
        welt["markt_weg"] = True
    elif was == "Liste kuerzer als der Zaehler":
        welt["settledCount"] = 151
    elif was == "Eintrag ohne Hash":
        welt["eintraege"][7]["settledTxHash"] = None
    elif was == "Beleg fehlt":
        del welt["kette"][welt["eintraege"][7]["settledTxHash"]]
    elif was == "Liste endet nie":
        welt["seite"] = 0


@pytest.mark.parametrize("was", ["Markt antwortet nicht", "Liste kuerzer als der Zaehler",
                                 "Eintrag ohne Hash", "Beleg fehlt", "Liste endet nie"])
def test_eine_halb_gelesene_kampagne_ist_kein_ergebnis(welt, monkeypatch, capsys, was):
    stoere(welt, was)
    code, aus = abgleich(monkeypatch, capsys, "--apply")
    assert code == 2, was
    assert aus.out == ""
    assert welt["geschrieben"] == []

    wache.main()
    assert capsys.readouterr().out.startswith("UNREADABLE #131")


def test_die_eintraege_werden_ueber_alle_seiten_gelesen(welt, monkeypatch, capsys):
    abgleich(monkeypatch, capsys)
    assert len(welt["abrufe"]) == 2
    assert all("state=paid" in url for url in welt["abrufe"])


def test_eine_bounty_fragt_nicht_nach_kampagnen_eintraegen(welt, monkeypatch, capsys):
    welt["aufgabe"].update(mode="bounty", status="open", phase="awaiting_settlement",
                           escrow={"booked": "7500000", "tracked": True})
    _, aus = abgleich(monkeypatch, capsys)
    assert zeile_zu(aus.out, 131).startswith("[LIEGT]")
    assert welt["abrufe"] == []
