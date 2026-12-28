#!/usr/bin/env python3
"""Does MoltGuard run under its own account and with its own database role?

Runs on the server as moltstack (ops FIX-MOLTGUARD-KONTO-1223). Asks:

1. Which account owns the MoltGuard process, and is it in the group moltstack?
2. Which role do MoltGuard's database sessions use? They carry
   `application_name = moltguard`, which PostgreSQL shows to every role.
3. Are the rights of the role those of `ops/account/moltguard_role.sql` in the
   deployed MoltGuard, no more and no less? Less means the file changed and was
   not applied.
4. Can other accounts read ~/.moltrust_secrets?
5. Does MoltGuard ask for payment to BASE_ADDR? It reads the address from a file
   of its own, which has to follow when the address changes.

scripts/check_db_login.py asks how both services log in.

Prints one line per finding and the number of findings last. UNREADABLE and
exit 2 when one of the questions had no answer.

Until the role exists on the server, the check waits for the switch, which is
due by 2027-03-31. From the next day on a missing role is a finding.
"""
from __future__ import annotations

import datetime
import json
import os
import pathlib
import pwd
import re
import subprocess
import sys
import urllib.request

ACCOUNT = "moltguard"
SHARED = "moltstack"
SWITCH_DUE = datetime.date(2027, 3, 31)
HOME = pathlib.Path("/home/moltstack")
ROLE_FILE = HOME / "moltguard/ops/account/moltguard_role.sql"
ENV_FILE = HOME / "moltguard/.env"
SECRETS = HOME / ".moltrust_secrets"

# Every right the role has: (table, right, column); column '' for the rights that
# exist for whole tables only.
RIGHTS_SQL = """
select c.relname, r.name, a.attname
  from pg_class c join pg_attribute a on a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped,
       (values ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')) r(name)
 where c.relnamespace = 'public'::regnamespace and c.relkind in ('r','p','v','m','f')
   and has_column_privilege('moltguard', c.oid, a.attnum, r.name)
union all
select c.relname, r.name, ''
  from pg_class c, (values ('DELETE'), ('TRUNCATE'), ('TRIGGER')) r(name)
 where c.relnamespace = 'public'::regnamespace and c.relkind in ('r','p','v','m','f')
   and has_table_privilege('moltguard', c.oid, r.name)"""

ROLE_SQL = """
select case when rolsuper or rolcreaterole or rolcreatedb or rolreplication or rolbypassrls
            then 'role moltguard has administrator rights' end from pg_roles where rolname = 'moltguard'
union all
select 'role moltguard is a member of ' || r.rolname
  from pg_auth_members m join pg_roles r on r.oid = m.roleid
 where m.member = (select oid from pg_roles where rolname = 'moltguard')
union all
select 'role moltguard may create tables' where has_schema_privilege('moltguard', 'public', 'CREATE')"""


class Unreadable(Exception):
    pass


def ask(sql: str) -> list[list[str]]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
    env["PGPASSFILE"] = os.devnull
    r = subprocess.run(
        ["psql", "-w", "-X", "-tA", "-F", "\t", "-v", "ON_ERROR_STOP=1", "-h", "/var/run/postgresql",
         "-U", "moltstack", "-d", "moltstack", "-c", sql],
        capture_output=True, text=True, timeout=30, env=env)
    if r.returncode:
        raise Unreadable("database: " + (r.stderr.strip().splitlines() or ["no answer"])[-1])
    return [line.split("\t") for line in r.stdout.splitlines() if line]


def granted(role_sql: str) -> dict[tuple[str, str], set[str] | None]:
    """(table, right) -> the columns the file grants, None for the whole table.

    A grant may take several lines. One that this cannot read has no answer: left
    out, it would make a right the file grants look like one too many.
    """
    out: dict[tuple[str, str], set[str] | None] = {}
    for grant in re.findall(r"^GRANT\b[^;]*;", role_sql, re.M | re.I):
        if grant == "GRANT USAGE ON SCHEMA public TO moltguard;":
            continue
        read = re.fullmatch(r"GRANT\s+(.+?)\s+ON\s+(\w+)\s+TO\s+moltguard;", grant, re.S)
        if not read:
            raise Unreadable(f"{ROLE_FILE}: cannot read {' '.join(grant.split())}")
        rights, table = read.groups()
        for right, columns in re.findall(r"([A-Z]+)(?:\s*\(([^)]*)\))?", rights):
            out[table, right] = {c.strip() for c in columns.split(",")} if columns else None
    if not out:
        raise Unreadable(f"{ROLE_FILE} grants nothing")
    return out


