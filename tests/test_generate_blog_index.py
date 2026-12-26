"""The blog index generator takes its frame from the web checkout (ops BLOG-GEN-NAV).

blog/index.html is not part of the web deploy, and the generator used to take
nav and sprite from the served file, so a nav change never reached the blog
index. Now the frame comes from blog/index.html in the moltrust-web checkout;
if that file cannot be used, the served frame stays and the post list is still
written.
"""
import contextlib
import io
import os

import pytest

from scripts import webroot_write_watch as w

POST = ('<html><head><title>{t} — MolTrust Blog</title>'
        '<meta name="description" content="{t} desc">'
        '<meta itemprop="datePublished" content="2026-10-0{n}">'
        '</head><body>{t}</body></html>')


def _index(nav: str, cards: str = "") -> str:
    return (f'<html><body>{nav}<section class="posts-container">\n{cards}</section>\n'
            '<footer>x</footer></body></html>')


NAV_ALT = '<nav><a href="/banking.html">Banking</a></nav>'
NAV_NEU = '<nav><a href="/banking.html">Banking</a><a href="/finance.html">Finance</a></nav>'


def _setup(tmp_path, served_nav=NAV_ALT, checkout_text=None):
    blog = tmp_path / "www" / "blog"
    blog.mkdir(parents=True)
    for i, t in enumerate("AB", 1):
        (blog / f"{t.lower()}.html").write_text(POST.format(t=t, n=i))
    (blog / "index.html").write_text(_index(served_nav))
    repo = tmp_path / "moltrust-web"
    (repo / "blog").mkdir(parents=True)
    frame = repo / "blog" / "index.html"
    if checkout_text is not None:
        frame.write_text(checkout_text)
    return blog, frame


def _run(blog, frame):
    gen = w._lade_generator(w.GEN_BLOG_INDEX, "gen_frame_test")
    gen.BLOG_DIR = str(blog)
    gen.INDEX_FILE = str(blog / "index.html")
    gen.FRAME_FILE = str(frame)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        gen.main()
    return (blog / "index.html").read_text(), out.getvalue()


def test_the_frame_comes_from_the_checkout_and_the_post_list_stays(tmp_path):
    blog, frame = _setup(tmp_path, checkout_text=_index(NAV_NEU, "<a>stale card</a>\n"))
    vorher, _ = _run(blog, tmp_path / "fehlt" / "blog" / "index.html")
    nachher, log = _run(blog, frame)
    assert "frame: from" in log and "regenerated with 2 posts" in log, log
    assert "/finance.html" in nachher and "stale card" not in nachher
    assert nachher.replace(NAV_NEU, NAV_ALT) == vorher, "only the frame changed"


def test_without_the_checkout_file_the_served_frame_stays(tmp_path):
    blog, frame = _setup(tmp_path)
    text, log = _run(blog, frame)
    assert "frame: kept the served frame (frame source not readable" in log, log
    assert NAV_ALT in text and "regenerated with 2 posts" in log


def test_a_checkout_file_without_markers_keeps_the_served_frame(tmp_path):
    blog, frame = _setup(tmp_path, checkout_text="<html>" + NAV_NEU + "</html>")
    text, log = _run(blog, frame)
    assert "post list markers missing" in log, log
    assert NAV_ALT in text and "/finance.html" not in text


def test_a_symlinked_frame_source_is_refused(tmp_path):
    blog, frame = _setup(tmp_path)
    secret = tmp_path / "secret.html"
    secret.write_text(_index("<nav>SECRET</nav>"))
    os.symlink(secret, frame)
    text, log = _run(blog, frame)
    assert "frame: kept the served frame" in log, log
    assert "SECRET" not in text


def test_a_hard_linked_frame_source_is_refused(tmp_path):
    blog, frame = _setup(tmp_path)
    other = tmp_path / "other.html"
    other.write_text(_index("<nav>LINKED</nav>"))
    os.link(other, frame)
    text, log = _run(blog, frame)
    assert "refused" in log, log
    assert "LINKED" not in text


def test_a_translation_gets_no_card_and_the_original_stays(tmp_path):
    """ops WEB-FIX-2: <html lang="de"> is reachable but not listed."""
    blog, frame = _setup(tmp_path, checkout_text=_index(NAV_NEU))
    (blog / "c-de.html").write_text(
        '<html lang="de">' + POST.format(t="C", n=3)[6:])
    (blog / "d-en.html").write_text(
        '<html lang="en-GB">' + POST.format(t="D", n=4)[6:])
    nachher, log = _run(blog, frame)
    assert "not listed (translation): c-de.html" in log, log
    assert "regenerated with 3 posts" in log, log
    assert "/blog/c-de.html" not in nachher
    assert "/blog/d-en.html" in nachher and "/blog/a.html" in nachher


# ops FIX-BLOG-UEBERSICHT-1223: the meta tag holds HTML, so its value is escaped
# already. Escaping it again showed "net P&amp;L" as visible text on the index.

