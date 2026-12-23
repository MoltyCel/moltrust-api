"""Ein abgelaufenes und zurueckgezahltes Escrow gilt im Buch als erstattet.

Am 23.12.2026 stand die Runde-2-Aufgabe TSK-J3R0MDGA mit 5,41 USDC weiter auf
`escrowed`, obwohl das Geld seit dem 16.11. zurueck auf 0xa175 war. Der Markt
nennt den Zustand `expired`; der Abgleich kannte nur `cancelled` und
`refunded`, meldete „Escrow liegt wirklich", und die Wache daneben blieb gruen.

Beide Programme laufen hier bis zur Ausgabe. Ersetzt sind nur die vier
Lesestellen: Buch, Markt, Knoten und Transferverlauf. Die Belege sind die
echten von Base, auf die Logs gekuerzt, die der Abgleich liest.
"""
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_escrow_abschluss as wache  # noqa: E402 - Pfad steht vor dem Import
import escrow_reconcile as er  # noqa: E402
import wallet_reconcile as wr  # noqa: E402

WALLET = "0xa175d51bfe0170738720DAAEc627A84d44dc9Eb9"
RELAY = "0x3c0820e2dabd5feae1fd03b78079dee15c7f83d8"
VERTRAG = "0xddc6cc3e4d11c1f3527b867c7dad4ed9869c33f7"
HOOK = "0x8e28bb2c54443f54030ff9f2bc1f1794c017f0ca"
FREMD = "0x" + "9" * 40

# TSK-J3R0MDGA: am 23.9. eingezahlt, am 30.9. abgelaufen, am 16.11. zurueck.
ID_88 = "0xcae1c4c262e520898f96f2c36deea24ed529c58946904a721922a083a8ecff7b"
ESCROW_88 = "0x03ec9e027592ae7b22846e19c3e89885468952f67f48ac698cee8299dc59faec"
ZURUECK_88 = "0xb263dcbe65959fd164d316b68412f4629aa3e83caf2b01ee7c8ad1121d325cd3"
# TSK-E49N4V7T: abgelaufen am 5.10., das Escrow liegt am 23.12. noch.
ID_89 = "0x17ecab6a82dd441582d0de2bad96efa099b09ad0a5678738f9ba872c4270b0fd"
ESCROW_89 = "0x53710b0379fc211cfd525565ba4c100d077dbeca80e2f30745469af359cfd438"

ZEILE_88 = {"id": 88, "usdc": "5.410000", "mikro": 5410000, "tx": ESCROW_88,
            "alter_tage": 91.2, "zweck": "Bounty round 2, stage 1 (TSK-J3R0MDGA)"}
ZEILE_89 = {"id": 89, "usdc": "0.541000", "mikro": 541000, "tx": ESCROW_89,
            "alter_tage": 83.0, "zweck": "bounty-r2-task2-1 (TSK-E49N4V7T)"}


def wort(adresse):
    return "0x" + "0" * 24 + adresse.lower()[2:]


def usdc_log(von, an, mikro, token=er.USDC):
    return {"address": token, "topics": [er.XFER, wort(von), wort(an)],
            "data": "0x" + format(mikro, "064x")}


def einzahlung(task_id, mikro):
    return {"status": "0x1", "logs": [
        usdc_log(RELAY, VERTRAG, mikro),
        {"address": HOOK, "topics": ["0x9573", task_id], "data": "0x" + format(mikro, "064x")},
        {"address": VERTRAG, "topics": ["0xe0dc", task_id, wort(WALLET)],
         "data": "0x" + format(mikro, "064x") + "0" * 64}]}


def rueckzahlung(task_id, mikro, *, status="0x1", von=VERTRAG, token=er.USDC, gebucht=None):
    return {"status": status, "logs": [
        usdc_log(von, WALLET, mikro, token),
        {"address": von, "topics": ["0x9410", task_id, wort(WALLET)], "data": "0x"},
        {"address": von, "topics": ["0xe4ec", task_id, wort(WALLET)],
         "data": "0x" + format(mikro if gebucht is None else gebucht, "064x")}]}


