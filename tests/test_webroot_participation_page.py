"""participation/index.html reaches the web root (ops WEB-TRUST-1, 15.12.2026).

moltrust-web#456 added participation/index.html. The deploy of that merge was
green and shipped index.html, llms.txt and sitemap.xml, but WEB_ALLOW did not
name participation/, so /participation/ stayed on the nginx 404 while the home
page and the sitemap already linked to it. The merge is behind the recorded
commit, so participation/ is also one of WEB_SYNC_DIRS and the next web deploy
ships the page.

Probes: a range that adds the page names it; web_sync_files names it while the
web root lacks it and nothing once it holds it; other files in the folder and
deeper index pages never ship.
"""
import os
import pathlib
import subprocess

DEPLOY_SH = pathlib.Path(__file__).resolve().parents[1] / "ops" / "deploy" / "deploy.sh"
PAGE = "participation/index.html"
OTHERS = ["participation/notes.md", "participation/draft.txt", "participation/x/index.html"]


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
    for p in [PAGE] + OTHERS:
        (base / p).parent.mkdir(parents=True, exist_ok=True)
        (base / p).write_bytes(p.encode())
    git("add", "-A"); git("commit", "-q", "-m", "participation")
    return base, before, git("rev-parse", "HEAD").stdout.strip()


def test_a_range_that_adds_the_page_ships_only_the_page(tmp_path):
    co, before, after = repo(tmp_path / "web")
    r = run(co, tmp_path, f"web_files {before} {after}")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == [PAGE]


def test_a_page_missing_from_the_web_root_is_shipped(tmp_path):
    co, _, _ = repo(tmp_path / "web")
    root = tmp_path / "www"; root.mkdir()
    r = run(co, root, "web_sync_files")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == [PAGE]


def test_a_current_page_ships_nothing(tmp_path):
    co, _, _ = repo(tmp_path / "web")
    root = tmp_path / "www"
    (root / PAGE).parent.mkdir(parents=True, exist_ok=True)
    (root / PAGE).write_bytes((co / PAGE).read_bytes())
    r = run(co, root, "web_sync_files")
    assert r.returncode == 0 and r.stdout == "", r.stdout + r.stderr
