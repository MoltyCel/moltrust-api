"""ops FIX-DUMP-KLARTEXT: the daily dump is encrypted while it is written.

pg_dump is a stub that prints a small dump; age is the real program. Without
age the suite is skipped, except where BACKUP_TESTS_REQUIRE_TOOLS=1 is set
(.github/workflows/backup-restore.yml): there a missing tool is a failure, so
the skip cannot hide that nothing ran.
"""
import datetime as dt
import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import time

import pytest

from tests.test_check_offsite_retention import promised

ROOT = pathlib.Path(__file__).resolve().parent.parent
BACKUP_DB = ROOT / "scripts" / "backup_db.sh"
OFFSITE = ROOT / "scripts" / "offsite_backup.sh"
GNUBIN = "/opt/homebrew/opt/coreutils/libexec/gnubin"
MARK = "customer@example.org"
LAST = "PostgreSQL database dump complete"

PG_DUMP_STUB = r'''#!/usr/bin/env bash
echo run >> "$STUB/pg_dump.calls"
printf -- '--\n-- PostgreSQL database dump\n--\nCOPY public.agents (mail) FROM stdin;\ncustomer@example.org\n\\.\n'
if [ -n "${PG_DUMP_STUB_FAIL:-}" ]; then echo "pg_dump: error: server closed the connection" >&2; exit 1; fi
if [ -n "${PG_DUMP_STUB_SHORT:-}" ]; then exit 0; fi
printf -- '--\n-- PostgreSQL database dump complete\n--\n\n\\unrestrict abc\n\n'
'''


def _path() -> str:
    return os.pathsep.join(([GNUBIN] if os.path.isdir(GNUBIN) else []) + [os.environ["PATH"]])


MISSING = [t for t in ("bash", "flock", "timeout", "age", "age-keygen")
           if shutil.which(t, path=_path()) is None]
if os.environ.get("BACKUP_TESTS_REQUIRE_TOOLS") == "1":
    assert not MISSING, f"missing tools: {MISSING}"
pytestmark = pytest.mark.skipif(bool(MISSING), reason=f"missing tools: {MISSING}")


@pytest.fixture
def box(tmp_path):
    stub = tmp_path / "stub"
    stub.mkdir()
    p = stub / "pg_dump"
    p.write_text(PG_DUMP_STUB)
    p.chmod(0o755)
    env = {
        "PATH": f"{stub}{os.pathsep}{_path()}",
        "HOME": str(tmp_path),
        "STUB": str(stub),
        "OFFSITE_DUMP_DIR": str(tmp_path / "backups"),
        "OFFSITE_STATE_DIR": str(tmp_path / "state"),
        "DB_BACKUP_IDENTITY": str(tmp_path / "id.key"),
    }
    subprocess.run(["age-keygen", "-o", str(tmp_path / "id.key")], env=env, check=True,
                   capture_output=True)
    return {"tmp": tmp_path, "dumps": tmp_path / "backups", "stub": stub, "env": env}


def run(box, *args, stdin=None, **extra):
    return subprocess.run(["bash", str(BACKUP_DB), *map(str, args)], capture_output=True,
                          text=True, env=dict(box["env"], **extra), timeout=60, input=stdin)


def decrypt(box, f) -> str:
    return subprocess.run(["age", "-d", "-i", box["env"]["DB_BACKUP_IDENTITY"], str(f)],
                          env=box["env"], check=True, capture_output=True, text=True).stdout


def files(box) -> list:
    return sorted(p.name for p in box["dumps"].iterdir()) if box["dumps"].exists() else []


def calls(box) -> int:
    p = box["stub"] / "pg_dump.calls"
    return len(p.read_text().split()) if p.exists() else 0


def old(path: pathlib.Path, body: bytes, days: float):
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(body)
    t = time.time() - days * 86400
    os.utime(path, (t, t))
    return path


def test_the_dump_on_disk_is_encrypted_and_0600(box):
    p = run(box)
    assert p.returncode == 0, p.stderr
    f = pathlib.Path(p.stdout.strip())
    assert files(box) == [f.name] and f.name.endswith(".sql.age")
    raw = f.read_bytes()
    assert raw.startswith(b"age-encryption.org/v1")
    assert MARK.encode() not in raw and LAST.encode() not in raw
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert stat.S_IMODE(box["dumps"].stat().st_mode) == 0o700
    assert MARK in decrypt(box, f) and LAST in decrypt(box, f)


