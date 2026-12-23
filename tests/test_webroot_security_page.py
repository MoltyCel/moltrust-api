"""security/ reaches the web root, and a sitemap page deploy.sh never ships is named.

ops NACHWEIS-SEITE, 22.12.2026. moltrust-web#475 added security/index.html and
security/de/index.html. The deploy of that merge (run 51010090664) was green
and shipped compliance.html, contact.html, enterprise/index.html, llms.txt,
sitemap.xml and transparency.html, all linking to /security/, while WEB_ALLOW
did not name security/ and /security/ stayed on the nginx 404. The same had
happened with billing/ (#399), participation/ (#456) and blog/data/ (#428).

Probes, part 1 (the fix): a range that adds both pages ships exactly those two;
web_sync_files ships them while the web root lacks them and nothing once it
holds them; other files in the folder and deeper pages never ship.

Probes, part 2 (the guard): sitemap_unshipped names a page the sitemap lists
and WEB_ALLOW does not, maps the URL forms the sitemap uses (/, trailing
slash, .html, no extension), and stays silent for blog/index.html and the
docs pages in WEB_DOCS_PAGES.
"""
import os
import pathlib
import subprocess

DEPLOY_SH = pathlib.Path(__file__).resolve().parents[1] / "ops" / "deploy" / "deploy.sh"
PAGES = ["security/de/index.html", "security/index.html"]
OTHERS = ["security/notes.md", "security/draft.txt", "security/x/index.html", "security/de/old.html"]


def run(checkout: pathlib.Path, root: pathlib.Path, call: str) -> subprocess.CompletedProcess:
    env = {"DEPLOY_SH_FUNCTIONS_ONLY": "1", "PATH": os.environ["PATH"], "WEB_ROOT": str(root)}
    return subprocess.run(
        ["bash", "-c", f'source "{DEPLOY_SH}"; cd "{checkout}" && {call}'],
        capture_output=True, text=True, env=env)


def git_in(base: pathlib.Path):
    return lambda *a: subprocess.run(["git", "-C", str(base), *a], check=True,
                                     capture_output=True, text=True)


def repo(base: pathlib.Path) -> tuple[pathlib.Path, str, str]:
    git = git_in(base)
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


def test_current_pages_ship_nothing(tmp_path):
    co, _, _ = repo(tmp_path / "web")
    root = tmp_path / "www"
    for p in PAGES:
        (root / p).parent.mkdir(parents=True, exist_ok=True)
        (root / p).write_bytes((co / p).read_bytes())
    r = run(co, root, "web_sync_files")
    assert r.returncode == 0 and r.stdout == "", r.stdout + r.stderr


def sitemap_checkout(base: pathlib.Path, urls: list[str], files: list[str]) -> pathlib.Path:
    base.mkdir()
    for f in files:
        (base / f).parent.mkdir(parents=True, exist_ok=True)
        (base / f).write_bytes(b"x")
    body = "".join(f"  <url><loc>{u}</loc></url>\n" for u in urls)
    (base / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + body + "</urlset>\n")
    return base


def test_sitemap_page_outside_web_allow_is_named(tmp_path):
    co = sitemap_checkout(
        tmp_path / "web",
        ["https://moltrust.ch/", "https://moltrust.ch/security/", "https://moltrust.ch/security/de/",
         "https://moltrust.ch/newfolder/", "https://moltrust.ch/newfolder/page.html"],
        ["index.html", *PAGES, "newfolder/index.html", "newfolder/page.html"])
    r = run(co, tmp_path, "sitemap_unshipped")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["newfolder/index.html", "newfolder/page.html"]


def test_sitemap_url_forms_and_exceptions_are_silent(tmp_path):
    co = sitemap_checkout(
        tmp_path / "web",
        ["https://moltrust.ch", "https://moltrust.ch/", "https://moltrust.ch/pricing.html",
         "https://moltrust.ch/enterprise", "https://moltrust.ch/blog/", "https://moltrust.ch/blog/post.html",
         "https://moltrust.ch/docs/caep.html", "https://moltrust.ch/extensions/aae/v1",
         "https://moltrust.ch/participation/", "https://api.moltrust.ch/docs",
         "https://moltrust.ch/security/#acknowledgments"],
        ["index.html", "pricing.html", "enterprise/index.html", "blog/index.html", "blog/post.html",
         "docs/caep.html", "extensions/aae/v1/index.html", "participation/index.html", *PAGES])
    r = run(co, tmp_path, "sitemap_unshipped")
    assert r.returncode == 0 and r.stdout == "", r.stdout + r.stderr


def test_no_sitemap_prints_nothing(tmp_path):
    (tmp_path / "web").mkdir()
    r = run(tmp_path / "web", tmp_path, "sitemap_unshipped")
    assert r.returncode == 0 and r.stdout == "", r.stdout + r.stderr
