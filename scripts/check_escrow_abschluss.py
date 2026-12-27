#!/usr/bin/env python3
"""Steht in pool_spend ein Escrow, der laengst abgerechnet ist?

Eine Zeile fuer `f-escrow-abschluss-gebucht`. Liest, schreibt nichts.

    gleich 2 Escrow-Zeilen, keine abgerechnete darunter
    ABWEICHUNG #95 spent — TSK-09GC1Y9D: completed/resolved, abgerechnet …
    ABWEICHUNG #141 ohne Aufgabe — keine Aufgabe zu dieser Escrow-Transaktion …
    UNREADABLE psql: …

f-no-stale-escrow meldet, dass ein Escrow liegt. Diese Pruefung meldet das
Gegenteil: dass einer nicht mehr liegt und die Buchung es nicht weiss. Beides
sieht in der Datenbank gleich aus — `state = 'escrowed'` und ein Datum —, und
nur die zweite Lage ist still: sie macht die erste Meldung unglaubwuerdig,
ohne selbst eine zu erzeugen. Am 16.10.2026 standen drei seit dem 9.10.
ausgezahlte Zeilen weiter auf `escrowed`, und nur ihr Alter hielt sie aus der
Meldung heraus. Drei Tage spaeter haette die Invariante fuenf statt zwei
gezeigt und keine Stelle dieser Zahl angesehen, dass drei davon falsch sind.

Eine Zeile ohne Aufgabe ist seit dem 24.12.2026 ein Befund. Sie wird nie
fortgeschrieben, und bis dahin stand das nur im Bericht des Abgleichs, den
niemand taeglich liest (ops FIX-ESCROW-AUFSTOCKUNG-1223).

Die Beurteilung kommt aus `escrow_reconcile.py` und nicht aus einer zweiten
Abfrage: eine Wache mit eigener Rechnung laeuft gegen den Abschlussweg
auseinander, den sie bewacht.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import escrow_reconcile as er  # noqa: E402 - Pfad steht vor dem Import


def main() -> int:
    try:
        zeilen = er.offene_zeilen()
    except SystemExit as exc:
        print(f"UNREADABLE {exc}")
        return 0

    for z in zeilen:
        if not z["tx"]:
            # Eine Zeile ohne Escrow-Transaktion ist nicht beurteilbar, und
            # b-pool-spend-has-state ist nicht die Stelle, die das faengt.
            print(f"UNREADABLE #{z['id']} ohne tx_hash")
            return 0
    try:
        urteile = er.beurteile_alle(zeilen)
    except er.NichtLesbar as exc:
        # Auch ein fehlendes BASE_RPC: das ist keine Abweichung in der
        # Buchhaltung, sondern eine Pruefung, die nicht gelesen hat.
        print(f"UNREADABLE #{exc.zeile_id}: {exc}")
        return 0
    abweichend = []
    for z, neu, text, task, offen in urteile:
        # Eine teils ausgezahlte und geschlossene Kampagne schreibt der Abgleich
        # nicht fort. Schwiege die Wache dazu, zaehlte f-no-stale-escrow die
        # Zeile nach 14 Tagen als liegendes Escrow.
        if neu in er.SCHREIBBAR or task is None or (offen and er.ist_kampagne(task)):
            was = neu or ("von Hand" if task else "ohne Aufgabe")
            abweichend.append(f"#{z['id']} {was} — {text}")

    if abweichend:
        print("ABWEICHUNG " + "; ".join(abweichend)[:800])
    else:
        print(f"gleich {len(urteile)} Escrow-Zeilen, keine abgerechnete darunter")
    return 0


if __name__ == "__main__":
    sys.exit(main())
