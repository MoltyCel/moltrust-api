"""ops FIX-DUMP-KLARTEXT: the guard c-no-plaintext-db-dump.

Each kind of readable dump turns it red, the normal state keeps it silent.
No age needed: the guard reads the first bytes of a file.
"""
import gzip
import os
import pathlib
import subprocess
import sys
import time

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
GUARD = ROOT / "scripts" / "check_plaintext_dumps.py"
PLAIN = b"--\n-- PostgreSQL database dump\n--\n\nCOPY public.agents (did) FROM stdin;\n"
AGE = b"age-encryption.org/v1\n-> X25519 abc\n" + bytes(range(256))


def put(d: pathlib.Path, name: str, body: bytes, mode=0o600, age_min=120) -> pathlib.Path:
    f = d / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(body)
    f.chmod(mode)
    t = time.time() - age_min * 60
    os.utime(f, (t, t))
    return f


def guard(d: pathlib.Path):
    p = subprocess.run([sys.executable, "-I", str(GUARD), str(d)],
                       capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout.strip().splitlines()


@pytest.mark.parametrize("name,body", [
    ("moltstack_20261223_030001.sql", PLAIN),
    ("moltstack-pre-maintenance-2026-09-20.sql.gz", gzip.compress(PLAIN)),
    ("before-migration", PLAIN),                       # no dump name at all
    ("before-migration.gz", gzip.compress(PLAIN)),
    ("moltstack.dump", b"PGDMP\x01\x0e\x00"),          # pg_dump -Fc
    ("custom", b"PGDMP\x01\x0e\x00"),
    ("moltstack_20261223_030001.sql.age", PLAIN),      # only the name says encrypted
    ("old/2026/x.sql", PLAIN),                         # a subdirectory
])
def test_a_readable_dump_is_a_finding(tmp_path, name, body):
    put(tmp_path, name, body)
    rc, out = guard(tmp_path)
    assert rc == 1 and out[-1] == "1"
    assert out[0].startswith("PLAINTEXT ") and name in out[0]
    assert "agents" not in "\n".join(out)              # no content in the message


def test_an_encrypted_dump_with_open_permissions_is_a_finding(tmp_path):
    put(tmp_path, "moltstack_20261223_030001.sql.age", AGE, mode=0o644)
    rc, out = guard(tmp_path)
    assert rc == 1 and out[0].startswith("MODE 0644 ")


def test_the_normal_state_is_silent(tmp_path):
    for i in range(8):
        put(tmp_path, f"moltstack_202612{10 + i}_030001.sql.age", AGE, age_min=60 * 24 * i + 90)
    put(tmp_path, "index.html", b"<html>a page backup</html>", mode=0o644)
    put(tmp_path, "site.tar.gz", gzip.compress(b"\0" * 600), mode=0o644)
    assert guard(tmp_path) == (0, ["0"])


def test_a_dump_younger_than_an_hour_is_not_yet_a_finding(tmp_path):
    f = put(tmp_path, "moltstack_20261223_030001.sql", PLAIN, age_min=55)
    assert guard(tmp_path) == (0, ["0"])
    t = time.time() - 65 * 60
    os.utime(f, (t, t))
    assert guard(tmp_path)[0] == 1


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads everything")
def test_an_unreadable_file_or_directory_is_not_green(tmp_path):
    put(tmp_path, "secret", PLAIN, mode=0o000)
    rc, out = guard(tmp_path)
    assert rc == 1 and out[0].startswith("UNREADABLE ")
    rc, out = guard(tmp_path / "missing")
    assert rc == 2 and out == ["-1"]


def test_the_invariant_runs_this_guard_and_expects_zero():
    inv = yaml.safe_load((ROOT / "docs/invariants/c-no-plaintext-db-dump.yaml").read_text())
    assert "scripts/check_plaintext_dumps.py" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "eq", "wert": 0}
    assert inv["autofix"] == "none"


def test_no_script_writes_a_dump_past_the_encryption():
    """Every file in scripts/, ops/ and agents/ that calls pg_dump hands it to age."""
    offenders = []
    for d in ("scripts", "ops", "agents", "monitor"):
        for p in (ROOT / d).rglob("*"):
            if p.suffix not in (".sh", ".py") or not p.is_file():
                continue
            code = "\n".join(z for z in p.read_text(encoding="utf-8", errors="replace").splitlines()
                             if not z.lstrip().startswith("#"))
            if '"pg_dump", ' in code or "\n  pg_dump " in code or "$(pg_dump " in code:
                if "encrypt_to" not in code and '"--encrypt"' not in code:
                    offenders.append(str(p.relative_to(ROOT)))
    assert offenders == []
