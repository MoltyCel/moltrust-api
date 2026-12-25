"""The API started before PostgreSQL connects by itself once the database answers.

ops DEFEKT-API-START-OHNE-DB-1224. The pool, the tables and the API keys were
read in the startup handlers only. When PostgreSQL was not ready at that moment,
the API ran without them until somebody restarted it: routes with a database
answered 503 and every customer key 403. At boot systemd starts PostgreSQL first.
That leaves a start while PostgreSQL restarts (package updates did that twice
between 09. and 25.12.2026) or after its own start failed.

The API runs as a process of its own here, as in production. Its database port
leads to the test database, but only once the test opens it.
"""
import asyncio
import os
import pathlib
import socket
import subprocess
import sys
import threading
import time
import uuid

import asyncpg
import httpx
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.api_key_store import stored_form  # noqa: E402
from app.db_login import db_login  # noqa: E402
from scripts.check_mcp_caller_address import free_port, wait_for_port  # noqa: E402

DATABASE = (os.getenv("DB_HOST") or "localhost", int(os.getenv("PGPORT") or 5432))


class Gate:
    """A port in front of PostgreSQL. Refuses every connection until open()."""

    def __init__(self):
        self.port = free_port()
        self.server = None

    def open(self):
        self.server = socket.create_server(("127.0.0.1", self.port))
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        if self.server:
            self.server.close()

    def _accept(self):
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            database = socket.create_connection(DATABASE)
            for a, b in ((client, database), (database, client)):
                threading.Thread(target=self._copy, args=(a, b), daemon=True).start()

    @staticmethod
    def _copy(a, b):
        try:
            while data := a.recv(65536):
                b.sendall(data)
        except OSError:
            pass
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class Api:
    def __init__(self, port, log):
        self.url, self.log = f"http://127.0.0.1:{port}", log

    def database(self):
        r = httpx.get(f"{self.url}/health", timeout=30)
        assert r.status_code == 200, r.text
        return r.json()["database"]

    def status(self, key):
        """GET /agent/me: 503 while the keys are not loaded, 403 for a key the API does
        not know, 200 for one with an agent."""
        return httpx.get(f"{self.url}/agent/me", headers={"X-API-Key": key}, timeout=30).status_code

    def output(self):
        return self.log.read_text(errors="replace")


def wait_until(read, wanted, seconds):
    end = time.monotonic() + seconds
    while (got := read()) != wanted and time.monotonic() < end:
        time.sleep(1)
    return got


@pytest.fixture
def gate():
    g = Gate()
    yield g
    g.close()


@pytest.fixture
def start(gate, tmp_path):
    """Starts the API with the gate as its database."""
    running = []

    def _start():
        port, log = free_port(), tmp_path / "api.log"
        env = {**os.environ, "DB_HOST": "127.0.0.1", "PGPORT": str(gate.port), "PYTHONUNBUFFERED": "1"}
        with open(log, "w") as out:
            running.append(subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
                cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT))
        wait_for_port(port)
        return Api(port, log)

    yield _start
    for p in running:
        p.terminate()
    for p in running:
        p.wait(timeout=30)


async def _execute(sql, *args):
    conn = await asyncpg.connect(**db_login())
    try:
        await conn.execute(sql, *args)
    finally:
        await conn.close()


@pytest.fixture
def customer_key():
    """A key that is in the database and nowhere else, like every customer key."""
    key, did = f"mt_{uuid.uuid4().hex}", f"did:moltrust:{uuid.uuid4().hex[:16]}"
    asyncio.run(_execute("INSERT INTO agents (did, display_name, platform, agent_type) "
                         "VALUES ($1, 'tc-late-db', 'test', 'external')", did))
    asyncio.run(_execute("INSERT INTO api_keys (key, owner_did, active) VALUES ($1, $2, TRUE)",
                         stored_form(key), did))
    yield key
    asyncio.run(_execute("UPDATE api_keys SET active = FALSE WHERE owner_did = $1", did))


def test_a_database_that_comes_up_later_is_used_without_a_restart(gate, start, customer_key):
    api = start()
    assert api.database() == "unavailable"
    assert api.status(customer_key) != 200

    gate.open()

    assert wait_until(api.database, "connected", 30) == "connected", api.output()[-3000:]
    # The keys are read last, so a known key means the start is complete.
    assert wait_until(lambda: api.status(customer_key), 200, 20) == 200, api.output()[-3000:]


def test_until_the_keys_are_read_the_api_says_so(gate, start, customer_key):
    """503 for every key and for a signup; the usual answers once the database is there
    (ops FIX-SCHLUESSEL-503-1225)."""
    api = start()
    stranger = f"mt_{uuid.uuid4().hex}"
    signup = {"json": {"email": f"tc-late-{uuid.uuid4().hex[:8]}@test.local"}, "timeout": 30}
    for path in ("/agent/me", "/extendedAgentCard"):  # verify_api_key and _api_key_auth
        r = httpx.get(api.url + path, headers={"X-API-Key": customer_key}, timeout=30)
        assert (r.status_code, r.headers.get("retry-after")) == (503, "5"), r.text
    r = httpx.post(f"{api.url}/auth/signup", **signup)
    assert r.status_code == 503 and "mt_" not in r.text, r.text

    gate.open()

    assert wait_until(lambda: api.status(customer_key), 200, 50) == 200, api.output()[-3000:]
    assert api.status(stranger) == 403
    r = httpx.post(f"{api.url}/auth/signup", **signup)
    assert r.status_code == 200, r.text
    assert api.status(r.json()["api_key"]) != 403


def test_a_start_with_the_database_there_does_not_try_again(gate, start, customer_key):
    gate.open()
    api = start()
    assert api.database() == "connected"
    assert api.status(customer_key) == 200
    assert "trying again" not in api.output()


class PoolThatFailsOnce:
    """Stands in for the pool; the first read of the keys loses the connection."""

    def __init__(self, row):
        self.row, self.reads = row, 0

    def acquire(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def fetch(self, sql):
        self.reads += 1
        if self.reads == 1:
            raise ConnectionResetError
        return [dict(key=self.row)]


async def test_keys_the_start_could_not_read_are_read_later(monkeypatch):
    """The database went away between the pool and the keys."""
    import app.main as m
    from app import reviewer_access

    async def nothing():
        pass

    async def no_second_pool():
        raise AssertionError("the pool is there")

    pool = PoolThatFailsOnce(stored_form("mt_late"))
    monkeypatch.setattr(m, "db_pool", pool)
    monkeypatch.setattr(m, "DB_RETRY_SECONDS", 0)
    monkeypatch.setattr(m, "_db_start_task", None)
    monkeypatch.setattr(m, "API_KEY_DIGESTS", set())
    monkeypatch.setattr(m, "_api_keys_loaded", False, raising=False)
    monkeypatch.setattr(m, "startup", no_second_pool)
    monkeypatch.setattr(reviewer_access, "_start", nothing)

    assert await m.load_api_keys() is False
    assert m._api_keys_loaded is False
    await asyncio.wait_for(m._db_start_task, 10)
    assert m.API_KEY_DIGESTS == set([pool.row]) and pool.reads == 2
    assert m._api_keys_loaded is True