def test_no_readable_byte_reaches_the_disk_while_pg_dump_runs(box):
    """The state a killed run leaves behind: look at the files mid-dump."""
    (box["stub"] / "pg_dump").write_text(PG_DUMP_STUB.replace(
        "if [ -n \"${PG_DUMP_STUB_FAIL", "sleep 3\nif [ -n \"${PG_DUMP_STUB_FAIL", 1))
    p = subprocess.Popen(["bash", str(BACKUP_DB)], env=box["env"], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE)
    try:
        for _ in range(100):
            if any(n.endswith(".partial") for n in files(box)):
                break
            time.sleep(0.05)
        seen = list(box["dumps"].iterdir())
        assert seen, "no partial file seen"
        for f in seen:
            assert MARK.encode() not in f.read_bytes()
            assert stat.S_IMODE(f.stat().st_mode) == 0o600
    finally:
        assert p.wait(timeout=30) == 0


@pytest.mark.parametrize("how", ["PG_DUMP_STUB_FAIL", "PG_DUMP_STUB_SHORT"])
def test_a_failed_or_short_dump_leaves_no_file_and_deletes_nothing(box, how):
    keep = old(box["dumps"] / "moltstack_20261201_030001.sql.age", b"x", 20)
    p = run(box, **{how: "1"})
    assert p.returncode == 1 and p.stdout == ""
    assert files(box) == [keep.name]


def test_if_missing_writes_once_a_day(box):
    a, b = run(box, "--if-missing"), run(box, "--if-missing")
    assert a.returncode == b.returncode == 0
    assert a.stdout == b.stdout and calls(box) == 1


def test_a_truncated_or_readable_dump_of_today_is_not_complete(box):
    f = pathlib.Path(run(box).stdout.strip())
    assert run(box, "--today").stdout.strip() == str(f)
    whole = f.read_bytes()
    f.write_bytes(whole[:-20])
    assert run(box, "--today").returncode == 1
    assert run(box, "--verify", f).returncode == 1
    # the name says encrypted, the content is a complete readable dump
    f.write_text(f"-- {LAST}\n")
    assert run(box, "--today").returncode == 1
    f.unlink()
    (box["dumps"] / f"moltstack_{dt.datetime.now(dt.timezone.utc):%Y%m%d}_030001.sql").write_text(
        f"-- {LAST}\n")
    assert run(box, "--today").returncode == 1


def test_without_the_identity_nothing_counts_as_complete(box):
    f = run(box).stdout.strip()
    assert run(box, "--verify", f, DB_BACKUP_IDENTITY="/nonexistent").returncode == 1


def test_retention_takes_daily_dumps_after_seven_days_and_nothing_else(box):
    d = box["dumps"]
    old(d / "moltstack_20261201_030001.sql.age", b"x", 9)
    old(d / "moltstack_20261202_030001.sql", b"x", 9)
    old(d / "moltstack_20261220_030001.sql.age", b"x", 3)
    old(d / "moltstack-pre-maintenance-2026-09-20.sql.gz", b"x", 90)
    new = pathlib.Path(run(box).stdout.strip()).name
    assert files(box) == sorted(["moltstack-pre-maintenance-2026-09-20.sql.gz",
                                 "moltstack_20261220_030001.sql.age", new])


def test_encrypt_old_lists_first_and_replaces_only_with_apply(box):
    body = f"{MARK}\n-- {LAST}\n"
    d = box["dumps"]
    f = old(d / "moltstack_20261220_030001.sql", body.encode(), 3)
    named = old(d / "moltstack-pre-maintenance-2026-09-20.sql.gz", b"\x1f\x8bxx", 90)
    p = run(box, "--encrypt-old")
    assert p.returncode == 0 and "wuerde verschluesseln" in p.stdout
    assert files(box) == sorted([f.name, named.name])
    when = f.stat().st_mtime
    assert run(box, "--encrypt-old", "--apply").returncode == 0
    assert files(box) == sorted([f.name + ".age", named.name])      # the other one has to be named
    enc = d / (f.name + ".age")
    assert decrypt(box, enc) == body
    assert stat.S_IMODE(enc.stat().st_mode) == 0o600
    assert abs(enc.stat().st_mtime - when) < 2                      # retention counts from the dump
    assert run(box, "--encrypt-old", "--apply", named).returncode == 0
    assert files(box) == sorted([f.name + ".age", named.name + ".age"])