def rights_findings(want: dict[tuple[str, str], set[str] | None], rows: list[list[str]]) -> list[str]:
    have: dict[tuple[str, str], set[str]] = {}
    for table, right, column in rows:
        have.setdefault((table, right), set()).add(column)
    out = []
    for key in sorted(want.keys() | have.keys()):
        table, right = key
        if key not in want:
            out.append(f"role moltguard has {right} on {table}, which the role file does not grant")
        elif key not in have:
            out.append(f"role moltguard lacks {right} on {table}, apply the role file")
        elif want[key] is not None and have[key] != want[key]:
            for column in sorted(have[key] - want[key]):
                out.append(f"role moltguard has {right} on {table}.{column}, which the role file does not grant")
            for column in sorted(want[key] - have[key]):
                out.append(f"role moltguard lacks {right} on {table}.{column}, apply the role file")
    return out


def process_account() -> str:
    r = subprocess.run(["systemctl", "show", "moltguard", "-p", "MainPID", "--value"],
                       capture_output=True, text=True, timeout=30)
    pid = int(r.stdout.strip() or 0)
    if not pid:
        raise Unreadable("no process for moltguard")
    try:
        return pwd.getpwuid(os.stat(f"/proc/{pid}").st_uid).pw_name
    except (OSError, KeyError) as e:
        raise Unreadable(f"owner of process {pid}: {e}") from e


def groups() -> list[str]:
    r = subprocess.run(["id", "-Gn", ACCOUNT], capture_output=True, text=True, timeout=30)
    if r.returncode:
        raise Unreadable(f"id {ACCOUNT}: {r.stderr.strip()}")
    return r.stdout.split()


def line_value(path: pathlib.Path, name: str) -> str | None:
    """The value of one named line, never the whole file."""
    hits = re.findall(rf"^\s*(?:export\s+)?{name}=(.*)$", path.read_text(), re.M)
    return re.sub(r"[\"'\s]", "", hits[-1]) if hits else None


def moltguard(path: str) -> dict:
    url = f"http://127.0.0.1:{int(line_value(ENV_FILE, 'PORT') or 3000)}{path}"
    with urllib.request.urlopen(url, timeout=10) as r:  # nosec B310 - fixed scheme and host
        return json.load(r)


def payment_finding() -> list[str]:
    want = line_value(SECRETS, "BASE_ADDR")
    have = moltguard("/api/info").get("payment", {}).get("wallet")
    if not want or not have:
        raise Unreadable("payment address of MoltGuard or BASE_ADDR is missing")
    return [] if want.lower() == have.lower() else [f"MoltGuard asks for payment to {have}, BASE_ADDR is {want}"]


def findings(today: datetime.date) -> list[str]:
    account = process_account()
    if not ask("select 1 from pg_roles where rolname = 'moltguard'"):
        if today <= SWITCH_DUE:
            return []
        return [f"no database role moltguard, due by {SWITCH_DUE}; MoltGuard runs as {account}"]

    out = []
    if account != ACCOUNT:
        out.append(f"MoltGuard runs as {account}, expected {ACCOUNT}")
    if SHARED in groups():
        out.append(f"account {ACCOUNT} is in group {SHARED}")
    moltguard("/health")  # idle sessions close after 30 s, this opens one
    sessions = ask("select usename, count(*) from pg_stat_activity where application_name = 'moltguard' group by 1 order by 1")
    if not sessions:
        raise Unreadable("MoltGuard has no database session")
    out += [f"{n} database session(s) of MoltGuard use role {role}" for role, n in sessions if role != ACCOUNT]
    out += [row[0] for row in ask(ROLE_SQL) if row[0]]
    out += rights_findings(granted(ROLE_FILE.read_text()), ask(RIGHTS_SQL))
    if SECRETS.stat().st_mode & 0o077:
        out.append(f"{SECRETS} is open to other accounts")
    return out + payment_finding()


def main() -> int:
    try:
        found = findings(datetime.datetime.now(datetime.timezone.utc).date())
    except (Unreadable, OSError, ValueError, subprocess.SubprocessError) as e:
        print(f"UNREADABLE: {e}")
        return 2
    for f in found:
        print(f)
    print(len(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
