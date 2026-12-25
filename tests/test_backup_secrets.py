"""ops DEFEKT-SECRETS-SICHERUNG-TAKT-1224: a changed ~/.moltrust_secrets is in
the backup of the next night. ops DEFEKT-MOLTGUARD-ENV-SICHERUNG-1224: so is every
other file with credentials, and the guard looks at each of them alone.

Until 24.12.2026 secrets_backup.sh ran only by hand. The nightly
offsite_backup.sh copied its directory without asking whether the newest file in
it was older than the last change, and no invariant asked either.

age is the real program, restic a stub that notes which encrypted files exist at
the moment of the copy. The same with the real restic: tests/test_backup_db.py.
"""
import json
import os
import pathlib
import re
import shutil
import subprocess
import time

import pytest
import yaml

from tests.test_backup_repair import BACKUP_DB_STUB, MISSING, _path

ROOT = pathlib.Path(__file__).resolve().parent.parent
SECRETS = ROOT / "scripts" / "secrets_backup.sh"
OFFSITE = ROOT / "scripts" / "offsite_backup.sh"
INVARIANT = ROOT / "docs" / "invariants" / "c-secrets-backup-current.yaml"
VALUE = "only-a-test-value"
STALE = "moltrust_secrets.20261012T172552Z.age"
# Name of the encrypted files and path of the original below $HOME. MUST as in the
# script, FOUND has one file for each kind of pattern there.
MUST = {
    "moltrust_secrets": ".moltrust_secrets",
    "moltguard_env": "moltguard/.env",
    "taskmarket_keystore.json": ".taskmarket/keystore.json",
}
FOUND = {
    "pgpass": ".pgpass",
    "some_key": ".some_key",
    "some-key.json": ".some-key.json",
    "ssh_id_lab": ".ssh/id_lab",
    "newservice_env": "newservice/.env",
    "newservice_env.lab": "newservice/.env.lab",
    "newservice_lab.env": "newservice/lab.env",
    "newservice_secrets_ONE": "newservice/secrets/ONE",
}
FILES = {**MUST, **FOUND}
OTHERS = [n for n in FILES if n != "moltrust_secrets"]
# The keys to the backup itself, the key of hash_api_keys.py, and what is no credential.
NOT_SAVED = (".config/age/secrets.key", ".config/restic/offsite.env", ".config/api-key-rescue/open.key",
             ".ssh/id_lab.pub", ".ssh/known_hosts", "newservice/.env.example", "newservice/.env.bak-1", "newservice/main.py")

pytestmark = pytest.mark.skipif(bool(MISSING), reason=f"missing tools: {MISSING}")

RESTIC_STUB = r'''#!/usr/bin/env bash
case " $* " in
  *" backup --tag daily "*) printf '%s\n' "$@" > "$STUB/daily.args"; ls "$SECRETS_BACKUP_DIR" > "$STUB/at_copy" ;;
  *" snapshots "*) echo '[{"short_id":"1a2b3c4d","time":"2026-12-24T03:30:05+00:00"}]' ;;
esac
'''


@pytest.fixture
def host(tmp_path):
    """A server in a directory. The vault lies outside of HOME, as the script demands."""
    home, stub, vault = tmp_path / "home", tmp_path / "stub", tmp_path / "vault"
    for d in (home, stub, vault, home / "backups"):
        d.mkdir()
    vault.chmod(0o700)
    for name, body in (("restic", RESTIC_STUB), ("backup_db.sh", BACKUP_DB_STUB),
                       ("crontab", "#!/usr/bin/env bash\necho '# stub'\n")):
        (stub / name).write_text(body)
        (stub / name).chmod(0o755)
    (tmp_path / "pass").write_text("lab\n")
    (tmp_path / "offsite.env").write_text(
        f"RESTIC_REPOSITORY=/nowhere\nRESTIC_PASSWORD_FILE={tmp_path / 'pass'}\n")
    key = str(tmp_path / "id.key")
    env = {
        "PATH": f"{stub}{os.pathsep}{_path()}", "HOME": str(home), "STUB": str(stub),
        "SECRETS_BACKUP_DIR": str(vault), "SECRETS_BACKUP_IDENTITY": key,
        "DB_BACKUP_IDENTITY": key, "BACKUP_DB_SCRIPT": str(stub / "backup_db.sh"),
        "RESTIC_BIN": str(stub / "restic"), "OFFSITE_ENV": str(tmp_path / "offsite.env"),
        "OFFSITE_DUMP_DIR": str(home / "backups"), "OFFSITE_STATE_DIR": str(tmp_path / "state"),
        "OFFSITE_WAIT_MIN": "1",
    }
    subprocess.run(["age-keygen", "-o", key], env=env, check=True, capture_output=True)
    for name in OTHERS:                    # saved already, so a test sees only its own change
        put(home, name, f"{name}={VALUE}")
        (vault / f"{name}.20991231T000000Z.age").write_text("x")
    return {"tmp": tmp_path, "home": home, "stub": stub, "vault": vault, "env": env}


