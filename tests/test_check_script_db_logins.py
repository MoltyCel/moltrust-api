"""No script logs in to PostgreSQL over the network or with a password.

ops FIX-DB-PASSWORT-SKRIPTE-1223. Three parts: the scan over this repo, the
scan's own cases, and a few real programs run up to their connect call.
"""
import asyncio
import importlib.util
import pathlib
import subprocess
import sys
import types

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
SOCKET_DIR = "/var/run/postgresql"
PASSWORD = "zq-not-a-real-password"

_spec = importlib.util.spec_from_file_location(
    "check_script_db_logins", REPO / "scripts" / "check_script_db_logins.py")
scan = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(scan)


# ── this repo ──

def test_no_script_in_this_repo_names_a_network_host_or_a_password(capsys):
    assert scan.main(["--repo"]) == 0
    assert capsys.readouterr().out.splitlines() == ["0"]


def test_the_scan_reads_the_programs_cron_starts():
    names = {str(p.relative_to(REPO)) for p in scan.repo_files()}
    assert {"agent/ambassador.py", "agents/watchdog.py", "monitor/poll_payments.py",
            "scripts/daily_stats.sh", "scripts/outreach_xmtp.js",
            "workers/content_scout/config.py"} <= names


# ── the scan ──

@pytest.mark.parametrize("suffix, source", [
    (".py", 'asyncpg.connect(host="localhost", user="x")'),
    (".py", 'psycopg2.connect(host=os.environ.get("DB_HOST", "127.0.0.1"))'),
    (".py", 'run(["psql", "-h", "localhost", "-U", "x"])'),
    (".py", 'run(["pg_dump", "--host=localhost", "x"])'),
    (".py", 'run(["psql", "-h", os.environ.get("DB_HOST", "localhost"), "-U", "x"])'),
    (".py", 'host = os.getenv("DB_HOST", "localhost")'),
    (".py", 'run("psql -h localhost -U x -c 1", shell=True)'),
    (".py", 'DSN = "postgresql://x@localhost/x"'),
    (".py", 'DSN = "dbname=x user=x host=localhost"'),
    (".py", 'DB_HOST = "localhost"'),
    (".py", 'DSN = f"postgresql://x:{pw}@db.internal/x"'),
    (".py", 'pw = os.getenv("MOLTSTACK_DB_PW")'),
    (".py", 'env = dict(os.environ, PGPASSWORD=pw)'),
    (".sh", 'psql -h localhost -U "$DB_USER" -c "$1"'),
    (".sh", "pg_dump -U x --host 127.0.0.1 x"),
    (".sh", "PGPASSWORD=$PW psql x"),
    (".js", 'const pool = new Pool({ connectionString: "postgresql://x@localhost/x" });'),
    (".js", "import pg from 'pg';\nnew pg.Pool({ host: 'localhost' });"),
    ("", '#!/usr/bin/env python3\npsycopg2.connect(host="localhost")'),
])
def test_a_network_or_password_login_is_found(suffix, source):
    assert scan.logins(source, suffix)


@pytest.mark.parametrize("suffix, source", [
    (".py", 'asyncpg.connect(user="x", database="x")'),
    (".py", 'run(["psql", "-U", "x", "-d", "x"])'),
    (".py", 'DSN = "postgresql://x@/x"'),
    (".py", 'DSN = "dbname=x user=x"'),
    (".py", 'httpx.get("http://localhost:8000/health")'),
    (".py", 'redis.connect(host="localhost")'),
    (".py", '"""Until 23.12.2026: psql -h localhost, with MOLTSTACK_DB_PW."""'),
    (".py", '# asyncpg.connect(host="localhost")'),
    (".sh", '# psql -h localhost\npsql -U x -d x -c "$1"'),
    (".sh", "psql -d x -c 'select 1'; curl -h localhost"),
    (".sh", "unset PGHOST PGPASSWORD"),
    (".js", 'const pool = new Pool({ host: "/var/run/postgresql", database: "x" });'),
    (".js", "syslogSink({ host: 'localhost', port: 514 })"),
])
def test_the_socket_and_other_services_are_silent(suffix, source):
    assert scan.logins(source, suffix) == []


# ── programs outside the repo ──

