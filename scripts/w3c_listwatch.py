#!/usr/bin/env python3
"""W3C ListWatch — inbound monitor for W3C public mailing lists.

Separate from ThreadWatch on purpose. ThreadWatch speaks only to the GitHub API
and carries a thread/ack/roster model built around issue numbers. A mailing-list
archive is HTML with different failure modes, so it gets its own script, its own
state file and its own cron slot rather than a second source class inside
threadwatch.py.

What it does, twice a day:
  1. Fetch the month index of each watched list (current month + previous month,
     so a rollover cannot hide the last messages of the old month).
  2. Diff the message numbers against state/w3c_listwatch.json.
  3. For each new message, fetch its body and evaluate the trigger rules below.
  4. File one report if anything is new, or if a month index could not be
     fetched, through the shared app.notify gate (MOLTRUST_NOTIFY).
  5. Hand every new message to agents/listen_leser.py, where a model reads it in
     full and drafts the few answers worth Lars' time (ops LISTEN-INHALT-1228,
     29.12.2026). That replaced the daily list of subjects in the 08:00 bundle.

A month directory does not exist until its first message arrives, so HTTP 404
on a month index means "nothing posted yet" and is not an error. Any other
status (429, 5xx, a network error) means the month was not read: the report
names the list, the month and the status, and the run never says "nothing
new" for it (ops L7, 18.10.2026).

CLI flags:
  --dry-run     print the report instead of sending it; state is NOT written
  --seed        record the current state without reporting (first-run baseline)
"""

import argparse
import email.utils
import html as html_mod
import json
import logging
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

import requests

# Der Pfad zum Repo, aus der Datei selbst. Python legt beim Skriptaufruf
# das Verzeichnis des Skripts auf sys.path, nicht das
# Arbeitsverzeichnis — ohne diese Zeile braucht der Aufruf ein
# PYTHONPATH aus der Crontab, und eine Crontab, die den Suchpfad setzt,
# ist dieselbe unsichtbare Ueberstimmung wie POLL_RPC_URL am 09.10.2026.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agents import faden_radar, listen_leser
from app import notify

# ─── Paths ────────────────────────────────────────────────────────────────────

BASE = Path.home() / "moltstack"
STATE_FILE = BASE / "state" / "w3c_listwatch.json"
LOG_FILE = BASE / "logs" / "w3c_listwatch.log"
SECRETS_FILE = Path.home() / ".moltrust_secrets"
# Next to the code, not under HOME: the rosters are versioned data and travel
# with the script. A test would otherwise pass against a file only this server
# has.
SENDERS_FILE = (Path(__file__).resolve().parent.parent
                / "config" / "listwatch_senders.json")

# ─── Archive sources ──────────────────────────────────────────────────────────
#
# Two archives, and they agree on almost nothing above the message body. W3C
# numbers messages sequentially and names the author in a span; IETF keys them
# by a message-id hash and uses an em. The month path differs too (2026Sep vs
# 2026-09). Only `<pre>` for the body is common, which is why parse_body and
# fetch stay shared while everything above them is per-source.
#
# Each source supplies: the month-path format, the index URL, an entry regex,
# and a builder that turns one regex match into (id, subject, author, msg_url).

_W3C_ENTRY_RE = re.compile(
    r'<li><a id="msg\d+" href="(\d+)\.html">(.*?)</a>\s*'
    r'<span class="messages-list-author">(.*?)</span>',
    re.S,
)

# IETF: <li><a id="<hash>" href="/arch/msg/<list>/<hash>/">[list] Subject</a>, <em>Author</em></li>
_IETF_ENTRY_RE = re.compile(
    r'<li>\s*<a id="([^"]+)" href="(/arch/msg/[^"]+)">(.*?)</a>\s*,\s*<em>(.*?)</em>',
    re.S,
)

# Pipermail: <LI><A HREF="000360.html">[List] Subject\n</A><A NAME="360">&nbsp;</A>\n<I>Author\n</I>
_OPENID_ENTRY_RE = re.compile(
    r'<LI><A HREF="(\d+)\.html">(.*?)</A><A NAME="\d+">&nbsp;</A>\s*<I>(.*?)</I>',
    re.S,
)

SOURCES = {
    "w3c": {
        "month": lambda d: f"{d.year}{d.strftime('%b')}",
        "index": "https://lists.w3.org/Archives/Public/{lst}/{mon}/",
        "entry_re": _W3C_ENTRY_RE,
        # groups: (num, subject, author)
        "build": lambda g, lst, mon: (
            g[0], g[1], g[2],
            f"https://lists.w3.org/Archives/Public/{lst}/{mon}/{g[0]}.html",
        ),
    },
    "ietf": {
        "month": lambda d: f"{d.year}-{d.month:02d}",
        "index": "https://mailarchive.ietf.org/arch/browse/static/{lst}/{mon}/",
        "entry_re": _IETF_ENTRY_RE,
        # groups: (msgid_hash, path, subject, author)
        "build": lambda g, lst, mon: (
            g[0], g[2], g[3], f"https://mailarchive.ietf.org{g[1]}",
        ),
    },
    # OpenID Foundation, Pipermail (ops FADEN-RADAR-0101, 31.12.2026). It files
    # by week, so the "month" here is a week; month_keys gives five of them.
    "openid": {
        "month": lambda d: f"Week-of-Mon-{d - timedelta(days=d.weekday()):%Y%m%d}",
        "index": "https://lists.openid.net/pipermail/{lst}/{mon}/date.html",
        "entry_re": _OPENID_ENTRY_RE,
        # groups: (num, subject, author)
        "build": lambda g, lst, mon: (
            g[0], g[1], g[2],
            f"https://lists.openid.net/pipermail/{lst}/{mon}/{g[0]}.html",
        ),
    },
}

# ─── Watched lists ────────────────────────────────────────────────────────────
#
# (list name, source key). State is keyed by list name, so the two archives must
# not reuse a name; they do not today.

