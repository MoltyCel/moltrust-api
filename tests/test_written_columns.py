"""Every column the code writes exists in the CI database.

The CI schema lacked columns that production has: agents.last_active_at, ten
columns of music_credentials and fantasy_lineups.credential. touch_last_seen
failed in CI on every call, and neither POST /music/credential/issue nor a
fantasy lineup with a credential could be written there, so an error in one of
those writes would have shown in production first (ops FIX-CI-SCHEMA-1223).

The comparison itself is scripts/check_written_columns.py; the invariant
c-written-columns-exist runs the same script against production.
"""
import os
import uuid

import pytest

from scripts import check_written_columns as check


def _ci_schema():
    return check.schema(os.environ["DB_NAME"])


# app_with_lifespan, because some tables are created by the app at startup.
@pytest.mark.asyncio
async def test_every_written_column_exists(app_with_lifespan):
    from app import totp
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        await totp.ensure_table(conn)  # created at the first login, not at startup
    found, _ = check.writes()
    # A reader that finds next to nothing would pass as well.
    assert len({w.table for w in found}) > 50, "the reader no longer sees the writes"
    result = check.findings(found, _ci_schema())
    assert result == [], "\n".join(result)


@pytest.mark.asyncio
async def test_a_missing_column_and_a_missing_table_are_found(app_with_lifespan):
    found, _ = check.writes()
    have = _ci_schema()
    have["agents"] = have["agents"] - {"last_active_at"}
    have.pop("ratings")
    result = check.findings(found, have)
    assert any(r.startswith("agents.last_active_at: no such column") and "app/credits.py" in r
               for r in result)
    assert any(r.startswith("ratings: no such table") for r in result)


# ── the three writes, against the real tables ───────────────────────────────

@pytest.mark.asyncio
async def test_touch_last_seen_writes(credit_test_agent):
    from app.credits import touch_last_seen
    from app.main import db_pool
    did, _ = await credit_test_agent()
    async with db_pool.acquire() as conn:
        # The column default sets last_seen on insert in production, and the
        # write is throttled on it.
        await conn.execute("UPDATE agents SET last_seen = NULL WHERE did = $1", did)
        assert await touch_last_seen(conn, did) is True
        assert await conn.fetchval("SELECT last_active_at FROM agents WHERE did = $1", did)


@pytest.mark.asyncio
async def test_music_credential_is_written_read_and_revoked(async_client, credit_test_agent, monkeypatch):
    from app.main import db_pool
    monkeypatch.setenv("ADMIN_KEY", "test-admin-key")
    did, key = await credit_test_agent()
    r = await async_client.post("/music/credential/issue", headers={"X-API-Key": key}, json={
        "agent_did": did, "tool": "suno", "human_oversight": "partial",
        "rights": "CC-BY-4.0", "track_title": "ci schema", "genre": "ambient"})
    assert r.status_code == 200, r.text
    cid = r.json()["id"]
    try:
        r = await async_client.get(f"/music/credential/agent/{did}")
        assert r.status_code == 200, r.text
        assert [c["id"] for c in r.json()["credentials"]] == [cid]
        r = await async_client.post(f"/music/credential/{cid}/revoke",
                                    headers={"X-Admin-Key": "test-admin-key"},
                                    json={"reason": "ci schema test"})
        assert r.status_code == 200, r.text
        r = await async_client.get(f"/music/verify/{cid}")
        assert r.status_code == 200, r.text
        assert r.json()["revoked"] is True
        assert r.json()["revocationReason"] == "ci schema test"
    finally:
        async with db_pool.acquire() as conn:
            await conn.execute("DELETE FROM music_credentials WHERE id = $1", cid)


@pytest.mark.asyncio
async def test_fantasy_lineup_keeps_its_credential(app_with_lifespan):
    from app import fantasy
    from app.main import db_pool
    did, h = f"did:moltrust:{uuid.uuid4().hex[:16]}", uuid.uuid4().hex
    async with db_pool.acquire() as conn:
        tx = conn.transaction()
        await tx.start()
        try:
            row = await fantasy.insert_lineup(
                conn, did, "contest-1", "custom", "nfl", None, "2026-12-24T18:00:00Z",
                None, {"qb": "x"}, "lh", None, None, h, None, credential={"id": h})
            assert h in row["credential"]
        finally:
            await tx.rollback()


