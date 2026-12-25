"""Content pull for PASS items only.

Discovery -> authenticated GitHub API (never unauth; the 60/h shared limit
throttles). Pull the issue BODY + latest comments, not just the title.
NewsScout -> fetch the article, follow aggregator redirects to the primary
source, return a readable text extract.
"""
import re

import httpx

from . import config, prompts

COMMENTS_SHOWN = 5
ISSUE_MIN_CHARS = 2000  # of the issue itself, however long the comments are
COMMENT_MIN_CHARS = 500  # a comment with less room than this is left out, not cut
_CUT = "\n[... cut]"

_TAG = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.S | re.I)
_TAGS = re.compile(r"<[^>]+>")
_WS = re.compile(r"\n\s*\n\s*\n+")


def _html_to_text(html: str) -> str:
    html = _TAG.sub(" ", html)
    txt = _TAGS.sub(" ", html)
    txt = (txt.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
           .replace("&#39;", "'").replace("&quot;", '"').replace("&nbsp;", " "))
    txt = re.sub(r"[ \t]+", " ", txt)
    return _WS.sub("\n\n", txt).strip()


def parse_issue_url(url: str):
    m = re.search(r"github\.com/([^/]+)/([^/]+)/issues/(\d+)", url)
    return (m.group(1), m.group(2), int(m.group(3))) if m else (None, None, None)


def _newest_comments(c, base: str, count: int) -> list:
    """The last COMMENTS_SHOWN comments, oldest first.

    This endpoint lists by ascending ID and has no sort or direction parameter
    (docs.github.com, "List issue comments"); it ignores both without an error,
    so asking for the newest first returned the oldest. The last page can hold a
    single comment, so reading starts one page earlier and follows the Link
    header to the end, which also picks up a comment written since the count.
    """
    url = f"{base}/comments"
    params = {"per_page": COMMENTS_SHOWN, "page": max(1, (count - 1) // COMMENTS_SHOWN)}
    out = []
    while url:
        r = c.get(url, params=params)
        r.raise_for_status()
        out += r.json()
        url, params = r.links.get("next", {}).get("url"), None
    return out[-COMMENTS_SHOWN:]


def _cut(text: str, room: int) -> str:
    return text if len(text) <= room else text[:max(0, room - len(_CUT))] + _CUT


def _fit(issue: str, comments: list, count: int, limit: int) -> str:
    """Issue and comments within `limit`. The newest comment is placed first and
    each older one gets what is left, so a cut falls on the oldest comments and on
    the end of the issue. A comment is cut at its end, with a mark."""
    if not comments:
        return _cut(issue, limit)
    room = limit - min(len(issue), ISSUE_MIN_CHARS) - 80  # 80: the line above the comments
    shown = []
    for cm in reversed(comments):
        login = (cm.get("user") or {}).get("login", "?")
        block = (f"\n--- comment by @{login} on {(cm.get('created_at') or '?')[:10]} ---\n"
                 + (cm.get("body") or ""))
        if shown and len(block) > room and room < COMMENT_MIN_CHARS:
            break
        shown.append(_cut(block, room))
        room -= len(shown[-1]) + 1
    tail = "\n".join([f"\n\nNewest {len(shown)} of {max(count, len(comments))} comments, "
                      "oldest first:"] + shown[::-1])
    return _cut(issue, limit - len(tail)) + tail


def pull_discovery(url: str, gh_token: str) -> str:
    """Full issue body + up to 5 latest comments via the authenticated API."""
    owner, repo, num = parse_issue_url(url)
    if not owner:
        return ""
    h = {"Authorization": f"token {gh_token}", "Accept": "application/vnd.github+json",
         "User-Agent": config.USER_AGENT}
    base = f"https://api.github.com/repos/{owner}/{repo}/issues/{num}"
    with httpx.Client(timeout=20, headers=h) as c:
        issue = c.get(base).json()
        parts = [f"# {issue.get('title', '')}", "", issue.get("body") or "(no body)"]
        text = "\n".join(parts)
        count = issue.get("comments") or 0
        # Built to the length the prompt shows, so nothing cuts the end off later.
        limit = prompts.POINT_CONTENT_CHARS
        try:
            comments = _newest_comments(c, base, count)
        except (httpx.HTTPError, ValueError) as e:
            note = f"\n\n(comments could not be read: {type(e).__name__})"
            return _cut(text, limit - len(note)) + note
    return _fit(text, comments, count, limit)


def pull_article(url: str) -> tuple[str, str]:
    """Return (final_url, readable_text). Follows aggregator redirects."""
    try:
        with httpx.Client(timeout=20, follow_redirects=True,
                          headers={"User-Agent": config.USER_AGENT}) as c:
            r = c.get(url)
            final = str(r.url)
            # Google News interstitials embed the primary link; chase it once.
            if "news.google.com" in final:
                m = re.search(r'href="(https?://(?!news\.google)[^"]+)"', r.text)
                if m:
                    r = c.get(m.group(1))
                    final = str(r.url)
            return final, _html_to_text(r.text)[:12000]
    except Exception as e:
        return url, f"[article fetch failed: {e}]"
