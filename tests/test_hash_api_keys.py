"""scripts/hash_api_keys.py: dry run, conversion, way back (ops FIX-APIKEY-HASH).

The script converts the whole table, so the tests run it on a copy of api_keys
in a schema of its own, first in the search path of the session. The app keeps
reading public.api_keys; the test that needs the app converts its one row there.
"""
import pathlib
import stat
import uuid
from types import SimpleNamespace

import psycopg2
import pytest
import yaml

import app.main as m
from app.api_key_store import lookup_forms, stored_form
from scripts import hash_api_keys as h

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _key() -> str:
    return f"mt_{uuid.uuid4().hex}"


@pytest.fixture
def files(tmp_path):
    return tmp_path / "a" / "keys.enc", tmp_path / "b" / "open.key"


@pytest.fixture
def db():
    """A session whose api_keys is a private copy: three rows with keys, then one digest."""
    conn = psycopg2.connect(host=m.os.environ.get("DB_HOST", "localhost"), dbname=m.os.environ["DB_NAME"],
                            user="moltstack", password=m.os.environ.get("MOLTSTACK_DB_PW", ""))
    schema = f"tc_hash_{uuid.uuid4().hex[:12]}"
    cur = conn.cursor()
    cur.execute(f"CREATE SCHEMA {schema}")
    cur.execute(f"CREATE TABLE {schema}.api_keys (LIKE public.api_keys INCLUDING ALL)")
    cur.execute(f"SET search_path = {schema}, public")
    old, new = [_key() for _ in range(3)], _key()
    for i, value in enumerate([*old, stored_form(new)]):
        cur.execute("INSERT INTO api_keys (key, email, created_at) VALUES (%s, %s, %s)",
                    (value, f"tc-{i}@test.local", f"2026-0{i + 1}-01"))
    conn.commit()
    yield SimpleNamespace(conn=conn, cur=cur, old=old, new=new)
    conn.rollback()
    cur.execute(f"DROP SCHEMA {schema} CASCADE")
    conn.commit()
    conn.close()


def _rows(db) -> dict:
    db.cur.execute("SELECT email, key FROM api_keys")
    return dict(db.cur.fetchall())


def _insert(db, value: str) -> None:
    db.cur.execute("INSERT INTO api_keys (key, email) VALUES (%s, 'tc-late@test.local')", (value,))


def test_the_dry_run_counts_and_writes_nothing(db, files):
    before = _rows(db)
    assert h.convert(db.conn, False, *files) == {
        "rows": 4, "digest": 1, "to_convert": 3, "other_shape": 0, "both_forms": 0}
    assert _rows(db) == before
    assert not files[0].exists() and not files[1].exists()


def test_apply_converts_every_row_and_keeps_it_findable(db, files):
    before = _rows(db)
    h.convert(db.conn, True, *files)
    db.conn.commit()
    assert _rows(db) == {
        mail: v if v.startswith("sha256:") else stored_form(v) for mail, v in before.items()}
    for key in [*db.old, db.new]:
        db.cur.execute("SELECT count(*) FROM api_keys WHERE key = ANY(%s)", (lookup_forms(key),))
        assert db.cur.fetchone()[0] == 1
        db.cur.execute("SELECT count(*) FROM api_keys WHERE key = ANY(%s)", (lookup_forms(stored_form(key)),))
        assert db.cur.fetchone()[0] == 0
    assert h.convert(db.conn, True, *files)["to_convert"] == 0, "a second run has nothing to do"


def test_the_way_back_restores_the_rows_as_they_were(db, files):
    before = _rows(db)
    h.convert(db.conn, True, *files)
    db.conn.commit()
    assert h.restore(db.conn, False, *files) == {
        "in_rescue_file": 3, "to_restore": 3, "row_gone_or_restored": 0, "stay_digest": 1}
    h.restore(db.conn, True, *files)
    db.conn.commit()
    assert _rows(db) == before
    assert h.restore(db.conn, True, *files)["to_restore"] == 0


def test_the_rescue_file_is_closed_and_never_overwritten(db, files):
    h.convert(db.conn, True, *files)
    db.conn.commit()
    for f in files:
        assert stat.S_IMODE(f.stat().st_mode) == 0o600
        assert not any(k.encode() in f.read_bytes() for k in db.old)
    _insert(db, _key())
    db.conn.commit()
    kept = files[0].read_bytes()
    with pytest.raises(h.Refused, match="earlier run"):
        h.convert(db.conn, True, *files)
    assert files[0].read_bytes() == kept


@pytest.mark.parametrize("place", ["backups/x.enc", "moltstack/data/x.enc"])
def test_the_rescue_file_stays_out_of_what_is_backed_up(place, tmp_path):
    with pytest.raises(h.Refused, match="backed up"):
        h.write_rescue(["k"], h.HOME / place, tmp_path / "open.key")
    assert not (tmp_path / "open.key").exists()