def _post(title: str, desc: str, tag: str = "Developer") -> str:
    return ('<html lang="en"><head>'
            f'<meta property="og:title" content="{title}">'
            f'<meta property="og:description" content="{desc}">'
            '<meta itemprop="datePublished" content="2026-10-05">'
            f'</head><body><span class="article-tag">{tag}</span></body></html>')


def _card(text: str, name: str) -> str:
    start = text.index(f'<a href="/blog/{name}">')
    return text[start:text.index("</a>", start)]


def test_an_escaped_meta_value_is_escaped_once_on_the_card(tmp_path):
    blog, frame = _setup(tmp_path, checkout_text=_index(NAV_NEU))
    (blog / "guide.html").write_text(_post(
        "Link &amp; Read &quot;Scores&quot;", "bets, net P&amp;L &lt;b&gt; and score", "R&amp;D"))
    card = _card(_run(blog, frame)[0], "guide.html")
    assert "<p>bets, net P&amp;L &lt;b&gt; and score</p>" in card, card
    assert "<h2>Link &amp; Read &quot;Scores&quot;</h2>" in card, card
    assert '<span class="post-tag">R&amp;D</span>' in card, card


def test_a_bare_ampersand_in_the_meta_value_is_escaped(tmp_path):
    blog, frame = _setup(tmp_path, checkout_text=_index(NAV_NEU))
    (blog / "guide.html").write_text(_post("Q & A", "profit & loss"))
    card = _card(_run(blog, frame)[0], "guide.html")
    assert "<h2>Q &amp; A</h2>" in card and "<p>profit &amp; loss</p>" in card, card


def test_the_cut_counts_shown_characters_and_never_splits_a_reference(tmp_path):
    blog, frame = _setup(tmp_path, checkout_text=_index(NAV_NEU))
    fits = "x" * 175 + "P&amp;L"  # 178 characters shown, 182 in the source
    long = "y" * 175 + "&amp;" + "z" * 20
    (blog / "fits.html").write_text(_post("Fits", fits))
    (blog / "long.html").write_text(_post("Long", long))
    text, _ = _run(blog, frame)
    assert f"<p>{fits}</p>" in _card(text, "fits.html")
    assert "<p>" + "y" * 175 + "&amp;z...</p>" in _card(text, "long.html")


def test_the_staged_feed_item_is_escaped_once(tmp_path, monkeypatch):
    """scripts/selfheal.py takes title and description from extract_meta()."""
    from scripts import selfheal
    (tmp_path / "guide.html").write_text(_post("Link &amp; Read", "net P&amp;L"))
    monkeypatch.setattr(selfheal, "BLOG_DIR", str(tmp_path))
    item = selfheal._feed_item("guide.html")
    assert "<title>Link &amp; Read</title>" in item, item
    assert "<description>net P&amp;L</description>" in item, item


# ops FIX-BLOG-STUB-KARTE-1224: aip-comparison.html had a card of its own on the
# live index, with the file name as its title. The page only redirects, but the
# favicon block had grown it to 948 bytes, past the 500 the generator looked at.

STUB = ('<!DOCTYPE html><html><head>{meta}'
        '<link rel="canonical" href="https://moltrust.ch/blog/a.html">'
        + '<link rel="icon" type="image/png" sizes="48x48" href="/favicon-48x48.png">\n' * 8
        + '</head><body><p>Redirecting to <a href="/blog/a.html">A</a></p></body></html>')


@pytest.mark.parametrize("meta", [
    '<meta http-equiv="refresh" content="0;url=/blog/a.html">',
    "<META content='0;url=/blog/a.html' HTTP-EQUIV='Refresh'>",
    "<meta http-equiv=refresh content=0;url=/blog/a.html>",
])
def test_a_redirect_page_gets_no_card_whatever_its_size(tmp_path, meta):
    blog, frame = _setup(tmp_path, checkout_text=_index(NAV_NEU))
    page = STUB.format(meta=meta)
    assert len(page) > 500
    (blog / "aip-comparison.html").write_text(page)
    text, log = _run(blog, frame)
    assert "/blog/aip-comparison.html" not in text
    assert "regenerated with 2 posts" in log, log


def test_a_post_that_only_mentions_a_redirect_keeps_its_card(tmp_path):
    blog, frame = _setup(tmp_path, checkout_text=_index(NAV_NEU))
    post = _post("On redirects", "How a page moves").replace(
        "<head>", '<head><meta http-equiv="Content-Type" content="text/html; charset=utf-8">')
    post = post.replace(
        "</body>", '<pre>&lt;meta http-equiv="refresh" content="0;url=/x"&gt;</pre>'
        + "<p>text</p>" * 20 + "</body>")
    (blog / "redirects.html").write_text(post)
    assert "<h2>On redirects</h2>" in _card(_run(blog, frame)[0], "redirects.html")