def put(home, name, text):
    path = home / FILES[name]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def change(host, text, name="moltrust_secrets"):
    put(host["home"], name, text)
    time.sleep(1.1)        # the name of a backup carries whole seconds


def sh(host, script, *args, **extra):
    return subprocess.run(["bash", str(script), *args], env=dict(host["env"], **extra),
                          capture_output=True, text=True, timeout=120)


def of(name, files) -> list:
    """The encrypted files of one original; a_env. must not take a_env.lab. too."""
    return sorted(f for f in files if re.match(re.escape(name) + r"\.\d{8}T", f))


def vault(host, name="moltrust_secrets") -> list:
    return of(name, (p.name for p in host["vault"].iterdir()))


def fresh(host):
    """No encrypted file yet, every original is there."""
    for p in host["vault"].iterdir():
        p.unlink()
    change(host, "A=1\n")


def opened(host, name) -> str:
    return subprocess.run(["age", "-d", "-i", host["env"]["SECRETS_BACKUP_IDENTITY"],
                           str(host["vault"] / name)], env=host["env"], check=True,
                          capture_output=True, text=True).stdout


def clock_ahead(host, hours):
    """date answers as if it were later; an explicit -d still wins."""
    real = shutil.which("date", path=_path())
    (host["stub"] / "date").write_text(
        f'#!/usr/bin/env bash\nexec "{real}" -d "+{hours} hours" "$@"\n')
    (host["stub"] / "date").chmod(0o755)


# --- the nightly run --------------------------------------------------------

def test_a_change_is_encrypted_before_the_nightly_copy(host):
    (host["vault"] / STALE).write_text("x")
    change(host, f"A=1\nB={VALUE}\n")
    p = sh(host, OFFSITE)
    assert p.returncode == 0, p.stdout + p.stderr
    at_copy = [n for n in (host["stub"] / "at_copy").read_text().split()
               if n.startswith("moltrust_secrets.")]
    assert len(at_copy) == 2 and at_copy[0] == STALE, at_copy
    assert opened(host, at_copy[1]) == f"A=1\nB={VALUE}\n"
    assert str(host["vault"]) in (host["stub"] / "daily.args").read_text().splitlines()
    assert VALUE not in p.stdout + p.stderr


def test_unchanged_secrets_add_no_file(host):
    change(host, "A=1\n")
    assert sh(host, OFFSITE).returncode == 0
    first = vault(host)
    time.sleep(1.1)
    assert sh(host, OFFSITE).returncode == 0
    assert len(first) == 1 and vault(host) == first
    change(host, "A=2\n")
    assert sh(host, OFFSITE).returncode == 0
    assert len(vault(host)) == 2 and opened(host, vault(host)[-1]) == "A=2\n"


def test_a_failed_secrets_backup_does_not_cost_the_rest_of_the_copy(host):
    change(host, "A=1\n")
    p = sh(host, OFFSITE, SECRETS_BACKUP_IDENTITY="/nonexistent")
    assert p.returncode == 0, p.stdout + p.stderr
    assert (host["stub"] / "daily.args").exists() and vault(host) == []
    assert "Zugangsdaten nicht vollstaendig gesichert" in p.stdout
    assert sh(host, SECRETS, "--check-age", "0").stdout.splitlines()[-1] == "1"


def test_a_plaintext_copy_in_home_does_not_stop_the_nightly_run(host):
    change(host, "A=1\n")
    (host["home"] / ".moltrust_secrets.bak-x").write_text("A=1\n")
    p = sh(host, OFFSITE)
    assert p.returncode == 0, p.stdout + p.stderr
    assert (host["stub"] / "at_copy").read_text().count("moltrust_secrets.") == 1


def test_every_file_with_credentials_is_in_the_nightly_copy(host):
    """ops DEFEKT-MOLTGUARD-ENV-SICHERUNG-1224: only ~/.moltrust_secrets was."""
    fresh(host)
    for path in NOT_SAVED:
        (host["home"] / path).parent.mkdir(parents=True, exist_ok=True)
        (host["home"] / path).write_text("x\n")
    change(host, json.dumps({"encryptedKey": VALUE}), "taskmarket_keystore.json")   # no line A=1
    p = sh(host, OFFSITE)
    assert p.returncode == 0, p.stdout + p.stderr
    assert VALUE not in p.stdout + p.stderr
    at_copy = (host["stub"] / "at_copy").read_text().split()
    for name, path in FILES.items():
        mine = of(name, at_copy)
        assert len(mine) == 1, (name, at_copy)
        assert opened(host, mine[0]) == (host["home"] / path).read_text(), name
    assert len(at_copy) == len(FILES), at_copy
    assert guard(host, "0") == ["0"]


