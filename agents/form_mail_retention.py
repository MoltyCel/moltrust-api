"""Mail copies of the web forms are deleted twelve months after they arrive
(ops FIX-FORMULAR-KOPIEN-1223).

The contact form and the reseller form send every submission to info@moltrust.ch.
agents/retention_cleanup.py deletes the database row after twelve months; the
mail stayed. This step runs at the end of the same daily job.

    python3 agents/form_mail_retention.py            # list what is due, delete nothing
    python3 agents/form_mail_retention.py --loeschen # delete it

What is deleted: a mail from our own sender whose subject starts like the mail
of a form (formular_mail in agents/mail_agent.py) and which the server received
more than MONTHS months ago, in any folder of the mailbox. A reply, by us or by
the visitor, has another sender or a "Re:" in front and stays.

The candidates come from the server (SEARCH by sender and date of arrival). The
decision is made here on the parsed header, because a server need not decode the
subject before it compares.

UID EXPUNGE (RFC 4315) removes only the messages named. A plain EXPUNGE would
also remove what someone else marked in the same folder, so a server without
UIDPLUS is an error. The run asks for it every day, long before a mail is due.

Each run writes one status file; scripts/check_form_mail_retention.py reads it.
No subject, sender or text reaches a log, the status or Telegram.
"""
from __future__ import annotations

import argparse
import calendar
import datetime as dt
import email
import email.policy
import email.utils
import json
import logging
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agents import mail_agent as MA  # noqa: E402
from app import notify, paths  # noqa: E402

log = logging.getLogger("retention")

MONTHS = 12
STATUS = "form_mail_retention.json"
BATCH = 100
_MONTH = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_UID = re.compile(rb"\bUID (\d+)\b")


class MailboxError(Exception):
    """The mailbox could not be read or changed as this step needs it."""


def status_path() -> str:
    return paths.data(STATUS)


def konto() -> MA.Konto:
    return next(k for k in MA.KONTEN if k.name == "info")


def cutoff(today: dt.date) -> dt.date:
    """The day MONTHS months ago; 29 February becomes the 28th."""
    y, m = divmod(today.year * 12 + today.month - 1 - MONTHS, 12)
    return dt.date(y, m + 1, min(today.day, calendar.monthrange(y, m + 1)[1]))


def _ok(antwort, was: str):
    typ, d = antwort
    if typ != "OK":
        raise MailboxError(f"{was}: {typ}")
    return d


def folders(c) -> list[str]:
    """Every folder that can be opened, quoted as the server lists it."""
    out = []
    for b in _ok(c.list(), "LIST") or []:
        m = MA._LIST_ZEILE.match((b.decode(errors="replace") if isinstance(b, bytes) else str(b)).strip())
        if not m:
            raise MailboxError("LIST: a line is not readable")
        if "\\noselect" not in m.group("attr").lower():
            name = m.group("name").strip()
            out.append(name if name.startswith('"') else f'"{name}"')
    if not out:
        raise MailboxError("LIST: no folder")
    return out


def is_form_mail(kopf: bytes) -> bool:
    msg = email.message_from_bytes(kopf, policy=email.policy.default)
    absender = email.utils.parseaddr(str(msg.get("From", "")))[1].lower()
    betreff = " ".join(str(msg.get("Subject", "")).split())
    return absender in MA.EIGENE_ABSENDER and any(betreff.startswith(a) for a, _ in MA.FORMULAR_MAILS)


def due(c, vor: dt.date) -> list[str]:
    """UIDs of the form mails in the open folder that arrived before `vor`."""
    d = _ok(c.uid("SEARCH", None, "FROM", f'"{sorted(MA.EIGENE_ABSENDER)[0]}"',
                  "BEFORE", f"{vor.day:02d}-{_MONTH[vor.month - 1]}-{vor.year}"), "SEARCH")
    uids = [u.decode() for u in (d[0].split() if d and d[0] else [])]
    out, gelesen = [], 0
    for i in range(0, len(uids), BATCH):
        for teil in _ok(c.uid("FETCH", ",".join(uids[i:i + BATCH]),
                              "(UID BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])"), "FETCH") or []:
            if not isinstance(teil, tuple):
                continue
            m = _UID.search(teil[0])
            if not m:
                raise MailboxError("FETCH: answer without a UID")
            gelesen += 1
            if is_form_mail(teil[1]):
                out.append(m.group(1).decode())
    if gelesen != len(uids):
        raise MailboxError(f"FETCH: {gelesen} of {len(uids)} headers")
    return out


def sweep(c, today: dt.date, *, loeschen: bool) -> dict:
    """{"folders", "due", "deleted", "left"} over the whole mailbox."""
    if "UIDPLUS" not in {str(x).upper() for x in c.capabilities}:
        raise MailboxError("the server does not offer UIDPLUS")
    vor = cutoff(today)
    erg = {"folders": 0, "due": 0, "deleted": 0, "left": 0}
    for ordner in folders(c):
        _ok(c.select(ordner, readonly=True), "EXAMINE")
        erg["folders"] += 1
        uids = due(c, vor)
        erg["due"] += len(uids)
        if uids and loeschen:
            _ok(c.select(ordner), "SELECT")
            for i in range(0, len(uids), BATCH):
                satz = ",".join(uids[i:i + BATCH])
                _ok(c.uid("STORE", satz, "+FLAGS.SILENT", r"(\Deleted)"), "STORE")
                _ok(c.uid("EXPUNGE", satz), "UID EXPUNGE")
            rest = len(due(c, vor))     # asked again, not derived from the answers above
            erg["deleted"] += len(uids) - rest
            erg["left"] += rest
        else:
            erg["left"] += len(uids)
    return erg


def run(*, loeschen: bool, env=None, imap=None, now: dt.datetime | None = None) -> dict:
    """One pass. Writes the status file and returns it; an error is in it, not raised."""
    now = now or dt.datetime.now(dt.timezone.utc)
    doc = {"ts": now.isoformat(timespec="seconds"), "ok": False, "error": ""}
    try:
        # The cron line of the daily job need not load the secrets file: without the
        # variable the same fallback as for Telegram reads it (app/notify.py).
        pw = MA.passwort(konto(), env) or (notify._resolve(konto().passwort_var) if env is None else "")
        if not pw:
            raise MailboxError(f"{konto().passwort_var} not set")
        c = (imap or MA._imap)(konto(), pw)
        try:
            doc.update(sweep(c, now.date(), loeschen=loeschen))
            doc["ok"] = True
        finally:
            try:
                c.logout()
            except Exception as e:  # noqa: BLE001 - the pass is over, its result stands
                log.debug("form mail retention: logout failed: %s", type(e).__name__)
    except MailboxError as e:
        doc["error"] = str(e)
    except Exception as e:  # noqa: BLE001 - reported by the invariant, must not stop the job
        doc["error"] = type(e).__name__
    if loeschen:
        ziel = paths.ensure(status_path())
        with open(ziel + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        os.replace(ziel + ".tmp", ziel)
    log.info("Form mail retention: %s", {k: v for k, v in doc.items() if k != "ts"})
    return doc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--loeschen", action="store_true", help="delete what is due")
    a = ap.parse_args(argv)
    doc = run(loeschen=a.loeschen)
    print(json.dumps(doc))
    return 0 if doc["ok"] else 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(message)s", datefmt="%H:%M:%S")
    sys.exit(main())
