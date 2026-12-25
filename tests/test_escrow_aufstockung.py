"""Eine Aufstockung gehoert zu ihrer Aufgabe, und beide Zeilen gelten zusammen.

Am 23.12.2026 am Code gelesen (ops FIX-ESCROW-AUFSTOCKUNG-1223): der Abgleich
nahm nur die Transaktion an, die der Markt als Escrow der Aufgabe nennt, also
die der Anlage. scripts/taskmarket_pay.py bucht eine Aufstockung unter ihrer
eigenen Einzahlung und schreibt die Task-ID in den Zweck. Die Zeile haette der
Abgleich als „keine Aufgabe" gemeldet, und die Anlage waere mit ihr liegen
geblieben: der Markt zahlt die erhoehte Summe aus, und die passt zu keiner der
beiden Zeilen allein.

Beide Programme laufen hier bis zur Ausgabe. Ersetzt sind psql, die CLI des
Marktes, der Knoten und der Transferverlauf, je in der Form, in der sie
antworten. Eine echte Aufstockung von uns gibt es noch nicht; Betrag und
Gebuehr folgen der Doku des Marktes (docs.taskmarket.dev, „Paid Routes",
gelesen am 24.12.2026): `update` kostet 0.001 USDC plus die Erhoehung in einer
Zahlung, `campaign top-up` nur die Einheiten.
"""
import io
import json
import re
import sys
from types import SimpleNamespace

import pytest

from tests.test_escrow_rueckzahlung import (
    FREMD, RELAY, VERTRAG, WALLET, aufgabe, einzahlung, er, rueckzahlung, transfer, usdc_log, wache, wort, wr)

AUFGABE = "0x" + "a1" * 32
ANLAGE = "0x" + "b1" * 32          # Escrow-Transaktion der Anlage, Relay -> Vertrag
EINZAHLUNG_1 = "0x" + "c1" * 32    # Wallet -> Relay, zur Anlage
EINZAHLUNG_2 = "0x" + "c2" * 32    # Wallet -> Relay, zur Aufstockung
ABRECHNUNG = "0x" + "d1" * 32
ZURUECK = "0x" + "e1" * 32
NONCE = "0x" + "f1" * 32
HELFER = "0x" + "8" * 40

# 0.541 bei der Anlage, dann auf 1.000 erhoeht: 0.459 dazu und 0.001 Gebuehr.
ZEILE_ANLAGE = ["140", "0.541000", ANLAGE, "6.0",
                f"bounty-r6 Gruppe 1 (Escrow, {AUFGABE}, Einzahlung {EINZAHLUNG_1})"]
ZEILE_MEHR = ["141", "0.460000", EINZAHLUNG_2, "4.0",
              f"bounty-r6 Gruppe 1, Preisgeld auf 1 USDC (Escrow, {AUFGABE}, Einzahlung {EINZAHLUNG_2})"]


def zahlung(mikro, von=WALLET, status="0x1"):
    """Der Beleg einer x402-Zahlung an den Markt. Er nennt keine Aufgabe."""
    return {"status": status, "logs": [
        usdc_log(von, RELAY, mikro),
        {"address": er.USDC, "topics": ["0x98de", "0x" + "0" * 24 + von.lower()[2:], NONCE], "data": "0x"}]}


def auszahlung(mikro):
    return {"status": "0x1", "logs": [usdc_log(VERTRAG, FREMD, mikro)]}


