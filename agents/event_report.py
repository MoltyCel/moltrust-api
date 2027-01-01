"""A dated public report on what a market asks about (ops TAGESPOST-SENSIBLE-MAERKTE-0101).

`find()` searches Google News and returns the first headline that

  * comes from a publisher in PUBLISHERS, so that nobody can write a line of our
    post by putting up a page,
  * is at most seven days old and not dated in the future,
  * names every party of the question (the U.S. may be missing next to another
    one) and is about the same kind of event. On "U.S. invade Iran" the first
    hits of 31.12.2026 were reports about Cuba. For a market that is not sensitive
    there is no such kind. Its headline has to repeat more than two thirds of the
    words of the question (ops MARKET-POST-MINDESTGEHALT-0101),
  * is a statement: no question, no opinion piece, no text about betting odds,
    which would take the price as its own source.

No hit, an unreadable feed and a question without a name all give None. The
caller then writes no post.

What this cannot see: a headline that names the right country and the right kind
of event and still tells another story. Lars gets it with publisher and date.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from agents import news_scout, post_evidence, sensitive_markets

MAX_AGE = timedelta(days=7)

# Names as Google News writes them in <source>, up to the first " - ".
PUBLISHERS = frozenset("""
Reuters|AP News|Associated Press|AFP|BBC|The New York Times|The Washington Post|The Wall Street Journal
Financial Times|Bloomberg|Bloomberg.com|The Guardian|ABC News|CBS News|NBC News|CNN|NPR|PBS|Al Jazeera|Politico|Axios
The Economist|France 24|Deutsche Welle|DW|DW.com|Sky News|CNBC|USA Today|Los Angeles Times|The Times of Israel
The Kyiv Independent|Kyiv Independent|Le Monde.fr|Euronews|Euronews.com|UN News|Newsweek
""".strip().replace("\n", "|").split("|"))

_NOT_A_REPORT = re.compile(r"""
    \? | ^\W*(?:opinion|analysis|inside|here's|why|how|what|who|when|where|explain\w*|editorial|review|a\s+guide|the\s+questions?|live|watch|photos?|video)\b
  | \b(?:polymarket|kalshi|prediction\s+markets?|odds|betting|bets?|bettors?)\b
""", re.I | re.X)

_US = re.compile(r"\b(?:US|USA|United\s+States|America|American|Americans|Washington|Pentagon|White\s+House)\b")
_NO_NAME = frozenset("""
will who what when where which how is are does do did has have the a an any new next yes no by in on before after
january february march april may june july august september october november december
""".split())


class Report(NamedTuple):
    title: str
    publisher: str
    published: datetime
    link: str


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.replace("’", "'"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\b([A-Z])\.([A-Z])\.(?:([A-Z])\.)?", lambda m: "".join(g for g in m.groups() if g), text)


def names(question: str) -> list[str]:
    """The parties a question names, by the last word of each name. The U.S. only
    when it is the only one."""
    text = _US.sub(" | ", _plain(question))
    found = []
    for run in re.findall(r"[A-Z][\w-]*(?:\s+[A-Z][\w-]*)*", text):
        words = [w for w in run.split() if w.lower() not in _NO_NAME]
        if words:
            found.append(words[-1])
    if not found and _US.search(_plain(question)):
        return ["US"]
    return found


def _has(name: str, title: str) -> bool:
    if name == "US":
        return bool(_US.search(title))
    stem = name.lower().rstrip("aeiouy")      # Ukraine, Ukrainian; Syria, Syrian
    if len(stem) < 4:
        stem = name.lower()
    return bool(re.search(rf"\b{re.escape(stem)}", title.lower()))


# "by December 31, 2026?", "before 2027?", "through January 8, 2027?"
_DATE = re.compile(r"\s(?:by|before|through|in|on|after)\s+(?:the\s+)?(?:end\s+of\s+)?"
                   r"(?:(?:January|February|March|April|May|June|July|August|September|October|November"
                   r"|December)\b|\d{4}).*")
# At two thirds "Trump raises tariffs on China" would be a report on "Will Trump visit China?".
TOPIC_SHARE = 2 / 3
# Pages made for every game, and tips. The first hits for the games of 01.01.2027 were these.
_GAME_PAGE = re.compile(r"\b(?:box\s+score|game\s+summary|predictions?|picks?|previews?|spread|forecasts?)\b", re.I)


def _on_topic(title: str, question: str) -> bool:
    """Whether a headline says nearly the same words as the question, dates aside."""
    if _GAME_PAGE.search(title):
        return False
    asked = {stem for stem, word in post_evidence._content(_DATE.sub("", _plain(question))).items()
             if word not in _NO_NAME | {"x", "vs"} and not re.fullmatch(r"20\d\d", word)}
    shared = asked & post_evidence._content(title).keys()
    return len(shared) >= 2 and len(shared) > TOPIC_SHARE * len(asked)


def matches(title: str, question: str, kinds: frozenset[str]) -> bool:
    """Whether a headline reports on the event of the question. `kinds` is what makes
    the market sensitive, empty for any other."""
    parties, text = names(question), _plain(title)
    return bool(parties) and not _NOT_A_REPORT.search(text) \
        and all(_has(n, text) for n in parties) \
        and (bool(kinds & sensitive_markets.by_words(title)) if kinds else _on_topic(text, question))


def _query(question: str) -> str:
    words = re.findall(r"[\w'.-]+", _DATE.sub("", question))
    return " ".join(w for w in words if w.lower() not in _NO_NAME and w != "x") + " when:7d"


def _title(item: dict) -> str:
    """The headline without the publisher behind it, fit to stand in quotation marks."""
    return " ".join(item["title"].removesuffix(f" - {item.get('source')}").replace('"', "'").split())


def find(question: str, kinds: frozenset[str], now: datetime,
         usable: Callable[[str], bool] = lambda title: True) -> Report | None:
    """The first report that fits, or None. `usable` is the caller's own test of the headline."""
    for item in news_scout.fetch_google_news(_query(question)):
        publisher = item.get("source", "").split(" - ")[0].strip()
        published = news_scout.parse_date(item.get("published", ""))
        if publisher not in PUBLISHERS or not published:
            continue
        published = published.astimezone(timezone.utc)
        title = _title(item)
        if title.isupper():      # a cover line, not a report
            continue
        if timedelta(0) <= now - published <= MAX_AGE and matches(title, question, kinds) and usable(title):
            return Report(title, publisher, published, item.get("link", ""))
    return None


def problem(question: str, report: Report) -> str | None:
    """The second look, right before the draft goes to Lars: the search still lists the report."""
    if any(_title(i) == report.title for i in news_scout.fetch_google_news(_query(question))):
        return None
    return "the news search no longer lists the report"


def search_failed() -> bool:
    """Whether a search of this run could not be read. Then no hit is no finding."""
    return bool(news_scout.FETCH_ERRORS)
