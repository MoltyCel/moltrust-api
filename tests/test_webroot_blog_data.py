"""blog/data/<slug>/ reaches the web root (ops X402-OPTION, 16.12.2026).

moltrust-web#428 published a post with its script, CSV files, raw output and
checksum under blog/data/x402-trust-segment/. The deploy of that merge was
green and shipped the post, but neither the extension filter nor WEB_ALLOW
named blog/data/, so the five files the post links stayed a 404. The merge is
behind the recorded commit, so blog/data is also one of WEB_SYNC_DIRS and the
next web deploy ships the files.

Probes: a range that adds the files names exactly them; web_sync_files names
them while the web root lacks them and nothing once it holds them; other
extensions, deeper folders and files directly under blog/data never ship.
"""
import os
import pathlib
import subprocess

DEPLOY_SH = pathlib.Path(__file__).resolve().parents[1] / "ops" / "deploy" / "deploy.sh"
D = "blog/data/x402-trust-segment/"
FILES = sorted([D + "x402_trust_segment.py", D + "segment.csv", D + "counts.csv",
                D + "raw_output.txt", D + "raw_output.txt.sha256"])
OTHERS = [D + "transfers.csv.gz", D + "notes.md", D + "run.sh", D + "sub/raw.txt",
          "blog/data/top.py", "blog/data/Upper/x.csv"]


def run(checkout: pathlib.Path, root: pathlib.Path, call: str) -> subprocess.CompletedProcess:
    env = {"DEPLOY_SH_FUNCTIONS_ONLY": "1", "PATH": os.environ["PATH"], "WEB_ROOT": str(root)}
    return subprocess.run(
        ["bash", "-c", f'source "{DEPLOY_SH}"; cd "{checkout}" && {call}'],
        capture_output=True, text=True, env=env)


def repo(base: pathlib.Path) -> tuple[pathlib.Path, str, str]:
    git = lambda *a: subprocess.run(["git", "-C", str(base), *a], check=True,
                                    capture_output=True, text=True)
    base.mkdir()
    git("init", "-q"); git("config", "user.email", "t@t"); git("config", "user.name", "t")
    (base / "index.html").write_bytes(b"a")
    git("add", "-A"); git("commit", "-q", "-m", "before")
    before = git("rev-parse", "HEAD").stdout.strip()
    for p in FILES + OTHERS:
        (base / p).parent.mkdir(parents=True, exist_ok=True)
        (base / p).write_bytes(p.encode())
    git("add", "-A"); git("commit", "-q", "-m", "blog data")
    return base, before, git("rev-parse", "HEAD").stdout.strip()


def test_a_range_that_adds_the_data_ships_only_the_data(tmp_path):
    co, before, after = repo(tmp_path / "web")
    r = run(co, tmp_path, f"web_files {before} {after}")
    assert r.returncode == 0, r.stderr
    assert sorted(r.stdout.split()) == FILES


def test_data_missing_from_the_web_root_is_shipped(tmp_path):
    co, _, _ = repo(tmp_path / "web")
    root = tmp_path / "www"; root.mkdir()
    r = run(co, root, "web_sync_files")
    assert r.returncode == 0, r.stderr
    assert sorted(r.stdout.split()) == FILES


def test_current_data_ships_nothing(tmp_path):
    co, _, _ = repo(tmp_path / "web")
    root = tmp_path / "www"
    for p in FILES:
        (root / p).parent.mkdir(parents=True, exist_ok=True)
        (root / p).write_bytes((co / p).read_bytes())
    r = run(co, root, "web_sync_files")
    assert r.returncode == 0 and r.stdout == "", r.stdout + r.stderr