def test_only_the_changed_file_gets_a_new_backup(host):
    fresh(host)
    assert sh(host, SECRETS).returncode == 0
    time.sleep(1.1)
    change(host, "A=2\n", "moltguard_env")
    assert sh(host, SECRETS, "--if-changed").returncode == 0
    assert {n: len(vault(host, n)) for n in FILES} == {n: 1 + (n == "moltguard_env") for n in FILES}
    assert opened(host, vault(host, "moltguard_env")[-1]) == "A=2\n"


def test_a_missing_file_does_not_cost_the_others(host):
    fresh(host)
    (host["home"] / FILES["moltguard_env"]).unlink()
    p = sh(host, SECRETS)
    assert p.returncode == 1 and "moltguard/.env" in p.stderr, p.stderr
    assert {n: len(vault(host, n)) for n in FILES} == {n: int(n != "moltguard_env") for n in FILES}


def test_a_backup_that_does_not_open_leaves_no_file(host):
    """It would be the newest one, and the next night would find nothing to do."""
    change(host, "A=1\n")
    other = host["tmp"] / "other.key"
    subprocess.run(["age-keygen", "-o", str(other)], env=host["env"], check=True, capture_output=True)
    foreign = subprocess.run(["age-keygen", "-y", str(other)], env=host["env"], check=True,
                             capture_output=True, text=True).stdout.strip()
    assert sh(host, SECRETS, SECRETS_BACKUP_RECIPIENT=foreign).returncode == 1
    assert vault(host) == []


# --- the guard --------------------------------------------------------------

def guard(host, *args, **extra):
    p = sh(host, SECRETS, "--check-age", *args, **extra)
    assert VALUE not in p.stdout + p.stderr
    return p.stdout.strip().splitlines()


def test_the_guard_reports_a_change_newer_than_the_backup(host):
    (host["vault"] / STALE).write_text("x")
    change(host, f"B={VALUE}\n")
    clock_ahead(host, 2)
    lines = guard(host)
    assert lines[-1] == "1" and "2026-10-12T17:25:52Z" in lines[0], lines
    assert vault(host) == [STALE]                       # it only looks


def test_the_guard_reports_a_missing_backup(host):
    change(host, "A=1\n")
    (host["vault"] / "moltrust_secrets.20991231T000000Z.age.partial").write_text("x")
    clock_ahead(host, 2)
    lines = guard(host)
    assert lines[-1] == "1" and "keine" in lines[0], lines


def test_the_guard_is_silent_after_a_backup_and_within_the_first_hour(host):
    (host["vault"] / STALE).write_text("x")
    change(host, "A=1\n")
    assert guard(host) == ["0"]                         # changed a second ago
    assert guard(host, "0")[-1] == "1"
    assert sh(host, SECRETS).returncode == 0
    assert guard(host, "0") == ["0"]
    clock_ahead(host, 24 * 90)                          # an old backup of an old state is fine
    assert guard(host) == ["0"]


@pytest.mark.parametrize("name", FILES)
def test_the_guard_looks_at_each_file_alone(host, name):
    fresh(host)
    assert sh(host, SECRETS).returncode == 0
    assert guard(host, "0") == ["0"]
    time.sleep(1.1)
    change(host, f"B={VALUE}\n", name)
    lines = guard(host, "0")
    assert lines[-1] == "1" and len(lines) == 2 and f"~/{FILES[name]}:" in lines[0], lines


@pytest.mark.parametrize("name", MUST)
def test_a_file_that_has_to_be_there_is_a_finding_when_it_is_gone(host, name):
    fresh(host)
    assert sh(host, SECRETS).returncode == 0
    (host["home"] / FILES[name]).unlink()
    lines = guard(host)
    assert lines[-1] == "1" and len(lines) == 2 and f"~/{FILES[name]}:" in lines[0], lines


def test_the_guard_does_not_turn_green_when_it_sees_nothing(host):
    for path in FILES.values():
        (host["home"] / path).unlink(missing_ok=True)
    assert guard(host)[-1] == str(len(MUST))


def test_the_invariant_asks_this_guard(host):
    from scripts import selftest
    inv = yaml.safe_load(INVARIANT.read_text(encoding="utf-8"))
    assert inv["id"] == INVARIANT.stem and inv["tempo"] == "daily" and inv["autofix"] == "none"
    assert selftest.unjudgeable(inv) is None
    call = re.fullmatch(r"bash /home/moltstack/moltstack/scripts/secrets_backup\.sh (--check-age)",
                        inv["abfrage"]["wert"].strip())
    assert call, inv["abfrage"]["wert"]
    (host["vault"] / STALE).write_text("x")
    change(host, "A=1\n")
    clock_ahead(host, 2)
    red = sh(host, SECRETS, call.group(1)).stdout
    assert selftest.judge(inv, red)[0] is False, red
    assert sh(host, SECRETS).returncode == 0
    green = sh(host, SECRETS, call.group(1)).stdout
    assert selftest.judge(inv, green)[0] is True, green
