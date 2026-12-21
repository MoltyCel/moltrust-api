#!/usr/bin/env python3
"""Telegram messages to Lars about gates that were already settled (ops GATE-ABBAU-1221).

Decision Lars 21.12.2026 20:03 MEZ: before a Telegram message about a gate goes
out, the coordinator on the Mac checks whether the gate is still open (PR merged
or closed, decision already given, job no longer at the gate). A settled gate is
not reported. The Mac's gate watcher (moltrust-security ops/worker.py
gate-waechter) re-checks every gate message it sent and writes the result to
~/ops-inbox/gate-telegram.json:

  {"stand": "<UTC>", "fenster_h": 24, "geprueft": <n>, "fehler": <n>,
   "liste": [{"ts": ..., "kuerzel": ..., "grund": ...}, ...]}

This script reads that file for the invariant c-telegram-kein-erledigtes-gate:
one line per error, last line the number of errors. A missing, broken,
inconsistent or stale file is UNREADABLE, because silence from the Mac is not
the same as no error.

  python scripts/check_gate_telegram.py [--inbox PATH]
"""
import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

INBOX = Path(os.path.expanduser("~")) / "ops-inbox" / "gate-telegram.json"
# The Mac writes at least daily; two days without a write means the watcher
# stopped, not that nothing happened.
MAX_ALTER = dt.timedelta(hours=48)
ZUKUNFT = dt.timedelta(minutes=10)


def _zeit(s):
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


def check(path: Path, now: dt.datetime) -> list:
    """Lines for the invariant; the last one is the count or UNREADABLE."""
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [f"UNREADABLE: {path} fehlt"]
    except (OSError, ValueError) as exc:
        return [f"UNREADABLE: {path} nicht lesbar ({type(exc).__name__})"]
    try:
        stand = _zeit(d["stand"])
        fehler, liste, geprueft = d["fehler"], d["liste"], d["geprueft"]
    except (KeyError, TypeError, ValueError):
        return [f"UNREADABLE: {path} ohne stand, geprueft, fehler oder liste"]
    if not isinstance(fehler, int) or not isinstance(geprueft, int) or not isinstance(liste, list):
        return [f"UNREADABLE: {path} mit falschen Feldtypen"]
    if fehler != len(liste):
        return [f"UNREADABLE: fehler={fehler}, aber {len(liste)} Einträge in liste"]
    if now - stand > MAX_ALTER:
        return [f"UNREADABLE: Stand {d['stand']} älter als {int(MAX_ALTER.total_seconds() // 3600)} h"]
    if stand - now > ZUKUNFT:
        return [f"UNREADABLE: Stand {d['stand']} liegt in der Zukunft"]
    out = [f"  {e.get('ts', '?')} {e.get('kuerzel', '?')}: {e.get('grund', '?')}"
           for e in liste if isinstance(e, dict)]
    if len(out) != len(liste):
        return ["UNREADABLE: Eintrag in liste ist kein Objekt"]
    out.append(f"  {geprueft} Gate-Meldungen geprüft, Stand {d['stand']}")
    out.append(str(fehler))
    return out


def main(argv=None, now=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--inbox", default=str(INBOX))
    a = ap.parse_args(argv)
    now = now or dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    print("\n".join(check(Path(a.inbox), now)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