# ── the reader ──────────────────────────────────────────────────────────────

def _columns(source):
    found, open_names = check.writes_in(source, "x.py")
    return {(w.table, w.column) for w in found}, open_names


def test_insert_with_upsert():
    got, _ = _columns('Q = """INSERT INTO public.t (a, b) VALUES ($1, now())\n'
                      '-- c is left out on purpose\n'
                      'ON CONFLICT (a) DO UPDATE SET b = EXCLUDED.b, d = t.d + 1\n'
                      'WHERE t.e IS NULL RETURNING f"""')
    assert got == {("t", "a"), ("t", "b"), ("t", "d")}


def test_update_stops_at_where_and_steps_over_function_arguments():
    got, _ = _columns('Q = ("UPDATE t AS x SET a = coalesce(b, c), from_did = $1, "\n'
                      '     "g = \'where, h = 1\' WHERE i = 2 AND j = 3")')
    assert got == {("t", "a"), ("t", "from_did"), ("t", "g")}


def test_prose_and_docstrings_are_not_statements():
    got, _ = _columns('def f():\n    """INSERT INTO t (a) VALUES (1)"""\n'
                      '    return "please update the set of rules, a = b"\n')
    assert got == set()


def test_names_put_together_at_run_time_are_counted():
    got, open_names = _columns('Q = f"INSERT INTO {t} (a) VALUES (1)"\n'
                               'R = f"INSERT INTO t (a, {c}) VALUES (1, 2)"\n'
                               'S = f"UPDATE {t} SET a = 1"\n'
                               'U = f"UPDATE t SET {pairs} WHERE b = 1"\n')
    assert got == {("t", "a")}
    assert open_names == 4


def test_only_a_table_its_own_writer_creates_may_be_missing():
    found = [check.Write("a", "x", "app/a.py:1"), check.Write("b", "x", "app/a.py:2"),
             check.Write("b", "x", "app/b.py:3"), check.Write("c", "x", "app/c.py:4")]
    created = {"a": {"app/a.py"}, "b": {"app/a.py"}}
    assert check.on_demand(found, {}, created) == {"a"}
    assert check.on_demand(found, {"a": set()}, created) == set()


def test_a_file_left_out_writes_to_sqlite_and_nothing_else():
    for rel in check.SQLITE:
        source = (check.ROOT / rel).read_text(encoding="utf-8")
        # agents/faden_radar.py works in the store that listen_leser opens, itself in this set.
        assert "sqlite3.connect(" in source or (
            "from agents import listen_leser as L" in source and "con = L.oeffnen(" in source
            and "agents/listen_leser.py" in check.SQLITE)
        assert not any(word in source for word in ("asyncpg", "psycopg", "psql", "db_pool"))
        # Each table it writes is one it creates, so none belongs to PostgreSQL.
        assert check.on_demand(check.writes_in(source, rel)[0], {}, check.creators()) == {
            w.table for w in check.writes_in(source, rel)[0]}


def test_a_missing_column_is_red_on_the_command_line(monkeypatch, capsys):
    monkeypatch.setattr(check, "writes", lambda: ([check.Write("t", "a", "app/a.py:1")], 0))
    monkeypatch.setattr(check, "schema", lambda db: {"t": {"b"}})
    assert check.main([]) == 1
    out = capsys.readouterr().out.strip().splitlines()
    assert out[0] == "t.a: no such column, written at app/a.py:1" and out[-1] == "1"
    monkeypatch.setattr(check, "schema", lambda db: {"t": {"a"}})
    assert check.main([]) == 0
    assert capsys.readouterr().out.strip().splitlines()[-1] == "0"


def test_an_unreadable_schema_is_not_green(monkeypatch, capsys):
    def broken(db):
        raise RuntimeError("psql exit 2")
    monkeypatch.setattr(check, "schema", broken)
    assert check.main([]) == 2
    assert capsys.readouterr().out.strip().splitlines()[-1] == "-1"
