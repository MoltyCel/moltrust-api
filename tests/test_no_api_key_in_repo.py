"""Both probes for the invariant c-no-api-key-in-repo.

The command of the invariant is run as written, against a checkout under $HOME.
Key-shaped strings are put together at runtime, so this file holds none.
"""
import os
import secrets
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
INVARIANT = yaml.safe_load(
    (ROOT / "docs/invariants/c-no-api-key-in-repo.yaml").read_text(encoding="utf-8"))

PREFIX = "mt" + "_"
ZEROS = PREFIX + "0" * 32
COUNTING = PREFIX + "".join(c * 2 for c in "0123456789abcdef")


def _run(home: Path) -> tuple[bool, str]:
    env = dict(os.environ, HOME=str(home))
    out = subprocess.run(["bash", "-c", INVARIANT["abfrage"]["wert"]], env=env,
                         capture_output=True, text=True, timeout=120).stdout
    assert INVARIANT["erwartung"]["operator"] == "contains"
    return INVARIANT["erwartung"]["wert"] in out, out


def _checkout(home: Path, files: dict[str, str]) -> None:
    repo = home / "moltstack"
    repo.mkdir()
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
           "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"]):
        subprocess.run([*git, *args], check=True, capture_output=True)


def test_silent_on_this_repo(tmp_path):
    """The finding of 28.12.2026: a test vector of this repo counted as a key."""
    (tmp_path / "moltstack").symlink_to(ROOT)
    ok, out = _run(tmp_path)
    assert ok, out


@pytest.mark.parametrize("text", [
    f'stored_form("{COUNTING}")',
    f"X-API-Key: {ZEROS}",
    f"{ZEROS} {COUNTING}",
    f"{PREFIX}859040…",
    "no key here",
])
def test_silent_on_what_nobody_was_issued(tmp_path, text):
    _checkout(tmp_path, {"docs/a.md": text})
    ok, out = _run(tmp_path)
    assert ok, out


@pytest.mark.parametrize("around", [
    "{key}",
    'headers = {{"X-API-Key": "{key}"}}',
    # A dummy on the same line or in the same file hides nothing.
    COUNTING + " {key}",
    ZEROS + "\n{key}\n" + COUNTING,
])
def test_fires_on_a_key_and_never_prints_it(tmp_path, around):
    key = PREFIX + secrets.token_hex(16)
    _checkout(tmp_path, {"tests/test_a.py": around.format(key=key), "b.md": COUNTING})
    ok, out = _run(tmp_path)
    assert not ok
    assert "key-shaped=1;" in out and "tests/test_a.py" in out
    assert "b.md" not in out, "a file with a dummy only is not part of the finding"
    assert key not in out and key[3:] not in out


@pytest.mark.parametrize("change", [
    lambda k: k[:-1] + "e",             # the last character differs
    lambda k: k[:3] + "1" + k[4:],      # the first one does
    lambda k: k[:3] + k[3:][::-1],      # the pattern backwards
])
def test_fires_next_to_the_dummy(tmp_path, change):
    _checkout(tmp_path, {"a.txt": change(COUNTING)})
    ok, out = _run(tmp_path)
    assert not ok and "key-shaped=1;" in out


def test_no_checkout_is_not_green(tmp_path):
    ok, out = _run(tmp_path)
    assert not ok and "UNREADABLE" in out


def test_a_search_that_fails_is_not_green(tmp_path):
    """git grep fails on a missing object; that must not read as "no key"."""
    _checkout(tmp_path, {"a.txt": "nothing"})
    repo = tmp_path / "moltstack"
    blob = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD^{tree}"],
                          check=True, capture_output=True, text=True).stdout.strip()
    (repo / ".git/objects" / blob[:2] / blob[2:]).unlink()
    ok, out = _run(tmp_path)
    assert not ok and "UNREADABLE" in out