LISTS = [
    ("public-agent-conformance", "w3c"),
    ("public-agentprotocol", "w3c"),
    # Agent Identity CG. The "Knowledge Representation for the Trust Layer"
    # thread runs here across August and September and we are a participant in
    # it, so this was an active strand no watcher covered.
    ("public-agent-identity", "w3c"),
    # AI KR CG (ops TW-AIKR, 23.11.2026). The Trust KR task force and the
    # Trust Layer crosswalks run here; most of its trust threads are cross-posted
    # to public-agent-identity. It stands after that list on purpose: a
    # cross-post new on both in one run is reported under public-agent-identity,
    # where it has been reported until now, and dropped here (see duplicates).
    ("public-aikr", "w3c"),
    ("agent2agent", "ietf"),
    ("agentproto", "ietf"),
    ("audit", "ietf"),
    # SAMP discussion is moving here from agent2agent; dmsc is the ART-area BoF
    # "Dynamic Multi-agent Secured Collaboration", registered 2026-06-29.
    ("dmsc", "ietf"),
    # Added 29.12.2026 (ops LISTEN-INHALT-1228). They stand after the lists
    # above, so a cross-post stays reported where it was until now.
    ("icon", "ietf"),
    ("dawn", "ietf"),
    ("web-bot-auth", "ietf"),
    ("wimse", "ietf"),
    ("oauth", "ietf"),
    ("public-adacg", "w3c"),
    ("public-hai-teams", "w3c"),
    ("public-atp", "w3c"),
    # AI Identity Management CG. Its sublists (-usecases, -threatmodel) forward
    # here, so the main list alone is read (ops FADEN-RADAR-0101).
    ("openid-aiim", "openid"),
]

# Where a list added later starts. A list without state reads as all new, and
# for public-aikr that is 97 messages of October and November in the first run.
# The baseline applies only while the state has no entry for the list: messages
# before the start are recorded as seen without a report, from the start on
# they are reported. Once the list has state the entry has no effect.
# (list name) -> (month key as the source spells it, first message id reported)
LIST_START = {
    "public-aikr": ("2026Nov", "0060"),
}

# Lists that start with what is in the archive on their first run: everything
# there is recorded as seen, nothing of it is reported or read. LIST_START
# cannot say this for the IETF lists, their ids are hashes without an order.
# A month whose index does not answer on that run is kept in
# state["baseline_open"] and recorded when it does; without that its messages
# would all look new to the next run.
BASELINE_LISTS = {"icon", "dawn", "web-bot-auth", "wimse", "oauth",
                  "public-adacg", "public-hai-teams", "public-atp", "openid-aiim"}

# ─── Trigger rules ────────────────────────────────────────────────────────────
#
# Each rule is (label, predicate) over a parsed message. They only decorate the
# report — every new message is reported regardless. A trigger says "read this
# one first", never "suppress the rest".

# Participants already known, per list. A sender outside the set means the group
# is drawing people in, which is itself the signal. Only lists with an entry
# here get the NEW SENDER trigger: on a list whose roster we have not
# established, every sender would look new and the trigger would be noise.
#
# The rosters live in config/listwatch_senders.json since ops L8 (19.10.2026),
# when the four IETF lists were added and the sets grew to 286 names. One
# source, so a roster cannot be half here and half there. The file carries its
# own provenance: which months were read, and per month how many messages.
#
# A file that cannot be read leaves every roster empty. That silences the
# trigger rather than firing it on everyone — and because silence is the
# dangerous direction here, SENDERS_PROBLEM says so in the report.
KNOWN_SENDERS = {}
SENDERS_PROBLEM = None


def load_known_senders(path=None):
    """Rosters from config/listwatch_senders.json into KNOWN_SENDERS.

    Returns the problem as a string, or None when the file was read.
    """
    global KNOWN_SENDERS, SENDERS_PROBLEM
    path = Path(path or SENDERS_FILE)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        lists = data["lists"]
        if not isinstance(lists, dict) or not lists:
            raise ValueError("no lists in the file")
        KNOWN_SENDERS = {k: {str(n).strip().lower() for n in v}
                         for k, v in lists.items()}
        SENDERS_PROBLEM = None
    except Exception as e:
        KNOWN_SENDERS = {}
        SENDERS_PROBLEM = f"{path}: {type(e).__name__}: {e}"
    return SENDERS_PROBLEM

# Matched on word boundaries. Plain substring matching fires "repo" on every
# occurrence of "report" and "reporting", which on these lists is most messages.
STRUCTURE_TERMS = [
    "work item", "first work item", "charter", "chartered", "charters",
    "repository", "repo",
]

MOLTRUST_TERMS = [
    "moltrust", "aae", "action_ref", "action ref", "emilia", "kroehl",
    "moltycel", "psea",
]

CONVERGENCE_TERMS = [
    "8 sept", "8 september", "sept 8", "september 8",
    "evidence-record group", "evidence record group",
    # CMN-nn issue references from the IETF strands. Matched on a word boundary,
    # so "cmn" also catches "CMN-11".
    "cmn",
]

# Deliberately NOT a term: "audit". Every message on the audit list is reported
# anyway — triggers decorate, they never gate — so the term would add nothing
# there, while on agent2agent, agentproto and the two W3C lists "audit trail",
# "auditor" and "auditability" are ordinary vocabulary and would fire constantly.

# Terms that only earn their place on one list. The three lists above are global
# and carry the same reasoning as "audit": "resolution" and "delegation" are
# ordinary vocabulary on agent2agent and agentproto and would fire on nearly
# every message there, while on public-agent-identity they are the substance of
# the Knowledge Representation thread.
LIST_TERMS = {
    "public-agent-identity": [
        "delegation", "resolution", "knowledge representation", "kr",
    ],
}

# ─── CLI ──────────────────────────────────────────────────────────────────────

ap = argparse.ArgumentParser()
ap.add_argument("--dry-run", action="store_true",
                help="print the report, do not send, do not persist state")
ap.add_argument("--seed", action="store_true",
                help="record current message numbers without reporting")
ARGS = ap.parse_args()

# ─── Logging ──────────────────────────────────────────────────────────────────

LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
_fh = TimedRotatingFileHandler(LOG_FILE, when="D", interval=1, backupCount=14,
                               encoding="utf-8")
_fh.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s: %(message)s",
                                   datefmt="%Y-%m-%dT%H:%M:%SZ"))
_sh = logging.StreamHandler(sys.stdout)
_sh.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
log = logging.getLogger("w3c_listwatch")
log.setLevel(logging.INFO)
log.addHandler(_fh)
log.addHandler(_sh)

# ─── Helpers ──────────────────────────────────────────────────────────────────


def load_secrets_into_env():
    """Mirror ~/.moltrust_secrets into os.environ.

    app.notify.send_telegram reads the token and chat id from os.environ. Cron
    lines that source the secrets file cover this already; doing it here too
    means the script also works when invoked by hand.
    """
    if not SECRETS_FILE.exists():
        return
    for line in SECRETS_FILE.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k not in os.environ:
            os.environ[k] = v.strip().strip('"').strip("'")


def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except Exception:
            log.warning("state file unreadable, starting fresh")
    return {"lists": {}, "last_run": None}


def save_state(s):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(s, indent=2, sort_keys=True))
    tmp.replace(STATE_FILE)


def month_keys(source, now=None):
    """Previous and current month, spelled the way this source's archive does."""
    now = now or datetime.now(timezone.utc)
    if source == "openid":
        return [SOURCES[source]["month"](now - timedelta(weeks=w)) for w in range(4, -1, -1)]
    py, pm = (now.year - 1, 12) if now.month == 1 else (now.year, now.month - 1)
    fmt = SOURCES[source]["month"]
    return [fmt(datetime(py, pm, 1, tzinfo=timezone.utc)), fmt(now)]


# mailarchive.ietf.org blocks for 300 s once about 50 pages are read within a
# minute, with 429 and Retry-After (measured 29.12.2026, ops LISTEN-INHALT-1228);
# at half that pace it did not. So IETF pages are fetched two seconds apart, and
# a 429 is asked for again after the time the archive names. The budget bounds
# the waiting of a whole run; once it is spent a 429 is a failed fetch and the
# message stays unread.
IETF_PACE_S = 2.0
RETRY_429 = 2
WAIT_MAX_S = 330
wait_budget = {"s": 1200}
_last_ietf = {"t": 0.0}


def _pace(url):
    if "ietf.org" in url:
        pause = _last_ietf["t"] + IETF_PACE_S - time.monotonic()
        if pause > 0:
            time.sleep(pause)
        _last_ietf["t"] = time.monotonic()


def _wait_429(headers):
    """Seconds to wait after a 429, 0 when the budget of this run is spent."""
    value = (headers.get("Retry-After") or "").strip()
    pause = min(int(value) + 1, WAIT_MAX_S) if value.isdigit() else 30
    if pause > wait_budget["s"]:
        return 0
    wait_budget["s"] -= pause
    return pause


def fetch(url):
    """GET a URL. Returns (status, text). Network failure reads as status 0.

    The archive serves UTF-8 but does not always say so, and requests then
    guesses ISO-8859-1 and mangles every em-dash and accented name. Force it.
    """
    try:
        for attempt in range(RETRY_429 + 1):
            _pace(url)
            r = requests.get(url, timeout=20,
                             headers={"User-Agent": "moltrust-listwatch/1.0"})
            pause = _wait_429(r.headers) if r.status_code == 429 and attempt < RETRY_429 else 0
            if not pause:
                break
            log.info("HTTP 429, waiting %d s: %s", pause, url)
            time.sleep(pause)
        r.encoding = "utf-8"
        return r.status_code, r.text
    except Exception as e:
        log.warning("fetch failed %s: %s", url, type(e).__name__)
        return 0, ""


# A finished year of a small list moves to one page: /static/audit/2026-12/ answers
# 200 with a meta refresh to /static/audit/2026/ and no entry (measured 01.01.2027
# on audit, dmsc, icon and web-bot-auth; oauth and wimse keep their months). The
# year page carries every message below a heading like <strong>Dec 31 2026</strong>.
_IETF_YEAR_RE = re.compile(r"""http-equiv="refresh"\s+content="0;URL='(/arch/browse/static/[^/']+/\d{4}/)'""")
_IETF_DAY_RE = re.compile(r"<strong>\s*([A-Z][a-z]{2} \d{1,2} \d{4})\s*</strong>")
_year_pages = {}                       # url -> (status, html), for this run
YEAR_UNREADABLE = "year index not readable"
INDEX_EMPTY = "index empty, messages known"


def fetch_index(lst, source, mon):
    """(status, html) of one month index; the html holds the entries of that month only.

    The status is YEAR_UNREADABLE when the archive points to a year page that
    does not answer or has no date headings, so the month never reads as empty.
    """
    status, text = fetch(SOURCES[source]["index"].format(lst=lst, mon=mon))
    m = _IETF_YEAR_RE.search(text) if source == "ietf" and status == 200 else None
    if not m:
        return status, text
    url = f"https://mailarchive.ietf.org{m.group(1)}"
    if url not in _year_pages:
        _year_pages[url] = fetch(url)
    status, page = _year_pages[url]
    days = _IETF_DAY_RE.split(page)    # [before, day, html, day, html, ...]
    if status != 200 or len(days) < 3:
        return YEAR_UNREADABLE, ""
    return 200, "".join(html for day, html in zip(days[1::2], days[2::2])
                        if datetime.strptime(day, "%b %d %Y").strftime("%Y-%m") == mon)


def parse_index(html, source, lst, mon):
    """[(id, subject, author, msg_url)] from a month index, sorted by id.

    IETF ids are message-id hashes, so the sort is lexical rather than
    chronological there. Order only decides how the report reads; membership is
    what the state diff turns on.
    """
    src = SOURCES[source]
    clean = lambda s: html_mod.unescape(re.sub(r"<[^>]+>", "", s)).strip()
    out = []
    for g in src["entry_re"].findall(html):
        mid, subj, auth, url = src["build"](g, lst, mon)
        out.append((mid, clean(subj), clean(auth), url))
    return sorted(out, key=lambda t: t[0])


