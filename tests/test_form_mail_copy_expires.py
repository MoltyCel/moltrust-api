"""The daily retention job reaches the mail copy of a form (ops FIX-FORMULAR-KOPIEN-1223).

Runs the real main() of agents/retention_cleanup.py against a database with
nothing to do and a mailbox that holds a two year old copy. Until this job the
copy was still there afterwards, while the database row had been deleted.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import imaplib

import asyncpg

from agents import retention_cleanup
from app import usage


class Mailbox:
    """An IMAP server with folders {name: {uid: (arrival, sender, subject)}}."""

    def __init__(self, folders, capabilities=("IMAP4REV1", "UIDPLUS")):
        self.folders, self.capabilities = folders, capabilities
        self.open, self.writable, self.marked = None, False, set()

    def login(self, user, password):
        return "OK", [b""]

    def list(self):
        return "OK", [f'(\\HasNoChildren) "/" "{n}"'.encode() for n in self.folders] + \
            [b'(\\Noselect \\HasChildren) "/" "Archive"']

    def select(self, name, readonly=False):
        self.open, self.writable = self.folders[name.strip('"')], not readonly
        return "OK", [b"1"]

    def uid(self, command, *args):
        if command == "SEARCH":
            _, _, sender, _, before = args
            before = dt.datetime.strptime(before, "%d-%b-%Y").date()
            hits = [u for u, (d, von, _s) in self.open.items() if d < before and sender.strip('"') in von]
            return "OK", [" ".join(map(str, hits)).encode()]
        uids = [int(u) for u in args[0].split(",")]
        if command == "FETCH":
            out = []
            for u in uids:
                _d, von, betreff = self.open[u]
                out += [(f"1 (UID {u} BODY[HEADER.FIELDS (FROM SUBJECT)] {{9}}".encode(),
                         f"From: {von}\r\nSubject: {betreff}\r\n\r\n".encode()), b")"]
            return "OK", out
        assert self.writable, f"{command} in a folder opened read-only"
        if command == "STORE":
            self.marked |= set(uids)
        elif command == "EXPUNGE":
            for u in uids:
                assert u in self.marked
                del self.open[u]
        return "OK", [b""]

    def expunge(self):
        raise AssertionError("a plain EXPUNGE removes what others marked")

    def logout(self):
        return "BYE", []


def test_the_daily_job_deletes_an_old_copy_and_keeps_a_new_one(tmp_path, monkeypatch):
    today = dt.datetime.now(dt.timezone.utc).date()
    own = "MolTrust Reseller <info@moltrust.ch>"
    box = Mailbox({"INBOX": {
        1: (today - dt.timedelta(days=730), own, "Reseller application: Muster GmbH"),
        2: (today - dt.timedelta(days=30), own, "Reseller application: Neu GmbH"),
        3: (today - dt.timedelta(days=730), "Anna <anna@example.org>", "Frage"),
    }})

    class Conn:
        async def execute(self, sql, *a):
            return "DELETE 0"

        async def close(self):
            return None

    async def connect(**kw):
        return Conn()

    async def rollup_days(conn, days_back):
        return days_back

    async def prune_rollups(conn):
        return 0

    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setenv("MOLTRUST_NOTIFY_STATE_DIR", str(tmp_path / "selftest"))
    monkeypatch.setenv("MAIL_INFO_APP_PASSWORD", "not-real")
    monkeypatch.setattr(asyncpg, "connect", connect)
    monkeypatch.setattr(usage, "rollup_days", rollup_days)
    monkeypatch.setattr(usage, "prune_rollups", prune_rollups)
    monkeypatch.setattr(imaplib, "IMAP4_SSL", lambda *a, **kw: box)
    asyncio.run(retention_cleanup.main())
    assert set(box.folders["INBOX"]) == {2, 3}
