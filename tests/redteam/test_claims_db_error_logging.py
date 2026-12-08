"""Attack tests for the logging of database errors in update_last_seen
(claim C147), reached through POST /credentials/issue.

Handler alone, unchanged (tests/redteam/lab.py). The database error is one
whose message carries a connection string with a password, as asyncpg's can;
it is raised by a wrapper around the CI pool, only for the statement under
test, so the rest of the request runs for real. Every log record of the
request is read, formatted, with its exception text.
"""
import logging
import traceback

import pytest

import app.main as main
from tests.redteam import factory, factory_b4 as f4, lab
from tests.redteam.factory_b2 import issuer_key  # noqa: F401  fixture


def _all_text(caplog):
    out = []
    for rec in caplog.records:
        out.append(rec.getMessage())
        if rec.exc_info:
            out.append("".join(traceback.format_exception(*rec.exc_info)))
    return "\n".join(out)


@pytest.mark.asyncio
async def test_c147_db_error_logged_by_type_without_connection_string(issuer_key, pool, caplog, monkeypatch):
    """C147: a database error carrying the connection string and password during POST /credentials/issue, and with the database unreachable for the helper itself, leaves no password or connection string in any log record; silence: the log names the exception type and the credential is still issued."""
    caplog.set_level(logging.DEBUG)
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        key = await factory.key_for(conn, did)
    monkeypatch.setattr(main, "db_pool", f4.FailingOnPool(pool, "last_seen"))
    app = lab.isolated_app("issue_vc")
    async with lab.client(app) as c:
        r = await c.post("/credentials/issue", json={"subject_did": did}, headers={"X-API-Key": key})
    assert r.status_code == 200, r.text[:300]

    class DownPool:
        def acquire(self, *a, **kw):
            raise f4.LeakyDbError()
    monkeypatch.setattr(main, "db_pool", DownPool())
    await main.update_last_seen(did)

    text = _all_text(caplog)
    assert "rt-SECRET-pw-4711" not in text
    assert f4.SECRET_DSN not in text and "db.internal" not in text
    named = [rec.getMessage() for rec in caplog.records if "update_last_seen" in rec.getMessage()]
    assert len(named) == 2 and all("LeakyDbError" in m for m in named)
