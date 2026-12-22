"""security/ pages reach the web root (ops NACHWEIS-MELDEWEG, 22.12.2026).

moltrust-web#475 added security/index.html and security/de/index.html, the
page that security.txt names as Policy and Acknowledgments. The deploy of that
merge (run 51010090664) was green and shipped six other files, but WEB_ALLOW
did not name security/, so https://moltrust.ch/security/ stayed on the nginx
404. The merge is behind the recorded commit, so security/ is also one of
WEB_SYNC_DIRS and the next web deploy ships both pages.

Probes: a range that adds the pages names both; web_sync_files names them while
the web root lacks them and nothing once it holds them; other files in the
folder and other languages or deeper index pages never ship.
"""
import os
import pathlib
import subprocess

DEPLOY_SH = pathlib.Path(__file__).resolve().parents[1] / "ops" / "deploy" / "deploy.sh"
PAGES = ["security/de/index.html", "security/index.html"]
OTHERS = ["security/notes.md", "security/draft.txt", "security/fr/index.html",
          "security/de/x/index.html"]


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
    for p in PAGES + OTHERS:
        (base / p).parent.mkdir(parents=True, exist_ok=True)
        (base / p).write_bytes(p.encode())
    git("add", "-A"); git("commit", "-q", "-m", "security")
    return base, before, git("rev-parse", "HEAD").stdout.strip()


def test_a_range_that_adds_the_pages_ships_only_the_pages(tmp_path):
    co, before, after = repo(tmp_path / "web")
    r = run(co, tmp_path, f"web_files {before} {after}")
    assert r.returncode == 0, r.stderr
    assert sorted(r.stdout.split()) == PAGES


def test_pages_missing_from_the_web_root_are_shipped(tmp_path):
    co, _, _ = repo(tmp_path / "web")
    root = tmp_path / "www"; root.mkdir()
    r = run(co, root, "web_sync_files")
    assert r.returncode == 0, r.stderr
    assert sorted(r.stdout.split()) == PAGES


INVARIANT = DEPLOY_SH.parents[2] / "docs" / "invariants" / "e-sitemap-urls-resolve.yaml"
SITEMAP = """<?xml version="1.0"?><urlset>
<url><loc>https://moltrust.ch/</loc></url>
<url><loc> https://moltrust.ch/security/ </loc></url>
<url><loc>https://moltrust.ch/security/de/</loc></url>
</urlset>"""


def invariant(tmp_path: pathlib.Path, missing: str) -> tuple[str, str]:
    """Run the invariant's shell query against a stub curl.

    The stub answers sitemap.xml with SITEMAP and every other URL with 200,
    except URLs ending in `missing`, which answer 404.
    """
    import yaml
    inv = yaml.safe_load(INVARIANT.read_text())
    assert inv["abfrage"]["art"] == "shell" and inv["erwartung"]["operator"] == "contains"
    bin_ = tmp_path / "bin"; bin_.mkdir()
    (tmp_path / "sitemap.xml").write_text(SITEMAP)
    stub = bin_ / "curl"
    stub.write_text(
        "#!/bin/bash\n"
        'u="${@: -1}"\n'
        f'case "$u" in *sitemap.xml) cat "{tmp_path}/sitemap.xml";;\n'
        f'  *"{missing}") printf 404;; *) printf 200;; esac\n')
    stub.chmod(0o755)
    env = {"PATH": f"{bin_}:{os.environ['PATH']}"}
    r = subprocess.run(["bash", "-c", inv["abfrage"]["wert"]], capture_output=True,
                       text=True, env=env)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip(), inv["erwartung"]["wert"]


def test_invariant_is_silent_when_every_sitemap_url_answers(tmp_path):
    out, want = invariant(tmp_path, missing="/nothing-missing/")
    assert want in out and out == "alle 3 URLs 200"


def test_invariant_names_a_sitemap_url_that_is_a_404(tmp_path):
    out, want = invariant(tmp_path, missing="/security/de/")
    assert want not in out
    assert out == "NICHT200 404 https://moltrust.ch/security/de/;"


def test_current_pages_ship_nothing(tmp_path):
    co, _, _ = repo(tmp_path / "web")
    root = tmp_path / "www"
    for p in PAGES:
        (root / p).parent.mkdir(parents=True, exist_ok=True)
        (root / p).write_bytes((co / p).read_bytes())
    r = run(co, root, "web_sync_files")
    assert r.returncode == 0 and r.stdout == "", r.stdout + r.stderr
