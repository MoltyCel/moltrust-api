#!/usr/bin/env python3
"""The thread radar ran, judged every thread, and its reports arrived.

Guard for ops FADEN-RADAR-0101 (31.12.2026), run daily by scripts/selftest.py
(docs/invariants/c-faden-radar-runs.yaml). The mail digest no longer names list
mail once agents/faden_radar.py covers it, so a radar that stops would take the
list posts out of Lars' sight. It counts in data/listen_inhalt.sqlite:

  pending    posts the radar has not judged for more than 48 hours
  undelivered reports not sent, or not filed in the repository, after 48 hours
  week       1 when the last weekly proposals are older than 9 days
  capped     1 when the last run left a thread or the proposals out because the
             cap of the day was used up (02.01.2027: the drafts ran first)

    python3 scripts/faden_radar_check.py [--store FILE] [--hours 48]

Prints "faden-radar-stuck=<sum> …". No store or no run within 26 hours prints
UNREADABLE and exits 2, so a radar that stopped never reads as a pass.
"""
import argparse
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

STORE = os.path.join(os.path.expanduser("~/moltstack"), "data", "listen_inhalt.sqlite")
RUN_HOURS = 26
WEEK_DAYS = 9       # one every seven days, plus two failed days
CAP = "Tagesdeckel erreicht"


def findings(con, now, hours):
    limit = (now - timedelta(hours=hours)).isoformat()
    week = (now - timedelta(days=WEEK_DAYS)).isoformat()
    first, last_week = (con.execute(f"SELECT {f}(zeit) FROM {t}").fetchone()[0]  # nosec B608 -- constants below
                        for f, t in (("MIN", "radar_laeufe"), ("MAX", "radar_wochen")))
    return {
        "pending": con.execute(
            "SELECT COUNT(*) FROM beitraege b LEFT JOIN radar_beitraege r USING (schluessel) WHERE r.schluessel IS NULL"
            " AND b.status IN ('offen','gelesen','post') AND b.gesehen_am<?", (limit,)).fetchone()[0],
        "undelivered": con.execute("SELECT COUNT(*) FROM radar_versand WHERE zeit<? AND"
                                   " (gesendet IS NULL OR abgelegt IS NULL)", (limit,)).fetchone()[0],
        # A radar younger than that may still owe its first proposals.
        "week": int((last_week or first) < week),
        "capped": con.execute(
            "SELECT EXISTS (SELECT 1 FROM radar_laeufe l LEFT JOIN radar_versand v ON v.zeit=l.zeit"
            " WHERE l.zeit=(SELECT MAX(zeit) FROM radar_laeufe)"
            " AND (instr(l.bericht, ?) OR instr(COALESCE(v.text, ''), ?)))", (CAP, CAP)).fetchone()[0],
    }


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--store", default=STORE)
    ap.add_argument("--hours", type=int, default=48)
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    try:
        con = sqlite3.connect(f"file:{a.store}?mode=ro", uri=True)
        last = con.execute("SELECT MAX(zeit) FROM radar_laeufe").fetchone()[0]
        if not last or last < (now - timedelta(hours=RUN_HOURS)).isoformat():
            print(f"UNREADABLE: kein beendeter Radar-Lauf in {RUN_HOURS} h (letzter: {last or 'keiner'})")
            return 2
        f = findings(con, now, a.hours)
    except (OSError, ValueError, sqlite3.Error) as e:
        print(f"UNREADABLE: {type(e).__name__}: {e}")
        return 2
    total = sum(f.values())
    print(f"faden-radar-stuck={total} " + " ".join(f"{k}={v}" for k, v in f.items()))
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
