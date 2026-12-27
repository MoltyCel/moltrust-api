"""The judge of c-blog-links-lead-to-posts: red on a card that leads elsewhere."""
import pathlib

import pytest
import yaml

from scripts import check_blog_links as check

_ROOT = pathlib.Path(__file__).resolve().parents[1]
BLOG = "https://moltrust.ch/blog/"


def page(h1, head=""):
    return f"<html><head><title>x</title>{head}</head><body><h1>{h1}</h1></body></html>"


def site(names, **changed):
    """An index and a feed that list `names`, every page answering 200."""
    cards = "".join(f'\n<a href="/blog/{n}">\n  <article class="post-card"><h2>{n}</h2></article></a>'
                    for n in names)
    items = "".join(f"<item><title>{n}</title><link>{BLOG}{n}</link></item>" for n in names)
    answers = {BLOG: (200, "", f'<a href="/about.html">About</a>{cards}'),
               BLOG + "feed.xml": (200, "", f"<channel><link>{BLOG}</link>{items}</channel>")}
    answers |= {BLOG + n: (200, "", page(n)) for n in names}
    return answers | {BLOG + n.replace("_", "-") + ".html": a for n, a in changed.items()}


NAMES = ["rsac-2026-gaps.html", "rsac-2026-three-gaps.html", "hardening.html"]


@pytest.fixture
def run(capsys):
    def _run(answers):
        asker = answers if callable(answers) else answers.__getitem__
        code = check.main(asker=asker, pause=0)
        return code, capsys.readouterr().out.strip().splitlines()
    return _run


def test_the_two_cards_of_december_2026_are_red(run):
    """What the server answered on 25.12.2026."""
    code, out = run(site(NAMES,
                         rsac_2026_gaps=(301, BLOG + "rsac-2026-three-gaps.html", ""),
                         rsac_2026_three_gaps=(200, "", page("Hardening the <span>Trust Stack</span>")),
                         hardening=(200, "", page("Hardening the Trust Stack"))))
    assert code == 1
    assert out == [
        f"card and feed {BLOG}rsac-2026-gaps.html: 301 to {BLOG}rsac-2026-three-gaps.html",
        f"card and feed {BLOG}hardening.html: shows the article of "
        f"{BLOG}rsac-2026-three-gaps.html ('Hardening the Trust Stack')",
        "3 addresses asked", "2 problems"]


def test_posts_under_their_own_address_are_silent(run):
    assert run(site(NAMES)) == (0, ["3 addresses asked", "BLOG LINKS LEAD TO THEIR POSTS"])


def test_a_page_that_only_redirects_is_red(run):
    stub = page("", '<meta http-equiv="refresh" content="0;url=/blog/b.html">')
    code, out = run(site(NAMES, hardening=(200, "", stub)))
    assert code == 1 and out[0].endswith("hardening.html: the page only redirects")


@pytest.mark.parametrize("status", [404, 410])
def test_a_missing_page_is_red(run, status):
    code, out = run(site(NAMES, hardening=(status, "", "")))
    assert code == 1 and "the page is gone" in out[0]


def test_an_address_only_in_the_feed_is_asked(run):
    answers = site(NAMES, old=(302, "/blog/", ""))
    status, loc, feed = answers[BLOG + "feed.xml"]
    answers[BLOG + "feed.xml"] = (status, loc, feed.replace(
        "</channel>", f"<item><link>{BLOG}old.html</link></item></channel>"))
    code, out = run(answers)
    assert code == 1 and out[0] == f"feed {BLOG}old.html: 302 to /blog/"


@pytest.mark.parametrize("status", [403, 429, 500, "ConnectTimeout"])
def test_no_answer_is_unreadable_and_not_green(run, status):
    code, out = run(site(NAMES, hardening=(status, "", "")))
    assert code == 2
    assert out[-1].startswith("UNREADABLE: ")
    assert "BLOG LINKS LEAD TO THEIR POSTS" not in out


def test_one_failed_answer_is_asked_again(run):
    answers, failed = site(NAMES), []

    def asker(url):
        if url.endswith("hardening.html") and not failed:
            failed.append(url)
            return "ReadTimeout", "", ""
        return answers[url]
    assert run(asker)[0] == 0 and failed


@pytest.mark.parametrize("name", ["", "feed.xml"])
def test_an_empty_or_missing_register_is_unreadable(run, name):
    assert run(site(NAMES) | {BLOG + name: (200, "", "<html></html>")})[0] == 2
    assert run(site(NAMES) | {BLOG + name: (503, "", "")})[0] == 2


def test_the_invariant_runs_this_check():
    inv = yaml.safe_load((_ROOT / "docs/invariants/c-blog-links-lead-to-posts.yaml").read_text())
    assert "scripts/check_blog_links.py" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "contains", "wert": "BLOG LINKS LEAD TO THEIR POSTS"}
