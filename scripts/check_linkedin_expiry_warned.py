#!/usr/bin/env python3
"""Lars is told about the LinkedIn token before it expires (ops DEFEKT-LINKEDIN-ABLAUF-1223).

Until 23.12.2026 nothing announced the expiry: the renewal run took a token that
cannot be renewed as "not due" until the day after. This reads the stored token
itself and asks the two things that have to be true today, not in sixty days:

  known   scripts/zugang_ablauf.py lists the token with the expiry that is
          stored, is quiet until eight days before, has a message for the
          seventh day and one for the day itself, and the message goes out whole
          with the command in it
  sent    once the seventh day is over, the record of sent messages
          (data/zugang_ablauf_gemeldet.json) has this expiry; once the day of
          expiry is over, it has the second message too

Sends nothing and writes nothing. Last line is LINKEDIN EXPIRY WARNED, or the
number of problems. Exit 0, 1, and 2 when the token store cannot be read.
"""
from __future__ import annotations

import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import linkedin_oauth, notify  # noqa: E402
from scripts import zugang_ablauf as warner  # noqa: E402


def expiry_day(tokens: dict | None) -> dt.date | None:
    """The day (UTC) a token that only Lars can renew expires, else None."""
    if not tokens or tokens.get("refreshable"):
        return None
    return dt.datetime.fromisoformat(tokens["access_expires_at"]).astimezone(dt.timezone.utc).date()


def known(expiry: dt.date, listed: list[dict]) -> list[str]:
    entry = next((z for z in listed if z["name"] == warner.LINKEDIN_NAME), None)
    if entry is None:
        return ["the expiry run does not list the LinkedIn token"]
    if entry["ablauf"] != expiry:
        return [f"the expiry run has {entry['ablauf']}, the stored token {expiry}"]
    problems = []
    for left, want in ((30, None), (8, None), (7, "vorlauf"), (1, "vorlauf"), (0, "ablauf")):
        got = warner.stufe(entry, expiry - dt.timedelta(days=left))
        if got != want:
            problems.append(f"{left} days before: {got or 'quiet'}, expected {want or 'quiet'}")
    text = warner.text(entry, expiry - dt.timedelta(days=7), "answer line")
    if linkedin_oauth.REAUTH_COMMAND not in text.splitlines():
        problems.append("the message does not carry the command")
    if notify.kurz_fassen(text, "zugang-abgelaufen")[1] is not None:
        problems.append("the message is longer than what is sent, its steps are cut")
    return problems


def sent(expiry: dt.date, record: dict, today: dt.date) -> list[str]:
    """The run at 04:45 has the whole day; a day counts only once it is over."""
    left = (expiry - today).days
    stages = record.get(warner.schluessel({"name": warner.LINKEDIN_NAME, "ablauf": expiry}), [])
    if left < 0 and "ablauf" not in stages:
        return [f"expired on {expiry} and no message on record for that day"]
    if left < warner.VORLAUF_TAGE and not stages:
        return [f"{left} days left until {expiry} and no message on record"]
    return []


def main(argv=None, *, today: dt.date | None = None) -> int:
    today = today or dt.datetime.now(dt.timezone.utc).date()
    try:
        expiry = expiry_day(linkedin_oauth.load_tokens())
    except Exception as e:  # driver, key or a token without a date: all unreadable
        print(f"UNREADABLE: {type(e).__name__}")
        return 2
    if expiry is None:
        print("no stored token that has to be authorised again by hand")
        print("LINKEDIN EXPIRY WARNED")
        return 0
    # No GitHub calls: only the LinkedIn entry is looked at.
    listed, _, unreadable = warner.sammeln(warner.REGISTER, os.devnull, lambda token: None)
    problems = [u for u in unreadable if u.startswith(warner.LINKEDIN_NAME)] \
        or known(expiry, listed)
    problems += sent(expiry, warner.gemeldet_lesen(
        os.path.join(warner.DATEN, "zugang_ablauf_gemeldet.json")), today)
    for p in problems:
        print(p)
    print(len(problems) if problems else "LINKEDIN EXPIRY WARNED")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