def test_encrypt_old_keeps_the_original_when_the_check_fails(box):
    f = old(box["dumps"] / "moltstack_20261220_030001.sql", b"x\n", 3)
    other = box["tmp"] / "other.key"
    subprocess.run(["age-keygen", "-o", str(other)], env=box["env"], check=True, capture_output=True)
    foreign = subprocess.run(["age-keygen", "-y", str(other)], env=box["env"], check=True,
                             capture_output=True, text=True).stdout.strip()
    p = run(box, "--encrypt-old", "--apply", DB_BACKUP_RECIPIENT=foreign)
    assert p.returncode == 1
    assert files(box) == [f.name]


def test_encrypt_for_other_writers(box):
    box["dumps"].mkdir()
    out = box["dumps"] / "c1.sql.age"
    assert run(box, "--encrypt", out, stdin=MARK).returncode == 0
    assert decrypt(box, out) == MARK and stat.S_IMODE(out.stat().st_mode) == 0o600
    assert run(box, "--encrypt", out, stdin="again").returncode == 1


# --- with the real restic: what the off-site copy holds ---------------------

real_restic = pytest.mark.skipif(shutil.which("restic", path=_path()) is None
                                 and os.environ.get("BACKUP_TESTS_REQUIRE_TOOLS") != "1",
                                 reason="restic missing")


def offsite_repo(box):
    """A throwaway repository for offsite_backup.sh: (environment, restic)."""
    tmp, env = box["tmp"], box["env"]
    (tmp / "pass").write_text("lab\n")
    (tmp / "offsite.env").write_text(
        f"RESTIC_REPOSITORY={tmp / 'repo'}\nRESTIC_PASSWORD_FILE={tmp / 'pass'}\n")
    # The script names directories of the server; the ones under $HOME are made
    # here, those outside of it are not passed on.
    for d in ("moltstack/logs", "moltguard"):
        (tmp / d).mkdir(parents=True)
    (tmp / "moltstack" / "main.py").write_text("x\n")
    real = shutil.which("restic", path=_path())
    wrapper = box["stub"] / "restic"
    wrapper.write_text('#!/usr/bin/env bash\nargs=()\nfor a in "$@"; do\n'
                       '  case "$a" in /var/*|/etc/*) continue ;; esac\n'
                       '  args+=("$a")\ndone\n'
                       f'exec "{real}" "${{args[@]}}"\n')
    wrapper.chmod(0o755)
    (box["stub"] / "crontab").write_text("#!/usr/bin/env bash\necho '# stub'\n")
    (box["stub"] / "crontab").chmod(0o755)
    env = dict(env, OFFSITE_ENV=str(tmp / "offsite.env"), RESTIC_BIN=str(wrapper),
               OFFSITE_WAIT_MIN="1", RESTIC_REPOSITORY=str(tmp / "repo"), TZ="UTC",
               RESTIC_PASSWORD_FILE=str(tmp / "pass"), RESTIC_CACHE_DIR=str(tmp / "cache"))
    subprocess.run([real, "init"], env=env, check=True, capture_output=True)
    return env, real


def snapshots(env, real) -> list:
    return json.loads(subprocess.run([real, "snapshots", "--json"], env=env, check=True,
                                     capture_output=True, text=True).stdout)


@real_restic
def test_offsite_copy_is_readable_without_the_age_identity(box):
    """offsite_backup.sh against a throwaway repository, two runs. The dump comes
    back from restic with the restic password alone."""
    env, real = offsite_repo(box)
    for _ in range(2):
        p = subprocess.run(["bash", str(OFFSITE)], env=env, capture_output=True, text=True, timeout=120)
        assert p.returncode == 0, p.stdout + p.stderr
    assert calls(box) == 1                       # the second run found the dump of the first
    (box["tmp"] / "id.key").unlink()
    got = subprocess.run([real, "dump", "--tag", "daily-db", "latest", "/moltstack.sql"], env=env,
                         check=True, capture_output=True, text=True).stdout
    assert MARK in got and LAST in got
    # one list of paths per tag over both runs; two snapshots each, because
    # restic keeps the oldest one while the counts are not used up
    snaps = snapshots(env, real)
    groups = {(s["tags"][0], tuple(s["paths"])) for s in snaps}
    assert sorted(t for t, _ in groups) == ["daily", "daily-db"], groups
    assert len(snaps) == 4


