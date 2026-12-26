"""Trigger and silence of scripts/check_blog_index_text.py
(ops FIX-BLOG-UEBERSICHT-1223)."""
import pytest

from scripts import check_blog_index_text as c

DESC = "Read its bets, volume, net P&amp;L and score."


def _page(title="Link a Wallet", desc=DESC):
    return (f'<html><head><meta property="og:title" content="{title}">'
            f'<meta property="og:description" content="{desc}"></head><body></body></html>')


def _index(cards):
    body = "".join(
        f'<a href="/blog/{n}"><article class="post-card"><div class="post-meta"></div>'
        f"<h2>{t}</h2><p>{d}</p></article></a>" for n, t, d in cards)
    return f"<html><body><p>frame</p>{body}</body></html>"


def _feed(title="Link a Wallet", desc=DESC):
    return (f"<rss><channel><item><title>{title}</title>"
            "<link>https://moltrust.ch/blog/guide.html</link>"
            f"<description>{desc}</description></item></channel></rss>")


def _run(tmp_path, capsys, card=("Link a Wallet", DESC), page=None, feed=None):
    (tmp_path / "guide.html").write_text(page or _page())
    (tmp_path / "index.html").write_text(_index([("guide.html", *card)]))
    (tmp_path / "feed.xml").write_text(feed or _feed())
    rc = c.main(tmp_path)
    return rc, capsys.readouterr().out


def test_a_card_that_shows_its_page_is_silent(tmp_path, capsys):
    rc, out = _run(tmp_path, capsys)
    assert rc == 0 and out.splitlines()[-1] == "BLOG TEXT MATCHES ITS PAGES", out


def test_the_card_of_24_12_2026_is_reported(tmp_path, capsys):
    rc, out = _run(tmp_path, capsys, card=("Link a Wallet", DESC.replace("&amp;", "&amp;amp;")))
    assert rc == 1 and "card guide.html: description" in out, out
    assert "BLOG TEXT MATCHES" not in out


def test_a_title_escaped_twice_is_reported(tmp_path, capsys):
    rc, out = _run(tmp_path, capsys, card=("Q &amp;amp; A", DESC), page=_page(title="Q &amp; A"))
    assert rc == 1 and "card guide.html: title" in out, out


@pytest.mark.parametrize("shown, expected", [("Read its bets...", 0), ("Read its bats...", 1)])
def test_a_cut_description_has_to_begin_like_the_page(tmp_path, capsys, shown, expected):
    rc, out = _run(tmp_path, capsys, card=("Link a Wallet", shown))
    assert rc == expected, out


def test_a_feed_text_escaped_twice_is_reported_and_other_wording_is_not(tmp_path, capsys):
    rc, out = _run(tmp_path, capsys, feed=_feed(title="An older title &amp; its wording"))
    assert rc == 0, out
    rc, out = _run(tmp_path, capsys, feed=_feed(desc="net P&amp;amp;L"))
    assert rc == 1 and "feed guide.html: description shows &amp;" in out, out


@pytest.mark.parametrize("listed", [True, False])
def test_a_card_for_a_redirect_page_is_reported(tmp_path, capsys, listed):
    """ops FIX-BLOG-STUB-KARTE-1224. The page itself may stay, without a card."""
    (tmp_path / "old.html").write_text(
        '<html><head><meta http-equiv="refresh" content="0;url=/blog/guide.html"></head></html>')
    (tmp_path / "guide.html").write_text(_page())
    cards = [("guide.html", "Link a Wallet", DESC)] + [("old.html", "old.html", "")] * listed
    (tmp_path / "index.html").write_text(_index(cards))
    (tmp_path / "feed.xml").write_text(_feed())
    rc, out = c.main(tmp_path), capsys.readouterr().out
    assert rc == int(listed), out
    assert ("card old.html: the page only redirects" in out) is listed, out
    assert ("BLOG TEXT MATCHES ITS PAGES" in out) is not listed, out
    assert f"1 cards, {int(listed)} redirect stubs, 1 feed items" in out, out


def test_an_unread_or_empty_index_is_not_a_pass(tmp_path, capsys):
    assert c.main(tmp_path) == 2
    (tmp_path / "index.html").write_text("<html></html>")
    (tmp_path / "feed.xml").write_text(_feed())
    assert c.main(tmp_path) == 2
    assert "BLOG TEXT MATCHES" not in capsys.readouterr().out