def transfer(tx, von, an, mikro, token=er.USDC):
    """Eine Zeile, wie ankr_getTokenTransfers sie liefert."""
    return {"contractAddress": token, "transactionHash": tx, "fromAddress": von,
            "toAddress": an.lower(), "valueRawInteger": str(mikro), "timestamp": 1,
            "blockHeight": 1}


def aufgabe(ref, task_id, escrow_tx, reward, *, status, phase, booked):
    return {"id": task_id, "referenceCode": ref, "requester": WALLET, "status": status,
            "phase": phase, "escrowTxHash": escrow_tx, "reward": str(reward), "awards": [],
            "escrow": {"booked": str(booked), "tracked": True}, "refundTo": {"kind": "requester"}}


@pytest.fixture
def welt(monkeypatch):
    """Buch, Markt, Kette und Verlauf am 23.12.2026, je Test veraenderbar."""
    w = {
        "zeilen": [ZEILE_88, ZEILE_89],
        "markt": {
            ID_88: aufgabe("TSK-J3R0MDGA", ID_88, ESCROW_88, 5410000,
                           status="expired", phase="resolved", booked=0),
            ID_89: aufgabe("TSK-E49N4V7T", ID_89, ESCROW_89, 541000,
                           status="open", phase="awaiting_settlement", booked=541000)},
        "kette": {ESCROW_88: einzahlung(ID_88, 5410000),
                  ESCROW_89: einzahlung(ID_89, 541000),
                  ZURUECK_88: rueckzahlung(ID_88, 5410000)},
        "verlauf": [transfer("0x1", "0x" + "8" * 40, WALLET, 11000000),
                    transfer("0x2", WALLET, RELAY, 5410000),
                    transfer("0x3", WALLET, RELAY, 541000),
                    transfer(ZURUECK_88, VERTRAG, WALLET, 5410000)],
        "geschrieben": [],
    }

    def stand(wallet):
        summe = 0
        for t in w["verlauf"]:
            if t["contractAddress"] == er.USDC:
                summe += int(t["valueRawInteger"]) * (1 if t["toAddress"] == wallet.lower() else -1)
        return w.get("kontostand", summe / 1e6)

    monkeypatch.setattr(er, "offene_zeilen", lambda: [dict(z) for z in w["zeilen"]])
    monkeypatch.setattr(er, "rpc", lambda methode, p: w["kette"].get(p[0]))
    monkeypatch.setattr(er, "cli", lambda *a, **k: {"data": w["markt"].get(a[2])})
    monkeypatch.setattr(er, "fortschreiben",
                        lambda zid, neu: w["geschrieben"].append((zid, neu)) or "UPDATE 1")
    monkeypatch.setattr(wr, "ankr_multichain_url", lambda: "https://rpc.ankr.com/multichain/test")
    monkeypatch.setattr(wr, "_ankr_transfers", lambda wallet, url: list(w["verlauf"]))
    monkeypatch.setattr(wr, "usdc_balance", stand)
    return w


def abgleich(monkeypatch, capsys, *argumente):
    monkeypatch.setattr(sys, "argv", ["escrow_reconcile.py", *argumente])
    code = er.main()
    return code, capsys.readouterr()


def zeile_zu(ausgabe, nummer):
    return next(z for z in ausgabe.splitlines() if f" #{nummer} " in z)


# --- Der Befund ---------------------------------------------------------------

def test_abgelaufen_und_zurueckgezahlt_ist_erstattet(welt, monkeypatch, capsys):
    _, aus = abgleich(monkeypatch, capsys)
    zeile = zeile_zu(aus.out, 88)
    assert zeile.startswith("[ERSTATTET]")
    assert ZURUECK_88[:12] in zeile
    assert "liegt wirklich" not in zeile


def test_die_wache_meldet_ein_erstattetes_escrow(welt, capsys):
    wache.main()
    aus = capsys.readouterr().out
    assert aus.startswith("ABWEICHUNG #88 refunded")
    assert "#89" not in aus


