"""The API logs in to PostgreSQL over the local socket and sends no password.

ops FIX-ASVS-DB-ZUGANG-1223. The real startup and the real route helpers run up
to the connect call; only that call is replaced, and it records its arguments.
One test then connects with them to a stand-in server that asks for a password.
"""
import ast
import asyncio
import pathlib
import socket
import struct
import tempfile
import threading

import asyncpg
import pytest

APP = pathlib.Path(__file__).resolve().parent.parent / "app"
SOCKET_DIR = "/var/run/postgresql"
PASSWORD = "zq-not-a-real-password"


class Stop(BaseException):
    """Ends the caller at the connect call. Not an Exception: startup catches those."""


@pytest.fixture
def on_the_server(monkeypatch, tmp_path):
    """The server's environment, with every password source filled."""
    pgpass = tmp_path / "pgpass"
    pgpass.write_text(f"*:*:*:*:{PASSWORD}\n")
    pgpass.chmod(0o600)
    monkeypatch.delenv("DB_HOST", raising=False)
    monkeypatch.setenv("MOLTSTACK_DB_PW", PASSWORD)
    monkeypatch.setenv("PGPASSWORD", PASSWORD)
    monkeypatch.setenv("PGPASSFILE", str(pgpass))


@pytest.fixture
def connects(monkeypatch):
    """Arguments of the connect call each entry point makes."""
    import psycopg2

    calls = []

    def record(*args, **kwargs):
        calls.append(kwargs)
        raise Stop

    monkeypatch.setattr(asyncpg, "create_pool", record)
    monkeypatch.setattr(psycopg2, "connect", record)

    def run(entry):
        with pytest.raises(Stop):
            entry()
        return calls.pop()
    return run


def _startup():
    from app import main
    asyncio.run(main.startup())


def _explorer():
    from app.explorer import routes
    asyncio.run(routes.get_pool())


def _linkedin():
    from app import linkedin_oauth
    linkedin_oauth._connect()


@pytest.mark.parametrize("entry", [_startup, _explorer, _linkedin])
def test_the_service_uses_the_socket_and_hands_over_no_password(entry, on_the_server, connects):
    kwargs = connects(entry)
    assert kwargs["host"] == SOCKET_DIR
    assert PASSWORD not in map(str, kwargs.values())


def test_startup_does_not_need_the_password_variable(on_the_server, connects, monkeypatch):
    monkeypatch.delenv("MOLTSTACK_DB_PW")
    assert connects(_startup)["host"] == SOCKET_DIR


def test_no_password_leaves_even_when_the_server_asks(on_the_server, connects, monkeypatch):
    received = []
    # Short path: a socket file name may not exceed about 100 bytes.
    with tempfile.TemporaryDirectory(dir="/tmp") as d:
        server = socket.socket(socket.AF_UNIX)
        server.bind(f"{d}/.s.PGSQL.5432")
        server.listen()

        def ask_for_password():
            conn, _ = server.accept()
            with conn:
                conn.settimeout(5)
                conn.recv(4096)                            # startup packet
                conn.sendall(b"R" + struct.pack("!ii", 8, 3))  # cleartext password
                received.append(conn.recv(4096))

        t = threading.Thread(target=ask_for_password, daemon=True)
        t.start()
        monkeypatch.setenv("DB_HOST", d)
        monkeypatch.setenv("PGPORT", "5432")
        kwargs = connects(_startup)
        login = {k: v for k, v in kwargs.items() if k not in ("min_size", "max_size")}
        with pytest.raises((asyncpg.PostgresError, asyncpg.InterfaceError, OSError)):
            asyncio.run(asyncpg.connect(**login, timeout=5))
        t.join(5)
        server.close()
    assert received, "the stand-in server was never asked"
    assert PASSWORD.encode() not in received[0]


def test_another_host_still_gets_the_password(on_the_server, connects, monkeypatch):
    # CI and local labs: a container on localhost that asks for one.
    monkeypatch.setenv("DB_HOST", "localhost")
    kwargs = connects(_startup)
    assert (kwargs["host"], kwargs["password"]) == ("localhost", PASSWORD)


def test_only_db_login_reads_the_host_and_the_password():
    """A second place that reads them is a second way to log in."""
    readers = {}
    for path in APP.rglob("*.py"):
        names = {n.value for n in ast.walk(ast.parse(path.read_text()))
                 if isinstance(n, ast.Constant) and n.value in ("DB_HOST", "MOLTSTACK_DB_PW")}
        if names:
            readers[str(path.relative_to(APP))] = names
    assert readers == {"db_login.py": {"DB_HOST", "MOLTSTACK_DB_PW"}}


def _host_arguments(tree):
    """Literal hosts given to a connect call, a DB settings dict or psql."""
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            for k in n.keywords:
                if k.arg == "host" and isinstance(k.value, ast.Constant) \
                        and getattr(n.func, "attr", "") in ("connect", "create_pool"):
                    yield k.value.value
        elif isinstance(n, ast.Dict):
            keys = {getattr(k, "value", None): v for k, v in zip(n.keys, n.values)}
            if "database" in keys and isinstance(keys.get("host"), ast.Constant):
                yield keys["host"].value
        elif isinstance(n, ast.List) and n.elts and getattr(n.elts[0], "value", None) == "psql":
            args = [getattr(e, "value", None) if isinstance(e, ast.Constant) else None for e in n.elts]
            if "-h" in args and args[args.index("-h") + 1] is not None:
                yield args[args.index("-h") + 1]


def test_no_module_names_a_database_host_itself():
    named = {str(p.relative_to(APP)): hosts for p in APP.rglob("*.py")
             if (hosts := list(_host_arguments(ast.parse(p.read_text()))))}
    assert named == {}


@pytest.mark.parametrize("source", [
    'asyncpg.connect(host="localhost", user="x")',
    'C = {"host": "localhost", "database": "x"}',
    'run(["psql", "-h", "localhost", "-U", "x"])',
])
def test_the_source_scan_finds_a_literal_host(source):
    assert list(_host_arguments(ast.parse(source))) == ["localhost"]