def test_refuses_when_a_key_has_both_forms(db, files):
    _insert(db, db.new)
    with pytest.raises(h.Refused, match="two rows"):
        h.convert(db.conn, True, *files)
    assert not files[0].exists()


def test_a_failure_after_the_rescue_file_leaves_neither_files_nor_changes(db, files, monkeypatch):
    before = _rows(db)

    def broken(cur, changes):
        cur.execute("UPDATE api_keys SET key = 'x' WHERE key = %s", (db.old[0],))
        raise h.Refused("a row changed under the script")

    monkeypatch.setattr(h, "_rewrite", broken)
    with pytest.raises(h.Refused, match="changed under"):
        h.convert(db.conn, True, *files)
    db.conn.rollback()
    assert not files[0].exists() and not files[1].exists()
    assert _rows(db) == before


def test_drop_rescue_needs_apply(files, capsys):
    h.write_rescue(["k"], *files)
    args = ["--drop-rescue", "--rescue-file", str(files[0]), "--rescue-key", str(files[1])]
    assert h.main(args) == 0 and files[0].exists() and files[1].exists()
    assert h.main([*args, "--apply"]) == 0
    assert not files[0].exists() and not files[1].exists()


async def test_the_command_line_default_is_a_dry_run_that_prints_no_key(app_with_lifespan, files, capsys):
    key = _key()
    async with m.db_pool.acquire() as c:
        await c.execute("INSERT INTO api_keys (key, email) VALUES ($1, 'tc-cli@test.local')", key)
    try:
        capsys.readouterr()
        assert h.main(["--rescue-file", str(files[0]), "--rescue-key", str(files[1])]) == 0
        out = capsys.readouterr().out
        assert out.startswith("dry run: rows=") and "mt_" not in out and "sha256:" not in out
        async with m.db_pool.acquire() as c:
            assert await c.fetchval("SELECT count(*) FROM api_keys WHERE key = $1", key) == 1
    finally:
        async with m.db_pool.acquire() as c:
            await c.execute("DELETE FROM api_keys WHERE key = $1", key)


async def test_a_customer_notices_nothing(async_client, monkeypatch):
    """A row from before: the key works, the row is converted under the running
    process, the key still works, also after a reload, and the row's value never does."""
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)
    monkeypatch.setattr(m, "API_KEYS", {"mt_ci_env_only"})
    monkeypatch.setattr(m, "API_KEY_DIGESTS", set())
    key, did = _key(), f"did:moltrust:{uuid.uuid4().hex[:16]}"

    async def status(value):
        return (await async_client.get("/agent/me", headers={"X-API-Key": value})).status_code

    async with m.db_pool.acquire() as c:
        await c.execute("INSERT INTO agents (did, display_name, platform, agent_type) "
                        "VALUES ($1, 'tc-hash', 'test', 'external')", did)
        await c.execute("INSERT INTO api_keys (key, email, owner_did) VALUES ($1, 'tc-old@test.local', $2)", key, did)
    await m.load_api_keys()
    assert await status(key) == 200

    counts, changes = h.plan([key])
    assert counts["to_convert"] == 1
    async with m.db_pool.acquire() as c:
        await c.execute("UPDATE api_keys SET key = $1 WHERE key = $2", changes[key], key)
    assert await status(key) == 200

    m.API_KEY_DIGESTS.clear()
    await m.load_api_keys()
    assert await status(key) == 200
    assert await status(changes[key]) == 403


async def test_linking_an_env_key_keeps_the_owner_of_an_old_row(app_with_lifespan):
    key = _key()
    first, second = (f"did:moltrust:{uuid.uuid4().hex[:16]}" for _ in range(2))
    async with m.db_pool.acquire() as c:
        for did in (first, second):
            await c.execute("INSERT INTO agents (did, display_name, platform, agent_type) "
                            "VALUES ($1, 'tc-hash', 'test', 'external')", did)
        await c.execute("INSERT INTO api_keys (key, email, owner_did) VALUES ($1, 'tc-env@test.local', $2)", key, first)
        await m.link_api_key_to_did(c, key, second)
        rows = await c.fetch("SELECT owner_did FROM api_keys WHERE key = ANY($1::text[])", lookup_forms(key))
    assert [r["owner_did"] for r in rows] == [first]


def test_the_invariant_counts_new_keys_before_and_every_key_after(db, files):
    query = yaml.safe_load(
        (ROOT / "docs/invariants/c-api-key-stored-as-digest.yaml").read_text())["abfrage"]["wert"]

    def value():
        db.cur.execute(query)
        return db.cur.fetchone()[0]

    # The three old rows are older than the first digest: the stock, not a finding.
    assert value() == 0
    late = _key()
    _insert(db, late)
    assert value() == 1
    db.cur.execute("DELETE FROM api_keys WHERE key = %s", (late,))
    h.convert(db.conn, True, *files)
    assert value() == 0
    db.cur.execute("UPDATE api_keys SET key = %s WHERE key = %s", (db.old[2], stored_form(db.old[2])))
    assert value() == 1