def describe_status(status):
    """How a failed index fetch reads in the report. fetch() returns 0 when the
    request never got an answer, fetch_index() a text."""
    if isinstance(status, str):
        return status
    return "network error" if status == 0 else f"HTTP {status}"


def build_report(sections, skipped, total_new, unread=()):
    """The Telegram text, or None when there is nothing to say.

    `skipped` lists (list, month, status) for every month index that was not
    read. Until 18.10.2026 such a month was logged and dropped, and a run whose
    every fetch got 429 ended with "nothing new" - an archive outage read like a
    quiet list (ops L7). A skipped month is now a reason to report on its own.

    `unread` lists (list, author, subject, url, status) for every message whose
    page did not answer. It is not counted as seen, so the next run takes it
    again (ops LISTEN-INHALT-1228).
    """
    if not sections and not skipped and not unread:
        return None
    head = f"W3C ListWatch — {total_new} new message(s)"
    if skipped:
        head += f", {len(skipped)} month index(es) not fetched"
    if unread:
        head += f", {len(unread)} message(s) not fetched"
    parts = list(sections)
    if unread:
        lines = ["Messages not fetched — not read, the next run retries them:"]
        for lst, auth, subj, url, status in unread:
            lines.append(f"  [{lst}] {auth} — {subj} ({describe_status(status)}) {url}")
        parts.append("\n".join(lines))
    if skipped:
        lines = ["Not fetched — these were not read, the next run retries them:"]
        for lst, mon, status in skipped:
            lines.append(f"  [{lst}] {mon}: {describe_status(status)}")
        parts.append("\n".join(lines))
    return head + "\n\n" + "\n\n".join(parts)


EMPTY_MESSAGE = "(The archive shows this message with an empty body.)"


def parse_body(html):
    """The message body, with quoted lines dropped.

    Quoted material is removed before the triggers run: a reply that quotes an
    earlier message would otherwise re-fire every trigger the original fired,
    every time someone answers it.
    """
    m = re.search(r"<pre[^>]*>(.*?)</pre>", html, re.S | re.I)      # Pipermail writes <PRE>
    if m:
        body = re.sub(r"<[^>]+>", "", m.group(1))
    else:
        # A message sent as HTML only has no <pre>: W3C marks its body with
        # comments, the IETF archive puts it into msg-payload. Until
        # 29.12.2026 such a message read as empty.
        m = (re.search(r'<!-- body="start" -->(.*?)<!-- body="end" -->', html, re.S)
             or re.search(r'<div class="msg-payload">(.*?)</div>\s*<!-- msg-body -->', html, re.S))
        if not m:
            return ""
        body = re.sub(r"(?is)<(blockquote|style|script)\b.*?</\1>", "", m.group(1))
        body = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h\d)>", "\n", body)
        body = re.sub(r"<[^>]+>", "", body)
    body = html_mod.unescape(body)
    own = "\n".join(l for l in body.splitlines() if not l.lstrip().startswith(">"))
    # A message whose every line is marked as a quote is the author's own text
    # (audit, 07.12.2026). One in 1,500 messages is really empty: that is said,
    # while a page whose body block is not found stays without a text and open.
    return own if own.strip() else body if body.strip() else EMPTY_MESSAGE


def message_ids(html, source):
    """(Message-ID, [In-Reply-To ids]) of one archived message, as printed by
    the archive. Both archives carry them: W3C as HTML comments above the body
    (`<!-- id="…" -->`, `<!-- inreplyto="…" -->`), the IETF archive in the raw
    header block above `<pre>`. Ids are compared without angle brackets.
    """
    if source == "w3c":
        mid = re.search(r'<!-- id="([^"]*)" -->', html)
        irt = re.search(r'<!-- inreplyto="([^"]*)" -->', html)
        return ((html_mod.unescape(mid.group(1)) if mid else ""),
                [html_mod.unescape(irt.group(1))] if irt and irt.group(1) else [])
    if source == "openid":
        # Pipermail prints a message's own id only inside its reply link, and
        # what the message answers nowhere. A reply to Lars is therefore not
        # recognised here; a post that names him or MolTrust still is.
        mid = re.search(r'HREF="mailto:[^"]*?In-Reply-To=%3C([^"&]+?)%3E"', html)
        return (urllib.parse.unquote(mid.group(1)) if mid else ""), []
    pre = html.find("<pre")
    if pre < 0:
        pre = html.find('<div class="msg-payload">')
    head = html_mod.unescape(re.sub(r"<[^>]+>", "\n", html[:pre if pre > 0 else len(html)]))
    # The archive indents every header line inside its <p>; anchor after the
    # indent. Without it 144 of 271 pages read as "no id" (measured 08.11.2026).
    mid = re.search(r"^[ \t]*Message-I[dD]:\s*<([^<>\s]+)>", head, re.M)
    irt = re.search(r"^[ \t]*In-Reply-To:\s*((?:\s*<[^<>\s]+>)+)", head, re.M)
    return ((mid.group(1) if mid else ""),
            re.findall(r"<([^<>\s]+)>", irt.group(1)) if irt else [])