def test_apply_schreibt_die_erstattete_zeile_fort_und_nur_sie(welt, monkeypatch, capsys):
    abgleich(monkeypatch, capsys, "--apply")
    assert welt["geschrieben"] == [(88, "refunded")]


# --- Schweigeprobe: das Escrow liegt noch ---------------------------------------

def test_ein_abgelaufenes_escrow_das_noch_liegt_bleibt_stehen(welt, monkeypatch, capsys):
    welt["zeilen"] = [ZEILE_89]
    code, aus = abgleich(monkeypatch, capsys, "--apply")
    assert zeile_zu(aus.out, 89).startswith("[LIEGT]")
    assert "liegt wirklich" in aus.out
    assert welt["geschrieben"] == []
    assert code == 0


def test_die_wache_schweigt_bei_einem_escrow_das_noch_liegt(welt, capsys):
    welt["zeilen"] = [ZEILE_89]
    wache.main()
    assert capsys.readouterr().out.startswith("gleich 1 ")


# --- Was keine Rueckzahlung dieser Aufgabe ist ----------------------------------

@pytest.mark.parametrize("was, beleg, buchung", [
    ("andere Aufgabe", rueckzahlung(ID_89, 5410000), {}),
    ("zu wenig", rueckzahlung(ID_88, 5000000), {"mikro": 5000000}),
    ("gescheitert", rueckzahlung(ID_88, 5410000, status="0x0"), {}),
    ("fremder Absender", rueckzahlung(ID_88, 5410000, von=FREMD), {"von": FREMD}),
    ("fremder Token", rueckzahlung(ID_88, 5410000, token=FREMD), {"token": FREMD}),
    ("anderer Betrag zur Aufgabe", rueckzahlung(ID_88, 5410000, gebucht=541000), {}),
])
def test_ein_anderer_eingang_erstattet_nichts(welt, monkeypatch, capsys, was, beleg, buchung):
    welt["zeilen"] = [ZEILE_88]
    welt["kette"][ZURUECK_88] = beleg
    welt["verlauf"][-1] = transfer(ZURUECK_88, buchung.get("von", VERTRAG), WALLET,
                                   buchung.get("mikro", 5410000), buchung.get("token", er.USDC))
    code, aus = abgleich(monkeypatch, capsys, "--apply")
    assert welt["geschrieben"] == [], was
    # Der Markt fuehrt nichts mehr im Escrow, und die Kette belegt keine
    # Rueckzahlung: das ist offen und nicht „liegt wirklich".
    assert zeile_zu(aus.out, 88).startswith("[UNGEKLAERT]"), was
    assert code == 1


def test_ein_abbruch_ohne_beleg_auf_der_kette_wird_nicht_geschrieben(welt, monkeypatch, capsys):
    welt["zeilen"] = [ZEILE_88]
    welt["markt"][ID_88]["status"] = "cancelled"
    del welt["kette"][ZURUECK_88]
    welt["verlauf"].pop()
    code, _ = abgleich(monkeypatch, capsys, "--apply")
    assert welt["geschrieben"] == []
    assert code == 1


# --- Nicht lesbar ist kein Ergebnis ---------------------------------------------

def test_ein_unvollstaendiger_verlauf_ist_kein_ergebnis(welt, monkeypatch, capsys):
    # Der Index haengt nach: die Rueckzahlung fehlt, der Kontostand kennt sie.
    welt["kontostand"] = 10.459
    welt["verlauf"].pop()
    code, aus = abgleich(monkeypatch, capsys, "--apply")
    assert code == 2
    assert "liegt wirklich" not in aus.out
    assert welt["geschrieben"] == []

    wache.main()
    assert capsys.readouterr().out.startswith("UNREADABLE #88")


def test_ein_eingang_ohne_lesbaren_beleg_ist_kein_ergebnis(welt, monkeypatch, capsys):
    del welt["kette"][ZURUECK_88]
    code, aus = abgleich(monkeypatch, capsys, "--apply")
    assert code == 2
    assert "liegt wirklich" not in aus.out
    assert welt["geschrieben"] == []
