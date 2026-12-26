#!/usr/bin/env python3
"""Do the API, MoltGuard and the ambassador log in to PostgreSQL without a password?

Runs on the server, as the account the services run under (ops
FIX-ASVS-DB-ZUGANG-1223, FIX-DB-PASSWORT-SKRIPTE-1223). Two questions:

1. Does PostgreSQL recognise that account on the local socket? Asked with every
   password source switched off. PostgreSQL 16 names the method it applied in
   `system_user`.
2. Does one of the services hold a TCP connection to port 5432? Over TCP the server
   asks for a password, so such a connection was opened with one.

Prints one line per finding and the number of findings last. UNREADABLE and
exit 2 when a service has no process, because nothing was checked then.
"""
import os
import subprocess
import sys

SOCKET_DIR = "/var/run/postgresql"
EXPECTED = "peer:moltstack"
UNITS = ("moltstack", "moltguard", "moltrust-agent")


def tcp_sessions(ss_lines, pid: int) -> int:
    """Connections in `ss -tnpeH` output that belong to process `pid`.

    `ss` names the process only when it runs under our own account. For a service
    with another account (ops FIX-MOLTGUARD-KONTO-1223) the account is compared,
    which `ss -e` prints for every connection.
    """
    uid = process_uid(pid)
    if uid == os.getuid():
        return sum(f"pid={pid}," in line for line in ss_lines)
    return sum(f"uid:{uid}" in line.split() for line in ss_lines)


def findings(method: str, sessions: dict[str, int]) -> list[str]:
    out = []
    if method != EXPECTED:
        out.append(f"socket login is {method!r}, expected {EXPECTED!r}")
    out += [f"{unit} holds {n} TCP connection(s) to PostgreSQL"
            for unit, n in sorted(sessions.items()) if n]
    return out


def socket_method() -> str:
    """`method:identity` as PostgreSQL reports it, or the refusal."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
    env["PGPASSFILE"] = os.devnull
    r = subprocess.run(
        ["psql", "-w", "-X", "-tA", "-h", SOCKET_DIR, "-U", "moltstack",
         "-d", "moltstack", "-c", "select system_user"],
        capture_output=True, text=True, timeout=30, env=env)
    text = r.stderr if r.returncode else r.stdout
    return (text.strip().splitlines() or ["no answer"])[-1]


def process_uid(pid: int) -> int:
    return os.stat(f"/proc/{pid}").st_uid


def main_pid(unit: str) -> int:
    r = subprocess.run(["systemctl", "show", unit, "-p", "MainPID", "--value"],
                       capture_output=True, text=True, timeout=30)
    return int(r.stdout.strip() or 0)


def main() -> int:
    pids = {unit: main_pid(unit) for unit in UNITS}
    silent = [unit for unit, pid in pids.items() if not pid]
    if silent:
        print("UNREADABLE: no process for " + ", ".join(silent))
        return 2
    ss = subprocess.run(["ss", "-tnpeH", "dport = :5432"],
                        capture_output=True, text=True, timeout=30, check=True)
    lines = ss.stdout.splitlines()
    found = findings(socket_method(), {u: tcp_sessions(lines, p) for u, p in pids.items()})
    for f in found:
        print(f)
    print(len(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