def message_date(html, source):
    """When the message was sent, as ISO time in UTC, or None."""
    try:
        if source == "w3c":
            m = re.search(r'<!-- isosent="(\d{14})" -->', html)
            when = datetime.strptime(m.group(1), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
        elif source == "openid":
            m = re.search(r"<I>\w{3} (\w{3} +\d+ [\d:]{8} UTC \d{4})</I>", html)
            when = datetime.strptime(m.group(1), "%b %d %H:%M:%S UTC %Y").replace(tzinfo=timezone.utc)
        else:
            m = re.search(r"^[ \t]*Date:\s*([^<\n]+)", html, re.M)
            when = email.utils.parsedate_to_datetime(html_mod.unescape(m.group(1)).strip())
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
    except (AttributeError, TypeError, ValueError):
        return None
    return when.astimezone(timezone.utc).isoformat()


def read_page(url, source):
    """One message page for agents/listen_leser.py, or None when it did not answer."""
    st, mhtml = fetch(url)
    time.sleep(1)                      # be polite to the archive
    if st != 200:
        return None
    return {"text": parse_body(mhtml), "msgid": message_ids(mhtml, source)[0],
            "datum": message_date(mhtml, source)}


# ─── Upgrade: does this message concern us? (ops MELD-LIST, 08.11.2026) ───────
#
# Since NOTIFY-4 (07.11.2026) the report is filed, not sent. A message reaches
# Lars on Telegram only on facts read from the message itself:
#   - it answers one of Lars' own posts (its In-Reply-To names a Message-ID
#     of a message Lars wrote to a watched list), or
#   - its subject or body, quotes removed, names moltrust, AAE or draft-kroehl.
# Lars' own messages are never upgraded. The trigger marks above do not
# upgrade: measured over 05.-08.11.2026 (98 messages, ops MELD-LIST) every mark
# fired at least as often on messages Lars read and left as on those that led
# to an answer, and NEW SENDER alone fired on 54 of the 98.
# Limit of the reply test: a mail client that sets no In-Reply-To (9 of the 98)
# cannot be matched to Lars' post.
LARS_AUTHOR_RE = re.compile(r"\bkroehl\b", re.I)
# "@moltrust" is an address in a Cc or attribution line ("Lars <lars@moltrust.ch>
# wrote:"), not a mention; measured 08.11.2026 it was the only reason two
# messages fired. A link (moltrust.ch, api.moltrust.ch) still counts.
UPGRADE_TERMS_RE = re.compile(r"(?<!@)\bmoltrust\b|\baae\b|\bdraft-kroehl\b", re.I)
# "kroehl" alone since ops TW-AIKR (23.11.2026): a message that names Lars
# without naming the draft concerns us as much as one that names the draft.
# His name also stands in header and attribution lines that only address him
# ("Cc: Lars Kersten Kroehl <...>", "On Mon, Lars Kroehl wrote:"), the same
# noise as "@moltrust" above; those lines are dropped before the name is
# matched. A reply to him is caught by In-Reply-To, not by the name.
NAME_RE = re.compile(r"(?<!-)\bkroehl\b", re.I)
_ADDRESS_LINE_RE = re.compile(
    r"^\s*(?:cc|to|from|an|von|sent|gesendet|date)\s*:"
    r"|(?:wrote|schrieb|a écrit)\s*:\s*$"
    r"|^\s*(?:am|on)\s.*\b(?:schrieb|wrote)\b"
    # Attribution wrapped before "wrote:", as two Aug/Sep 2026 public-aikr
    # messages carry it: "On Tue, Jul 21, 2026 at 5:31 PM Lars Kersten Kroehl".
    r"|^\s*(?:on|am)\s+(?:\d|(?:mon|tue|wed|thu|fri|sat|sun|mo|di|mi|do|fr|sa|so)\w*\b)"
    # Archive navigation pasted into a body: "Next message: Lars Kersten Kroehl: ..."
    r"|^\s*(?:next|previous|reply|in reply to)\s+message\s*:"
    r"|^\s*(?:next|previous) in thread\s*:",
    re.I)


def _without_address_lines(text):
    return "\n".join(ln for ln in text.splitlines() if not _ADDRESS_LINE_RE.search(ln))


def is_lars(author):
    return bool(LARS_AUTHOR_RE.search(author or ""))


def upgrade_reasons(author, subject, body, in_reply_to, lars_ids):
    """Why a message is upgraded; empty when it is not."""
    if is_lars(author):
        return []
    why = []
    if set(in_reply_to) & set(lars_ids):
        why.append("antwortet auf Lars")
    text = f"{subject}\n{body}"
    found = {m.group(0).lower() for m in UPGRADE_TERMS_RE.finditer(text)}
    if NAME_RE.search(_without_address_lines(text)):
        found.add("kroehl")
    found = sorted(found)
    if found:
        why.append("nennt " + ", ".join(found))
    return why


def _month_date(source, mon):
    return datetime.strptime(mon, "%Y%b" if source == "w3c" else "%Y-%m")


def before_start(lst, source, mon, mid):
    """True when (mon, mid) lies before the LIST_START of a newly added list."""
    start = LIST_START.get(lst)
    if not start:
        return False
    smon, sid = start
    a, b = _month_date(source, mon), _month_date(source, smon)
    return a < b or (a == b and mid < sid)


def _norm(s):
    return re.sub(r"\s+", " ", s or "").strip().lower()


def find_duplicates(per_list, indexes, fetch_page):
    """Decide per new message whether it is reported or a duplicate.

    A cross-posted message is archived on each list with the same Message-ID.
    Two cases:
      - both copies are new in this run: the first in LISTS order is reported,
        the later one is a duplicate of it;
      - the other copy was already seen in an earlier run, so it has been
        reported then: the new copy is a duplicate. Its Message-ID is not in the
        state, so candidates are found in the month indexes by author and
        subject, and only those candidates are fetched to compare the id.
    A message without a Message-ID, or whose candidate cannot be fetched, is
    reported: two lines for one message cost a re-read, a dropped one is lost.

    Returns {(lst, mon, mid): None | "list/mon/id"} — None means reported.
    """
    decision = {}
    run_ids = {}
    for lst, new_entries in per_list:
        for e in new_entries:
            mon, mid, subj, auth = e[0], e[1], e[2], e[3]
            own = e[8]
            key = (lst, mon, mid)
            if not own:
                decision[key] = None
                continue
            if own in run_ids:
                decision[key] = run_ids[own]
                continue
            dup = None
            for olst, months in indexes.items():
                if olst == lst or dup:
                    continue
                for omon, (entries, fresh_ids, source) in months.items():
                    for cmid, csubj, cauth, curl in entries:
                        if cmid in fresh_ids:
                            continue        # new copies are compared by run_ids
                        if _norm(cauth) != _norm(auth) or _norm(csubj) != _norm(subj):
                            continue
                        cid = fetch_page(curl, source)
                        if cid and cid == own:
                            dup = f"{olst}/{omon}/{cmid}"
                            break
                    if dup:
                        break
            decision[key] = dup
            if not dup:
                run_ids[own] = f"{lst}/{mon}/{mid}"
    return decision


def _matches(terms, hay):
    """Terms present in hay on word boundaries, deduplicated and sorted."""
    return sorted({t for t in terms
                   if re.search(r"\b" + re.escape(t) + r"\b", hay)})


def triggers_for(lst, author, subject, body):
    hay = f"{subject}\n{body}".lower()
    hits = []
    roster = KNOWN_SENDERS.get(lst)
    if roster is not None and author.strip().lower() not in roster:
        hits.append("NEW SENDER")
    for label, terms in (("STRUCTURE", STRUCTURE_TERMS),
                         ("MOLTRUST", MOLTRUST_TERMS),
                         ("CONVERGENCE", CONVERGENCE_TERMS)):
        found = _matches(terms, hay)
        if found:
            hits.append(f"{label}: {', '.join(found)}")
    found = _matches(LIST_TERMS.get(lst, []), hay)
    if found:
        hits.append(f"LIST: {', '.join(found)}")
    return hits


# ─── Main ─────────────────────────────────────────────────────────────────────


def main():
    load_secrets_into_env()
    # A run marker, in the shape the other agents use (config/expectations.yaml
    # keys its run_marker off lines like these). It bounds the run in the log:
    # without it a run that dies after a skip leaves that skip dangling, and
    # scripts/listwatch_skip_check.py counted it against the closing line of
    # the *next* run — a quiet list would then report a silent skip it never
    # had (measured 18.10.2026).
    log.info("W3C LISTWATCH — %d list(s)", len(LISTS))
    state = load_state()
    sections = []
    skipped = []
    unread = []            # messages whose page did not answer
    total_new = 0
    per_list = []
    upgrades = []
    handover = []          # every new message, for agents/listen_leser.py
    baseline_open = state.setdefault("baseline_open", {})
    old_ids = {f"{lst}/{mon}/{mid}" for lst, months in state.setdefault("lists", {}).items()
               for mon, mids in months.items() for mid in mids}
    lars_ids = set(state.get("lars_msgids", []))
    lars_done = set(state.get("lars_posts_read", []))

    # Rosters first, and a failure to read them is said out loud. Without this
    # section a missing file would only drop the NEW SENDER marks, and a report
    # that silently stops marking newcomers reads like a list nobody new joined.
    problem = load_known_senders()
    if problem:
        log.error("known senders not loaded: %s", problem)
        sections.append("Known senders not loaded — no NEW SENDER marks in this "
                        f"report:\n  {problem}")
    else:
        log.info("known senders: %s",
                 ", ".join(f"{k} {len(v)}" for k, v in sorted(KNOWN_SENDERS.items())))

    dates = {}             # (list, month, id) -> when the message was sent
    indexes = {}           # lst -> mon -> (entries, fresh ids, source), for duplicates
    for lst, source in LISTS:
        first_run = lst not in state["lists"]
        if first_run and lst in BASELINE_LISTS:
            baseline_open[lst] = month_keys(source)
        seen_by_month = state["lists"].setdefault(lst, {})
        new_entries = []

        for mon in month_keys(source):
            status, text = fetch_index(lst, source, mon)

            if status == 404:
                log.info("%s %s: no month directory yet", lst, mon)
                # Nothing was there, so whatever comes later is new.
                if mon in baseline_open.get(lst, []):
                    baseline_open[lst].remove(mon)
                continue
            if status != 200:
                log.warning("%s %s: %s, skipping this month", lst, mon,
                            status if isinstance(status, str) else f"HTTP {status}")
                skipped.append((lst, mon, status))
                continue

            # An IETF month page exists before its first message and answers 200
            # with an empty index, where W3C would still 404. Both mean the same
            # thing and both are normal; parse_index simply returns nothing.
            entries = parse_index(text, source, lst, mon)
            known = set(seen_by_month.get(mon, []))
            if known and not entries:
                # Messages do not leave an archive all at once; the page changed.
                log.warning("%s %s: %s, skipping this month", lst, mon, INDEX_EMPTY)
                skipped.append((lst, mon, INDEX_EMPTY))
                continue
            if first_run and lst in LIST_START:
                base = {e[0] for e in entries if before_start(lst, source, mon, e[0])}
                known |= base
                log.info("%s %s: first run, %d message(s) before %s recorded as seen",
                         lst, mon, len(base), "/".join(LIST_START[lst]))
            if mon in baseline_open.get(lst, []):
                base = {e[0] for e in entries} - known
                known |= base
                old_ids |= {f"{lst}/{mon}/{i}" for i in base}
                baseline_open[lst].remove(mon)
                log.info("%s %s: baseline, %d message(s) recorded as seen", lst, mon, len(base))
            fresh = [e for e in entries if e[0] not in known]
            log.info("%s %s: %d message(s), %d new", lst, mon, len(entries), len(fresh))

            # Lars' own posts, new or not, give the Message-IDs a reply is
            # matched against. Fetched once each; also in --seed, so the first
            # real run already knows the posts of the two months it reads.
            fresh_ids = {e[0] for e in fresh}
            for mid, subj, auth, msg_url in entries:
                key = f"{lst}/{mon}/{mid}"
                if not is_lars(auth) or key in lars_done:
                    continue
                if mid in fresh_ids and not ARGS.seed:
                    continue               # fetched below with the new ones
                st, mhtml = fetch(msg_url)
                if st == 200:
                    own_id, _ = message_ids(mhtml, source)
                    if own_id:
                        lars_ids.add(own_id)
                    lars_done.add(key)
                time.sleep(1)

            missed = set()
            for mid, subj, auth, msg_url in fresh:
                body, irt, own_id = "", [], ""
                if not ARGS.seed:
                    st, mhtml = fetch(msg_url)
                    if st != 200:
                        # Not seen: neither the upgrade rule nor a model has
                        # read it. The next run finds it new again.
                        log.warning("%s/%s/%s: message page %s, not read", lst, mon, mid,
                                    describe_status(st))
                        unread.append((lst, auth, subj, msg_url, st))
                        missed.add(mid)
                        handover.append({"liste": lst, "monat": mon, "mid": mid, "url": msg_url,
                                         "autor": auth, "betreff": subj, "text": None,
                                         "offen_grund": f"Archivseite: {describe_status(st)}"})
                        time.sleep(1)
                        continue
                    else:
                        body = parse_body(mhtml)
                        own_id, irt = message_ids(mhtml, source)
                        dates[(lst, mon, mid)] = message_date(mhtml, source)
                        if is_lars(auth):
                            if own_id:
                                lars_ids.add(own_id)
                            lars_done.add(f"{lst}/{mon}/{mid}")
                    time.sleep(1)          # be polite to the archive
                new_entries.append((mon, mid, subj, auth, msg_url,
                                    triggers_for(lst, auth, subj, body), body, irt,
                                    own_id))

            seen_by_month[mon] = sorted(({e[0] for e in entries} | known) - missed)
            indexes.setdefault(lst, {})[mon] = (entries, {e[0] for e in fresh}, source)

        if new_entries and not ARGS.seed:
            per_list.append((lst, new_entries))

    def _page_id(url, source):
        st, mhtml = fetch(url)
        time.sleep(1)
        return message_ids(mhtml, source)[0] if st == 200 else ""

    dups = find_duplicates(per_list, indexes, _page_id)

    # Upgrades after all lists are read: a reply and Lars' post can arrive in
    # the same run, on different lists.
    for lst, new_entries in per_list:
        kept = [e for e in new_entries if not dups.get((lst, e[0], e[1]))]
        for e in new_entries:
            dup = dups.get((lst, e[0], e[1]))
            # One line per new message: what the run decided (ops TW-AIKR).
            log.info("decision %s/%s/%s: %s", lst, e[0], e[1],
                     f"duplicate of {dup}, not reported" if dup else "reported")
            row = {"liste": lst, "monat": e[0], "mid": e[1], "betreff": e[2], "autor": e[3],
                   "url": e[4], "text": e[6], "msgid": e[8], "datum": dates.get((lst, e[0], e[1])),
                   "offen_grund": "kein Text auf der Archivseite lesbar"}
            if dup:
                row["status"] = "dublette"
            elif not is_lars(e[3]):
                row["hoch"] = "; ".join(upgrade_reasons(e[3], e[2], e[6], e[7], lars_ids))
            handover.append(row)
        if not kept:
            continue
        total_new += len(kept)
        lines = [f"[{lst}] {len(kept)} new"]
        if len(kept) < len(new_entries):
            lines[0] += f" ({len(new_entries) - len(kept)} cross-post(s) reported under another list)"
        for mon, mid, subj, auth, msg_url, hits, body, irt, _own in kept:
            why = upgrade_reasons(auth, subj, body, irt, lars_ids)
            log.info("relevance %s/%s/%s: %s", lst, mon, mid,
                     ("HOCHGESTUFT: " + "; ".join(why)) if why else "not upgraded")
            lines.append(f"  {auth} — {subj}")
            lines.append(f"    {msg_url}")
            if why:
                lines.append(f"    >> HOCHGESTUFT: {'; '.join(why)}")
                upgrades.append((lst, auth, subj, msg_url, why))
            for h in hits:
                lines.append(f"    !! {h}")
        sections.append("\n".join(lines))
    state["lars_msgids"] = sorted(lars_ids)
    state["lars_posts_read"] = sorted(lars_done)

    state["last_run"] = datetime.now(timezone.utc).isoformat()

    if ARGS.seed:
        if not ARGS.dry_run:
            save_state(state)
        log.info("seeded; no report sent")
        return 0

    report = build_report(sections, skipped, total_new, unread)
    if report is None:
        log.info("nothing new")
        if ARGS.dry_run:
            return 0
        # Posts of an earlier run may still be waiting for the model.
        return finish(state, old_ids, handover, indexes)

    upgrade = build_upgrade(upgrades)

    if ARGS.dry_run:
        if upgrade:
            print("─── UPGRADE ───")
            print(upgrade)
            print("─── /UPGRADE ───")
        print("─── REPORT ───")
        print(report)
        print("─── /REPORT ─── (dry-run: state not written)")
        return 0

    # Two targets for an upgraded message (MELD-LIST criterion 5): the short
    # HANDELN message, and the full report, which is filed and carries the same
    # message marked ">> HOCHGESTUFT".
    upgrade_ok = True
    if upgrade:
        upgrade_ok = notify.send_telegram(upgrade, channel=notify.WORKLOG, art="listwatch-treffer")
        log_outcome("upgrade", upgrade_ok, notify.letzter_grund(),
                    f"{len(upgrades)} message(s)")
    report_ok = notify.send_telegram(report, channel=notify.WORKLOG, chunk=True, art="pipeline-bericht")
    log_outcome("report", report_ok, notify.letzter_grund(),
                f"{total_new} new, {len(skipped)} not fetched"
                + (f", {len(unread)} message(s) not fetched" if unread else ""))

    if report_ok and upgrade_ok:
        return finish(state, old_ids, handover, indexes)

    # State is deliberately not advanced. A message counted as seen but never
    # delivered is a silently lost alert; leaving it unseen costs one repeat.
    log.error("state not advanced, these %d message(s) will be reported again next run",
              total_new)
    return 1


def finish(state, old_ids, handover, indexes):
    """Hand the new messages to the reader, advance the state, let it read.

    In this order: a message counts as seen only once the reader's store has
    it. From then on the store keeps it open until a model has read it, so a
    model that is down costs no message, and it must not hold the state.
    """
    now = datetime.now(timezone.utc)
    try:
        con = listen_leser.oeffnen()
        rows = [dict(zip(("liste", "monat", "mid"), k.split("/", 2)), status="altbestand")
                for k in sorted(old_ids)]
        listen_leser.aufnehmen(con, rows + handover, now)
    except Exception as e:
        log.error("reader store not writable (%s: %s), state not advanced, these %d message(s) "
                  "will be reported again next run", type(e).__name__, e, len(handover))
        return 1
    save_state(state)
    entries = {lst: {mon: v[0] for mon, v in months.items()} for lst, months in indexes.items()}
    # The radar first: both share the cap of the day. On 02.01.2027 the drafts had
    # used it up, and eight threads and the weekly proposals fell out. A thread
    # costs under a cent, and a draft that no longer fits stays a candidate.
    rc = thread_radar(con, now, entries) if now.hour < 18 else 0
    return max(rc, read_new(con, now, entries))


def half_year(now):
    """The index entries of every list for six months, {list: {month: entries}}.

    The weekly proposals are checked against Lars' earlier posts, and on the
    first of a month the two months of a normal run are barely one. Raises when
    an index does not answer: a gap would read as "Lars never wrote about it".
    """
    out = {}
    for lst, source in LISTS:
        if source == "openid":
            keys = [SOURCES[source]["month"](now - timedelta(weeks=w)) for w in range(26)]
        else:
            first = [divmod(now.year * 12 + now.month - 1 - back, 12) for back in range(6)]
            keys = [SOURCES[source]["month"](datetime(y, m + 1, 1, tzinfo=timezone.utc)) for y, m in first]
        for mon in keys:
            status, text = fetch_index(lst, source, mon)
            time.sleep(0.5)
            if status not in (200, 404):
                raise RuntimeError(f"Index {lst} {mon}: {describe_status(status)}")
            out.setdefault(lst, {})[mon] = parse_index(text, source, lst, mon) if status == 200 else []
    return out


def thread_radar(con, now, entries):
    """The daily thread report (ops FADEN-RADAR-0101). Returns the exit code."""
    from agents import mail_agent
    try:
        r = faden_radar.lauf(
            con, jetzt=now, indexe=entries, seite=read_page, modell=listen_leser.api_modell,
            gh=mail_agent.GitHub(), halbjahr=lambda: half_year(now),
            senden=lambda text: notify.send_telegram(text, channel=notify.WORKLOG, chunk=True, art="faden-radar"))
        log.info("thread radar: %d thread(s), %d on topic, %d pending, %.3f USD, week: %s", r["faeden"],
                 r["themen"], r["offen"], r["usd"], r["woche"])
        notify.send_telegram(r["bericht"], channel=notify.WORKLOG, art="pipeline-bericht")
        return 0 if r["fertig"] else 1
    except Exception as e:
        log.exception("thread radar failed: %s", type(e).__name__)
        notify.send_telegram(f"Faden-Radar: Lauf abgebrochen ({type(e).__name__}). Die Fäden sind nicht bewertet, "
                             "der nächste Tageslauf holt sie nach.", channel=notify.WORKLOG, art="pipeline-fehler")
        return 1


def read_new(con, now, entries):
    """Let agents/listen_leser.py read what is open. Returns the exit code."""
    try:
        r = listen_leser.lauf(
            con, jetzt=now, tageslauf=now.hour < 18, seite=read_page, indexe=entries,
            modell=listen_leser.api_modell, hausregeln=house_rules(),
            senden=lambda text: notify.send_telegram(text, channel=notify.WORKLOG, chunk=True,
                                                     art="listen-vorlage"))
        log.info("reader: %d new, %d read, %d open, %.3f USD, message %s", r["neu"], r["gelesen"],
                 r["offen"], r["usd"], {None: "none", True: "sent", False: "not delivered"}[r["gesendet"]])
        ok = notify.send_telegram(r["bericht"], channel=notify.WORKLOG, chunk=True, art="pipeline-bericht")
        log_outcome("reader report", ok, notify.letzter_grund(), f"{r['offen']} open")
        return 0 if r["gesendet"] is not False else 1
    except Exception as e:
        # The posts stay open in the store and the next run reads them.
        # scripts/listen_inhalt_check.py turns red when that lasts.
        log.exception("reader failed: %s", type(e).__name__)
        notify.send_telegram(f"Listen-Inhalt: Lauf abgebrochen ({type(e).__name__}). Die neuen Beiträge sind "
                             "nicht gelesen und bleiben offen, der nächste Lauf holt sie nach.",
                             channel=notify.WORKLOG, art="pipeline-fehler")
        return 1


def house_rules():
    """ops/sprachregeln.md of this day; empty when unreadable, then nothing is drafted."""
    from agents import mail_agent
    try:
        return mail_agent.sprachregeln_laden(mail_agent.GitHub())
    except Exception as e:
        log.error("ops/sprachregeln.md not read: %s", type(e).__name__)
        return ""


def log_outcome(what, ok, grund, detail):
    """One line that says where a message went (MELD-LIST criterion 7).

    send_telegram returns True for a filed message as well as for a sent one;
    until 08.11.2026 this script logged "report sent" for both, so a filing
    and a delivery read alike, and only a failure stood apart. notify records
    the reason of the last non-send: "ablage" for a filing, "gedrosselt" for a
    repeat, empty for a real send.
    """
    if ok and not grund:
        log.info("%s sent (%s)", what, detail)
    elif ok and grund == "ablage":
        log.info("%s filed, not sent (%s)", what, detail)
    elif ok:
        log.info("%s not sent: %s (%s)", what, grund, detail)
    else:
        log.error("%s not delivered: %s (%s)", what, grund or "send failed", detail)


def build_upgrade(upgrades):
    """The HANDELN message for upgraded list messages, or None.

    Four lines at most reach Telegram (notify.kurz_fassen); a longer text is
    cut and filed in full, and the report carries every upgraded message too.
    """
    if not upgrades:
        return None
    n = len(upgrades)
    head = ("Lars muss: entscheiden, ob er antwortet. "
            + ("Ein Listenbeitrag betrifft uns." if n == 1
               else f"{n} Listenbeitraege betreffen uns."))
    lines = [head]
    for lst, auth, subj, url, why in upgrades:
        lines.append(f"[{lst}] {auth} ({'; '.join(why)}): {subj} {url}")
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
