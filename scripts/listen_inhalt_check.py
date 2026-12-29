#!/usr/bin/env python3
"""No list message drops out unread, and no unread one passes as "nothing relevant".

Guard for ops LISTEN-INHALT-1228 (29.12.2026), run daily by scripts/selftest.py
(docs/invariants/c-listen-every-post-read.yaml). It compares what
scripts/w3c_listwatch.py counts as seen (state/w3c_listwatch.json) with what
agents/listen_leser.py has on file (data/listen_inhalt.sqlite) and counts:

  lost      seen by the ListWatch, but not in the reader's store
  verdict   marked as read without a verdict of a model
  overdue   open for more than 48 hours: model or archive down too long
  silent    a run left messages open and its report does not say "Nicht gelesen"

    python3 scripts/listen_inhalt_check.py [--state FILE] [--store FILE] [--hours 48]

Prints "listen-unread-hidden=<sum> …". When a file is missing or no run ended
within 26 hours it prints UNREADABLE and exits 2, so a reader that stopped never
reads as a pass (same reason as in scripts/listwatch_skip_check.py).
"""
import argparse
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

BASE = os.path.expanduser("~/moltstack")
STATE = os.path.join(BASE, "state", "w3c_listwatch.json")
STORE = os.path.join(BASE, "data", "listen_inhalt.sqlite")
RUN_HOURS = 26


def findings(state, con, now, hours):
    """{"lost": n, "verdict": n, "overdue": n, "silent": n}"""
    have = {r[0] for r in con.execute("SELECT schluessel FROM beitraege WHERE status<>'kontext'")}
    seen = {f"{lst}/{mon}/{mid}" for lst, months in state.get("lists", {}).items()
            for mon, mids in months.items() for mid in mids}
    limit = (now - timedelta(hours=hours)).isoformat()
    silent = 0
    for still_open, report in con.execute("SELECT offen, bericht FROM laeufe WHERE zeit>?", (limit,)):
        m = re.search(r"^Nicht gelesen: (\d+)", report or "", re.M)
        silent += not m or int(m.group(1)) != still_open
    return {
        "lost": len(seen - have),
        "verdict": con.execute("SELECT COUNT(*) FROM beitraege WHERE status='gelesen' AND"
                               " (modell IS NULL OR punkte IS NULL OR COALESCE(grund,'')='')").fetchone()[0],
        "overdue": con.execute("SELECT COUNT(*) FROM beitraege WHERE status='offen' AND gesehen_am<?",
                               (limit,)).fetchone()[0],
        "silent": silent,
    }


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default=STATE)
    ap.add_argument("--store", default=STORE)
    ap.add_argument("--hours", type=int, default=48)
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    try:
        with open(a.state, encoding="utf-8") as f:
            state = json.load(f)
        con = sqlite3.connect(f"file:{a.store}?mode=ro", uri=True)
        last = con.execute("SELECT MAX(zeit) FROM laeufe").fetchone()[0]
        if not last or last < (now - timedelta(hours=RUN_HOURS)).isoformat():
            print(f"UNREADABLE: kein beendeter Leselauf in {RUN_HOURS} h (letzter: {last or 'keiner'})")
            return 2
        f = findings(state, con, now, a.hours)
    except (OSError, ValueError, sqlite3.Error) as e:
        print(f"UNREADABLE: {type(e).__name__}: {e}")
        return 2
    total = sum(f.values())
    print(f"listen-unread-hidden={total} " + " ".join(f"{k}={v}" for k, v in f.items()))
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