def _home(tmp_path):
    for d in ("bin", "scripts", "other/scripts"):
        (tmp_path / d).mkdir(parents=True)
    (tmp_path / "scripts" / "backup.sh").write_text("pg_dump -h localhost x\n")
    (tmp_path / "other" / "scripts" / "weekly.py").write_text("print(1)\n")
    (tmp_path / "bin" / "run").write_text("#!/bin/bash\npsql -d x\n")
    (tmp_path / "scripts" / "off.sh").write_text("psql -h localhost\n")
    return tmp_path


def test_programs_are_read_from_the_command_lines(tmp_path):
    home = _home(tmp_path)
    crontab = ("0 3 * * * /home/moltstack/scripts/backup.sh >> /tmp/x.log 2>&1\n"
               "0 4 * * * cd ~/other && python3 scripts/weekly.py\n"
               "0 5 * * * $HOME/bin/run\n"
               "# 0 6 * * * ~/scripts/off.sh\n"
               f"0 7 * * * {REPO}/scripts/selftest.py\n")
    found = {str(p.relative_to(home.resolve())) for p in scan.programs(crontab, home=home)}
    assert found == {"scripts/backup.sh", "other/scripts/weekly.py", "bin/run"}


@pytest.fixture
def server(tmp_path, monkeypatch):
    home = _home(tmp_path)
    answers = {"systemctl": "", "atq": "", "crontab": ""}
    monkeypatch.setattr(pathlib.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(scan.subprocess, "run", lambda cmd, **k: types.SimpleNamespace(
        stdout=answers[cmd[0]], returncode=0))
    return answers


def test_a_finding_outside_the_repo_is_named(server, capsys):
    server["crontab"] = "0 3 * * * ~/scripts/backup.sh\n"
    assert scan.main([]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "~/scripts/backup.sh:1 names a network host for the database", "1"]


def test_clean_programs_are_silent(server, capsys):
    server["crontab"] = "0 3 * * * cd ~/other && python3 scripts/weekly.py\n"
    assert scan.main([]) == 0
    assert capsys.readouterr().out.splitlines() == ["0"]


def test_an_unreadable_crontab_is_not_zero_findings(monkeypatch, capsys):
    def refused(cmd, **k):
        raise subprocess.CalledProcessError(1, cmd)
    monkeypatch.setattr(scan.subprocess, "run", refused)
    assert scan.main([]) == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")


# ── real programs up to the connect call ──

class Stop(BaseException):
    """Ends the caller at the connect call. Not an Exception: agents catch those."""


@pytest.fixture
def login(monkeypatch, tmp_path):
    """Run an entry point in the server's environment, return its login."""
    import asyncpg

    calls = []

    def record(*args, **kwargs):
        calls.append((args, kwargs))
        raise Stop

    monkeypatch.setattr(asyncpg, "connect", record)
    monkeypatch.setattr(asyncpg, "create_pool", record)
    monkeypatch.setitem(sys.modules, "psycopg2", types.SimpleNamespace(connect=record))
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("DB_HOST", "DB_NAME", "PGHOST", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)

    def run(entry, password=PASSWORD):
        if password:
            monkeypatch.setenv("MOLTSTACK_DB_PW", password)
        else:
            monkeypatch.delenv("MOLTSTACK_DB_PW", raising=False)
        with pytest.raises(Stop):
            entry()
        return calls.pop()
    return run


def _ambassador():
    from agent import ambassador
    asyncio.run(ambassador.init_db())


def _activity():
    from agents import activity
    activity.mark_active("did:moltrust:0000000000000000")


def _watchdog():
    from agents import watchdog
    watchdog.check_erc8004_owners()


def _content_scout():
    from workers.content_scout import db
    asyncio.run(db.connect())


def _auto_repair():
    from scripts import auto_repair
    asyncio.run(auto_repair.main())


@pytest.mark.parametrize("password", [PASSWORD, None], ids=["password set", "password gone"])
@pytest.mark.parametrize("entry", [_ambassador, _activity, _watchdog, _content_scout, _auto_repair])
def test_the_program_asks_for_the_socket_and_hands_over_no_password(entry, password, login):
    args, kwargs = login(entry, password)
    assert args == ()
    assert kwargs.get("host") in (None, SOCKET_DIR)
    assert not kwargs.get("password")
    assert (kwargs["user"], kwargs.get("database") or kwargs.get("dbname")) == ("moltstack", "moltstack")
