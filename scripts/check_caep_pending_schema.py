#!/usr/bin/env python3
"""Every event of GET /caep/pending passes the schema of its published client.

@moltrust/agent-firewall drops an event that lacks one of its required fields,
and acts on a revocation only under the name `did_revoked`. The caller sees
neither (ops DEFEKT-FIREWALL-CAEP-1229).

Reads every pending event from the database (read only), builds the answer with
app.caep.pending_event, as the route does, and applies the client's rules. One
made-up event per type in EVENT_TYPES goes through as well, so a day without
pending events is not a check of nothing. The route itself is not called: it
allows 120 requests an hour per DID, and a client at its default interval uses
all of them.

The rules are written out here from isValidCaepEvent and the event switch of
@moltrust/agent-firewall 1.0.0 (dist/util/security.js, dist/caep/client.js);
tests/test_caep_firewall_client.py runs the package itself.

Prints one line per finding and the number of findings last. Exit 0, 1, and 2
when the database cannot be read.
"""
from __future__ import annotations

import datetime
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DID = re.compile(r"did:[a-z0-9]+:[a-zA-Z0-9._:%-]{1,200}")
ISO_8601 = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})", re.ASCII)
#: How the table stores a revocation, and the one name the client acts on.
REVOCATIONS = {"agent_revoked", "did_revoked"}
CLIENT_REVOCATION = "did_revoked"


def _text(value, longest: int) -> bool:
    return isinstance(value, str) and 0 < len(value) <= longest


def problems(event: dict, stored_type: str, did: str) -> list[str]:
    """What the client would object to in one event of the answer."""
    out = []
    if not _text(event.get("event_id"), 256):
        out.append("event_id is no string of 1 to 256 characters")
    subject = event.get("subject_did")
    if not _text(subject, 256) or not DID.fullmatch(subject):
        out.append("subject_did is missing or no DID")
    elif subject != did:
        out.append("subject_did is not the DID the event was raised for")
    if not _text(event.get("event_type"), 64):
        out.append("event_type is no string of 1 to 64 characters")
    emitted = event.get("emitted_at")
    if not isinstance(emitted, str) or not ISO_8601.fullmatch(emitted):
        out.append("emitted_at is missing or not ISO 8601 with an offset")
    if not isinstance(event.get("payload"), dict):
        out.append("payload is no object")
    if stored_type in REVOCATIONS and event.get("event_type") != CLIENT_REVOCATION:
        out.append(f"a revocation is named {event.get('event_type')}, the client acts on {CLIENT_REVOCATION}")
    return out


def check(rows, build) -> list[str]:
    """`rows` as stored, `build(row, did)` as the route builds its answer."""
    return [f"{row['event_id']} ({row['event_type']}): {p}"
            for row in rows for p in problems(build(row, row["did"]), row["event_type"], row["did"])]


def made_up(types) -> list[dict]:
    now = datetime.datetime.now(datetime.timezone.utc)
    return [{"event_id": f"evt_check_{t}", "did": "did:moltrust:" + "0" * 16, "event_type": t,
             "payload": "{}", "created_at": now, "expires_at": now} for t in types]


def read_pending() -> list[dict]:
    import psycopg2
    import psycopg2.extras
    from app.db_login import db_login

    login = db_login()
    conn = psycopg2.connect(host=login["host"], dbname=login["database"], user=login["user"],
                            password=login["password"] or None)
    try:
        conn.set_session(readonly=True)
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute("SELECT event_id, did, event_type, payload, created_at, expires_at FROM caep_events "
                    "WHERE acknowledged_at IS NULL AND expires_at > NOW()")
        return cur.fetchall()
    finally:
        conn.close()


def main() -> int:
    try:
        from app.caep import EVENT_TYPES, pending_event
        found = check([*made_up(EVENT_TYPES), *read_pending()], pending_event)
    except Exception as exc:  # noqa: BLE001 - whatever it was, nothing was compared
        print(f"UNREADABLE: {type(exc).__name__}: {str(exc)[:200]}")
        return 2
    for line in found:
        print(f"  {line}")
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
