"""scripts/check_db_login.py finds a password login and stays silent without one."""
import importlib.util
import pathlib

import pytest

_spec = importlib.util.spec_from_file_location(
    "check_db_login",
    pathlib.Path(__file__).resolve().parent.parent / "scripts" / "check_db_login.py")
cdl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cdl)

# Shape of `ss -tnpeH 'dport = :5432'`: a service with two connections, a cron
# job with one, all under our own account.
OWN = 1000
SS = [
    'ESTAB 0 0 127.0.0.1:40112 127.0.0.1:5432 users:(("uvicorn",pid=224107,fd=14)) uid:1000 ino:1 sk:1 <->',
    'ESTAB 0 0 127.0.0.1:40114 127.0.0.1:5432 users:(("uvicorn",pid=224107,fd=15)) uid:1000 ino:2 sk:2 <->',
    'ESTAB 0 0 127.0.0.1:40190 127.0.0.1:5432 users:(("python3",pid=2241,fd=7)) uid:1000 ino:3 sk:3 <->',
]


def _run(monkeypatch, capsys, method, pids, ss=SS, uids=None):
    monkeypatch.setattr(cdl.os, "getuid", lambda: OWN)
    monkeypatch.setattr(cdl, "process_uid", lambda pid: (uids or {}).get(pid, OWN))
    monkeypatch.setattr(cdl, "socket_method", lambda: method)
    monkeypatch.setattr(cdl, "main_pid", pids.__getitem__)
    monkeypatch.setattr(cdl.subprocess, "run",
                        lambda *a, **k: type("R", (), {"stdout": "\n".join(ss)}))
    return cdl.main(), capsys.readouterr().out.splitlines()


def test_socket_logins_are_silent(monkeypatch, capsys):
    # The cron job's connection belongs to neither service. 2241 is also a prefix
    # of 224107, which must not make the two the same process.
    pids = {"moltstack": 99, "moltguard": 224, "moltrust-agent": 5}
    assert _run(monkeypatch, capsys, "peer:moltstack", pids) == (0, ["0"])


def test_a_service_on_tcp_is_found(monkeypatch, capsys):
    pids = {"moltstack": 224107, "moltguard": 99, "moltrust-agent": 5}
    assert _run(monkeypatch, capsys, "peer:moltstack", pids) == (
        0, ["moltstack holds 2 TCP connection(s) to PostgreSQL", "1"])


def test_a_service_of_another_account_is_found(monkeypatch, capsys):
    # `ss` does not name the process of another account. 10010 only starts like
    # the account in question.
    foreign = ['ESTAB 0 0 127.0.0.1:40200 127.0.0.1:5432 uid:1001 ino:4 sk:4 <->',
               'ESTAB 0 0 127.0.0.1:40202 127.0.0.1:5432 uid:10010 ino:5 sk:5 <->']
    pids = {"moltstack": 99, "moltguard": 77, "moltrust-agent": 5}
    assert _run(monkeypatch, capsys, "peer:moltstack", pids, ss=SS + foreign, uids={77: 1001}) == (
        0, ["moltguard holds 1 TCP connection(s) to PostgreSQL", "1"])


@pytest.mark.parametrize("method", [
    "scram-sha-256:moltstack", "", "psql: error: fe_sendauth: no password supplied"])
def test_another_login_method_is_found(monkeypatch, capsys, method):
    code, out = _run(monkeypatch, capsys, method, {"moltstack": 1, "moltguard": 2, "moltrust-agent": 3}, ss=[])
    assert (code, out[-1]) == (0, "1")
    assert "socket login" in out[0]


def test_the_ambassador_on_tcp_is_found(monkeypatch, capsys):
    pids = {"moltstack": 99, "moltguard": 5, "moltrust-agent": 2241}
    assert _run(monkeypatch, capsys, "peer:moltstack", pids) == (
        0, ["moltrust-agent holds 1 TCP connection(s) to PostgreSQL", "1"])


def test_a_service_without_process_is_unreadable(monkeypatch, capsys):
    code, out = _run(monkeypatch, capsys, "peer:moltstack", {"moltstack": 1, "moltguard": 0, "moltrust-agent": 3})
    assert (code, out) == (2, ["UNREADABLE: no process for moltguard"])