@real_restic
def test_changed_secrets_come_back_from_the_offsite_copy(box, tmp_path_factory):
    """ops DEFEKT-SECRETS-SICHERUNG-TAKT-1224: nobody started secrets_backup.sh,
    and the change is in the snapshot all the same."""
    env, real = offsite_repo(box)
    vault = tmp_path_factory.mktemp("vault")            # outside of HOME, as the script demands
    vault.chmod(0o700)
    (vault / "moltrust_secrets.20261012T172552Z.age").write_text("x")
    (box["tmp"] / ".moltrust_secrets").write_text("A=1\nB=2\n")
    (box["tmp"] / "moltguard" / ".env").write_text("C=3\n")
    env.update(SECRETS_BACKUP_DIR=str(vault), SECRETS_BACKUP_IDENTITY=env["DB_BACKUP_IDENTITY"])
    p = subprocess.run(["bash", str(OFFSITE)], env=env, capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stdout + p.stderr
    listed = subprocess.run([real, "ls", "--tag", "daily", "latest"], env=env, check=True,
                            capture_output=True, text=True).stdout.splitlines()
    # MoltGuard's .env is in the snapshot too, encrypted and not as the file itself
    # (ops DEFEKT-MOLTGUARD-ENV-SICHERUNG-1224)
    assert not [ln for ln in listed if ln.endswith("/.env")], listed
    for name, want in (("moltrust_secrets", b"A=1\nB=2\n"), ("moltguard_env", b"C=3\n")):
        newest = max(ln for ln in listed if f"/{name}." in ln)
        raw = subprocess.run([real, "dump", "--tag", "daily", "latest", newest], env=env, check=True,
                             capture_output=True).stdout
        assert raw.startswith(b"age-encryption.org/v1")
        got = subprocess.run(["age", "-d", "-i", env["DB_BACKUP_IDENTITY"]], env=env, check=True,
                             capture_output=True, input=raw).stdout
        assert got == want, name


@real_restic
def test_old_snapshots_leave_under_the_policy(box):
    """ops DEFEKT-RESTIC-AUFBEWAHRUNG-1223. Until 23.12.2026 the dump lay in the
    snapshot of tag daily as a file with the date in its name, so every day was a
    list of paths of its own, and restic applies a policy per list. 60 such days
    and 30 days of a second writer into the same repository, then one run of
    offsite_backup.sh: what stays of each is what 7 daily, 4 weekly and 6 monthly
    promise, and the guard c-offsite-retention sees both states."""
    env, real = offsite_repo(box)
    today = dt.datetime.now(dt.timezone.utc).date()
    days = [today - dt.timedelta(days=i) for i in range(60, 0, -1)]
    old_dumps = box["tmp"] / "old"
    old_dumps.mkdir()

    def old(d, tag, host, *paths):
        subprocess.run([real, "backup", "--tag", tag, "--host", host, "--time", f"{d} 03:30:05",
                        *map(str, paths)], env=env, check=True, capture_output=True)

    for d in days:
        f = old_dumps / f"moltstack_{d:%Y%m%d}_030001.sql"
        f.write_text(f"{d}\n")
        old(d, "daily", "moltstack", f, box["tmp"] / "moltguard")
        f.unlink()
    for d in days[-30:]:
        old(d, "notes", "other", box["tmp"] / "moltguard")
    guard = [sys.executable, "-I", str(ROOT / "scripts" / "check_offsite_retention.py")]
    before = subprocess.run(guard, env=env, capture_output=True, text=True)

    p = subprocess.run(["bash", str(OFFSITE)], env=env, capture_output=True, text=True, timeout=240)
    assert p.returncode == 0, p.stdout + p.stderr
    left = snapshots(env, real)
    held = {t: sorted(s["time"][:10] for s in left if s["tags"] == [t])
            for t in ("daily", "daily-db", "notes")}
    assert held["daily"] == sorted(str(d) for d in promised(days + [today]))
    assert held["notes"] == sorted(str(d) for d in promised(days[-30:]))
    assert held["daily-db"] == [str(today)]

    after = subprocess.run(guard, env=env, capture_output=True, text=True)
    assert before.returncode == 1 and "60 Staende" in before.stdout, before.stdout + before.stderr
    assert after.returncode == 0 and after.stdout.strip() == "0", after.stdout + after.stderr