@pytest.fixture
def welt(monkeypatch):
    """Buch, Markt, Kette und Verlauf mit einer aufgestockten, offenen Aufgabe."""
    w = {
        "buch": [list(ZEILE_ANLAGE), list(ZEILE_MEHR)],
        "markt": {AUFGABE: aufgabe("TSK-AUFSTOCK", AUFGABE, ANLAGE, 1000000,
                                   status="open", phase="active", booked=1000000)},
        "marktfehler": None,
        "eintraege": [],
        "kette": {ANLAGE: einzahlung(AUFGABE, 541000),
                  EINZAHLUNG_2: zahlung(460000)},
        "verlauf": [transfer("0x1", FREMD, WALLET, 5000000),
                    transfer(EINZAHLUNG_1, WALLET, RELAY, 541000),
                    transfer(EINZAHLUNG_2, WALLET, RELAY, 460000)],
        "geschrieben": [],
    }

    def psql(cmd, eingabe):
        if "-c" in cmd:
            # Die Spalte so kuerzen, wie die Abfrage es verlangt.
            kurz = re.search(r"left\(purpose,\s*(\d+)\)", cmd[cmd.index("-c") + 1])
            grenze = int(kurz.group(1)) if kurz else None
            return "\n".join("\t".join([*z[:4], z[4][:grenze]]) for z in w["buch"])
        assert eingabe == er.UPDATE_SQL
        werte = dict(t.split("=", 1) for t in cmd if t.startswith(("neu=", "zid=")))
        w["geschrieben"].append((int(werte["zid"]), werte["neu"]))
        return "UPDATE 1"

    def run(cmd, **kw):
        if cmd[0] == "psql":
            return SimpleNamespace(returncode=0, stdout=psql(cmd, kw.get("input")), stderr="")
        assert cmd[:3] == ["taskmarket", "task", "get"], cmd
        task = w["markt"].get(cmd[3])
        if w["marktfehler"] or not task:
            grund = w["marktfehler"] or f"Task not found: {cmd[3]} (or this is a private task)"
            return SimpleNamespace(returncode=1, stdout="",
                                   stderr=json.dumps({"ok": False, "error": grund}) + "\n")
        return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "data": task}) + "\n", stderr="")

    def stand(wallet):
        return sum(int(t["valueRawInteger"]) * (1 if t["toAddress"] == wallet.lower() else -1)
                   for t in w["verlauf"]) / 1e6

    def urlopen(anfrage, timeout=None):
        """GET /tasks/{id}/campaign/entries, die bezahlten Eintraege."""
        assert f"/api/tasks/{AUFGABE}/campaign/entries?" in anfrage.full_url
        return io.BytesIO(json.dumps({"entries": w["eintraege"], "hasMore": False, "nextCursor": None}).encode())

    monkeypatch.setattr(er, "subprocess", SimpleNamespace(run=run))
    monkeypatch.setattr(er.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(er, "rpc", lambda methode, p: w["kette"].get(p[0]))
    monkeypatch.setattr(wr, "ankr_multichain_url", lambda: "https://rpc.ankr.com/multichain/test")
    monkeypatch.setattr(wr, "_ankr_transfers", lambda wallet, url: list(w["verlauf"]))
    monkeypatch.setattr(wr, "usdc_balance", stand)
    return w


def abgleich(monkeypatch, capsys, *argumente):
    monkeypatch.setattr(sys, "argv", ["escrow_reconcile.py", *argumente])
    code = er.main()
    aus = capsys.readouterr()
    return code, {int(m[2]): m[1] for m in re.finditer(r"^\[(\w+)\] #(\d+) ", aus.out, re.M)}, aus


def waechter(capsys):
    assert wache.main() == 0
    return capsys.readouterr().out


def abrechnen(w, mikro=1000000):
    w["markt"][AUFGABE].update(status="completed", phase="resolved", awards=[
        {"grossAmount": str(mikro // 2), "settlementTxHash": ABRECHNUNG} for _ in range(2)])
    w["kette"][ABRECHNUNG] = auszahlung(mikro)


def erstatten(w, mikro=1000000):
    w["markt"][AUFGABE].update(status="expired", phase="resolved", escrow={"booked": "0"})
    w["kette"][ZURUECK] = rueckzahlung(AUFGABE, mikro)
    w["verlauf"].append(transfer(ZURUECK, VERTRAG, WALLET, mikro))


# --- Der Befund ---------------------------------------------------------------

def test_abgerechnet_werden_anlage_und_aufstockung(welt, monkeypatch, capsys):
    abrechnen(welt)
    code, marken, aus = abgleich(monkeypatch, capsys, "--apply")
    assert marken == {140: "ABGERECHNET", 141: "ABGERECHNET"}, aus.out
    assert welt["geschrieben"] == [(140, "spent"), (141, "spent")]
    assert code == 0


def test_erstattet_werden_anlage_und_aufstockung(welt, monkeypatch, capsys):
    erstatten(welt)
    code, marken, aus = abgleich(monkeypatch, capsys, "--apply")
    assert marken == {140: "ERSTATTET", 141: "ERSTATTET"}, aus.out
    assert welt["geschrieben"] == [(140, "refunded"), (141, "refunded")]
    assert code == 0


def test_der_waechter_meldet_eine_abgerechnete_aufstockung(welt, capsys):
    abrechnen(welt)
    aus = waechter(capsys)
    assert aus.startswith("ABWEICHUNG")
    assert "#140 spent" in aus and "#141 spent" in aus


def test_eine_kampagne_zahlt_beim_aufstocken_keine_gebuehr(welt, monkeypatch, capsys):
    welt["markt"][AUFGABE].update(mode="campaign", reward="1001000")
    erstatten(welt, 1001000)
    _, marken, aus = abgleich(monkeypatch, capsys)
    assert marken == {140: "ERSTATTET", 141: "ERSTATTET"}, aus.out


def test_eine_aufgestockte_kampagne_ist_ausgezahlt(welt, monkeypatch, capsys):
    welt["markt"][AUFGABE].update(mode="campaign", reward="1001000", status="completed", phase="resolved",
                                  escrow={"booked": "0"}, campaign={"settledCount": 2})
    welt["kette"][ABRECHNUNG] = {"status": "0x1", "logs": [
        log for an, mikro in ((FREMD, 541000), (HELFER, 460000)) for log in (
            usdc_log(VERTRAG, an, mikro),
            {"address": VERTRAG, "topics": ["0x731d", AUFGABE, wort(an)],
             "data": wort(an) + format(mikro, "064x")})]}
    welt["eintraege"] = [{"state": "paid", "settledTxHash": ABRECHNUNG}] * 2
    _, marken, aus = abgleich(monkeypatch, capsys, "--apply")
    assert marken == {140: "ABGERECHNET", 141: "ABGERECHNET"}, aus.out
    assert welt["geschrieben"] == [(140, "spent"), (141, "spent")]


def test_mehrere_aufstockungen_derselben_aufgabe(welt, monkeypatch, capsys):
    dritte = "0x" + "c3" * 32
    welt["buch"].append(["142", "0.501000", dritte, "3.0", f"bounty-r6 (Escrow, {AUFGABE}, Einzahlung {dritte})"])
    welt["kette"][dritte] = zahlung(501000)
    welt["markt"][AUFGABE]["reward"] = "1500000"
    abrechnen(welt, 1500000)
    code, marken, aus = abgleich(monkeypatch, capsys)
    assert set(marken.values()) == {"ABGERECHNET"} and len(marken) == 3, aus.out
    assert code == 0


def test_eine_anlage_unter_ihrer_einzahlung_wird_auch_gefunden(welt, monkeypatch, capsys):
    # taskmarket_pay.py laesst sie dort stehen, wenn der Markt die
    # Escrow-Transaktion nicht rechtzeitig nennt.
    welt["buch"] = [["140", "0.541000", EINZAHLUNG_1, "6.0", ZEILE_ANLAGE[4]]]
    welt["kette"][EINZAHLUNG_1] = zahlung(541000)
    welt["markt"][AUFGABE]["reward"] = "541000"
    abrechnen(welt, 541000)
    _, marken, aus = abgleich(monkeypatch, capsys)
    assert marken == {140: "ABGERECHNET"}, aus.out


# --- Schweigeprobe: die Aufgabe ist noch offen ------------------------------------

def test_eine_offene_aufgestockte_aufgabe_liegt(welt, monkeypatch, capsys):
    code, marken, aus = abgleich(monkeypatch, capsys, "--apply")
    assert marken == {140: "LIEGT", 141: "LIEGT"}, aus.out
    assert welt["geschrieben"] == []
    assert code == 0


def test_der_waechter_schweigt_bei_einer_offenen_aufgestockten_aufgabe(welt, capsys):
    assert waechter(capsys).startswith("gleich 2 ")


# --- Was keine Zuordnung ist ----------------------------------------------------

@pytest.mark.parametrize("was, beleg", [
    ("anderer Betrag", zahlung(459000)),
    ("anderer Zahler", zahlung(460000, von=FREMD)),
    ("gescheitert", zahlung(460000, status="0x0")),
    ("kein Beleg", None),
])
def test_der_zweck_allein_ordnet_nichts_zu(welt, monkeypatch, capsys, was, beleg):
    welt["kette"][EINZAHLUNG_2] = beleg
    abrechnen(welt)
    code, marken, _ = abgleich(monkeypatch, capsys, "--apply")
    assert marken == {140: "UNGEKLAERT", 141: "UNGEKLAERT"}, was
    assert welt["geschrieben"] == []
    assert code == 1


def test_ohne_die_zeile_der_anlage_wird_nichts_geschrieben(welt, monkeypatch, capsys):
    welt["buch"] = [ZEILE_MEHR]
    abrechnen(welt)
    code, marken, _ = abgleich(monkeypatch, capsys, "--apply")
    assert marken == {141: "UNGEKLAERT"}
    assert welt["geschrieben"] == []
    assert code == 1


def test_eine_fehlende_buchung_faellt_schon_vor_der_abrechnung_auf(welt, monkeypatch, capsys):
    # Der Markt fuehrt 1.5 USDC, im Buch stehen 1.0 und die Gebuehr.
    welt["markt"][AUFGABE]["reward"] = "1500000"
    code, marken, aus = abgleich(monkeypatch, capsys)
    assert marken == {140: "UNGEKLAERT", 141: "UNGEKLAERT"}
    assert "1.500000" in aus.out
    assert code == 1


def test_eine_teilweise_erstattung_schreibt_nichts(welt, monkeypatch, capsys):
    erstatten(welt, 541000)
    _, _, _ = abgleich(monkeypatch, capsys, "--apply")
    assert welt["geschrieben"] == []


def test_zwei_aufgaben_bleiben_getrennt(welt, monkeypatch, capsys):
    andere, tx = "0x" + "a2" * 32, "0x" + "b2" * 32
    welt["buch"].append(["143", "0.541000", tx, "2.0", "bounty-r6 Gruppe 2"])
    welt["kette"][tx] = einzahlung(andere, 541000)
    welt["markt"][andere] = aufgabe("TSK-ANDERE", andere, tx, 541000, status="open", phase="active", booked=541000)
    abrechnen(welt)
    _, marken, _ = abgleich(monkeypatch, capsys, "--apply")
    assert marken == {140: "ABGERECHNET", 141: "ABGERECHNET", 143: "LIEGT"}
    assert [z for z, _ in welt["geschrieben"]] == [140, 141]


# --- Der Waechter: eine Zeile ohne Aufgabe ist ein Befund, ein Ausfall ist keiner ---

def test_der_waechter_meldet_eine_zeile_ohne_aufgabe(welt, capsys):
    welt["buch"][1][4] = "bounty-r6 mehr Preisgeld"
    aus = waechter(capsys)
    assert aus.startswith("ABWEICHUNG")
    assert "#141 ohne Aufgabe" in aus and "#140" not in aus


def test_eine_aufgabe_die_der_markt_nicht_kennt_ist_ein_befund(welt, monkeypatch, capsys):
    # „Task not found" ist eine Antwort und kein Ausfall.
    del welt["markt"][AUFGABE]
    aus = waechter(capsys)
    assert aus.startswith("ABWEICHUNG")
    assert "#140 ohne Aufgabe" in aus and "#141 ohne Aufgabe" in aus
    code, marken, _ = abgleich(monkeypatch, capsys, "--apply")
    assert marken == {140: "UNGEKLAERT", 141: "UNGEKLAERT"}
    assert welt["geschrieben"] == []
    assert code == 1


@pytest.mark.parametrize("fehler", ["fetch failed","GET /api/tasks/… failed (503)"])
def test_ein_ausfall_des_marktes_ist_kein_ergebnis(welt, monkeypatch, capsys, fehler):
    welt["marktfehler"] = fehler
    assert waechter(capsys).startswith("UNREADABLE #140")
    code, _, aus = abgleich(monkeypatch, capsys, "--apply")
    assert code == 2
    assert "nicht lesbar" in aus.err
    assert welt["geschrieben"] == []
