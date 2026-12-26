"""Blog syndication — one new post becomes an X thread, a LinkedIn draft and a
Bluesky mirror.

Polls https://moltrust.ch/blog/feed.xml every 30 minutes. A feed item that is
new to the state file gets drafted into a 4-6 tweet thread: the hook carries no
link, the link sits in the last tweet. The draft passes the (a)-(f) pre-send
scan in agents/voice_gate.py before anything is posted; a blocked draft goes to
Telegram instead of to X and is retried on the next runs, then left alone.

The LinkedIn side is a draft only — it goes to Telegram for Lars to paste into
the company page. The Bluesky mirror posts itself, but only once
BLUESKY_HANDLE and BLUESKY_APP_PASSWORD exist in ~/.moltrust_secrets; without
them the run logs the skip and carries on.

First run on a fresh state file seeds every current feed item as seen and posts
nothing, so switching this on does not fire forty threads at the archive.

Cron: every 30 min.

    python agents/syndicate.py                 # the scheduled run
    python agents/syndicate.py --dry-run       # draft the newest item, post nothing
    python agents/syndicate.py --dry-run --guid <url>   # same, for one named item
"""
from __future__ import annotations

import datetime
import html
import hashlib
import json
import logging
import os
import re
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import anthropic
import httpx
# The feed is our own server over HTTPS, which is exactly the assumption that
# stops holding the day that server is the thing that went wrong.
from defusedxml import ElementTree as ET

from app import notify
from app import social_release
from app import tagesbericht_eingang
from agents import linkedin_rules, voice_gate, x_meter, x_post

FEED_URL = "https://moltrust.ch/blog/feed.xml"
MODEL_DRAFT = "claude-opus-5"
DATA_DIR = os.path.expanduser("~/moltstack/data")
LOG_DIR = os.path.expanduser("~/moltstack/logs")
STATE_FILE = os.path.join(DATA_DIR, "syndicate_state.json")
HEARTBEAT_FILE = os.path.join(DATA_DIR, "syndicate_heartbeat.json")

MAX_DRAFT_ATTEMPTS = 3
THREAD_MIN, THREAD_MAX = 4, 6
BLUESKY_LIMIT = 300

logging.basicConfig(level=logging.INFO,
                    format="[%(asctime)s] %(levelname)s: %(message)s",
                    datefmt="%Y-%m-%dT%H:%M:%S")
log = logging.getLogger("syndicate")
# httpx logs every request URL at INFO, which writes the Telegram bot token into
# the log file in clear text. Keep it at WARNING here.
logging.getLogger("httpx").setLevel(logging.WARNING)
os.makedirs(DATA_DIR, exist_ok=True)

# my-voice-en §0: the feed's own <category> picks the sarcasm tier.
REGISTER_TIER = {
    "opinion": "Opinion — full dry bite. Sarcasm through number, never adjective.",
    "analysis": "Analysis — measured. The number carries the point, one dry turn at most.",
    "compliance": "Compliance — none. Sober, precise, no irony.",
    "research": "Research — none. Sober, precise, no irony.",
    "engineering": "Engineering — none. Sober, precise, no irony.",
    "security": "Security — none. Sober, precise, no irony.",
}
DEFAULT_TIER = REGISTER_TIER["analysis"]


def register_of(item: dict) -> tuple[str, str]:
    """(category, tier) for an item. Analysis stays the default, but a default
    that is applied silently is the fault (2026-10-08): the run logs that the
    feed item carries no category, or one the table does not know."""
    raw = (item.get("category") or "").strip()
    if not raw:
        log.warning(f"feed item has no <category>: {item.get('link')} — register defaults to Analysis")
        return "Analysis", DEFAULT_TIER
    tier = REGISTER_TIER.get(raw.lower())
    if tier is None:
        log.warning(f"feed category {raw!r} is not in REGISTER_TIER: {item.get('link')} — register defaults to Analysis")
        return raw, DEFAULT_TIER
    return raw, tier


# ── State ──

def load_state() -> dict:
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state: dict) -> None:
    try:
        with open(STATE_FILE, "w") as f:
            json.dump(state, f, indent=2)
    except Exception as e:
        log.error(f"State write failed: {e}")


def write_heartbeat(status: str, detail: str = "", path: str | None = None) -> None:
    try:
        with open(path or HEARTBEAT_FILE, "w") as f:
            json.dump({"timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                       "status": status, "detail": detail}, f)
    except Exception:
        pass


# ── Telegram ──

def send_telegram(message: str, *, channel: str = notify.WORKLOG, art: str) -> bool:
    # Through app/notify.py, so every message passes the gate and the throttle
    # and leaves a line in telegram-sent.jsonl. Until 2026-10-15 this posted to
    # the bot API itself, and the "Evergreen blockiert" messages of four runs
    # left no record that they had gone out.
    return notify.send_telegram(message[:4000], channel=channel, parse_mode="HTML", art=art)


# ── Feed ──

def fetch_feed() -> list[dict]:
    """Parse the blog RSS into dicts, newest first as the feed lists them."""
    try:
        r = httpx.get(FEED_URL, timeout=20, follow_redirects=True)
        if r.status_code != 200:
            log.warning(f"Feed HTTP {r.status_code}")
            return []
        root = ET.fromstring(r.content)
    except Exception as e:
        log.error(f"Feed fetch/parse failed: {e}")
        return []

    items = []
    for it in root.iter("item"):
        def txt(tag: str) -> str:
            el = it.find(tag)
            return (el.text or "").strip() if el is not None else ""
        link = txt("link")
        items.append({
            "guid": txt("guid") or link,
            "title": txt("title"),
            "link": link,
            "description": txt("description"),
            "category": txt("category"),
            "pub_date": txt("pubDate"),
        })
    return [i for i in items if i["link"]]


def fetch_article_text(url: str, limit: int = 6000) -> str:
    """Rough plain text of the post, to give the drafter the real argument."""
    try:
        r = httpx.get(url, timeout=20, follow_redirects=True)
        if r.status_code != 200:
            return ""
        body = r.text
    except Exception as e:
        log.warning(f"Article fetch failed for {url}: {e}")
        return ""
    body = re.sub(r"(?is)<(script|style|nav|header|footer)[^>]*>.*?</\1>", " ", body)
    main = re.search(r"(?is)<(article|main)[^>]*>(.*?)</\1>", body)
    if main:
        body = main.group(2)
    body = re.sub(r"(?s)<[^>]+>", " ", body)
    body = html.unescape(body)
    return re.sub(r"\s+", " ", body).strip()[:limit]


# ── Drafting ──

def load_anthropic_key() -> str:
    key = os.getenv("ANTHROPIC_API_KEY", "")
    if not key:
        try:
            with open(os.path.expanduser("~/.anthropic_key")) as f:
                key = f.read().strip()
        except Exception:
            pass
    return key


def _system_prompt() -> str:
    docs = voice_gate.load_voice_docs()
    return (
        "You draft social copy for @moltrust in Lars Kroehl's voice.\n\n"
        "Two documents govern the writing. They are the single source of truth and "
        "they are reproduced below in full. The negative list wins over the positive "
        "model wherever they collide.\n\n"
        "=== anti-KI-Sprech.md (negative list — what must not appear) ===\n"
        f"{docs['anti_ki_sprech']}\n\n"
        "=== my-voice-en.md (positive model — how LKK builds) ===\n"
        f"{docs['my_voice_en']}\n"
    )


def _thread_instructions(item: dict, tier: str) -> str:
    return (
        f"Blog post just published:\n"
        f"Title: {item['title']}\n"
        f"Register (from the feed's own category): {register_of(item)[0]}\n"
        f"Sarcasm tier for this register (my-voice-en §0): {tier}\n"
        f"URL: {item['link']}\n"
        f"Standfirst: {item['description']}\n\n"
        f"Article text:\n{item.get('article_text', '')}\n\n"
        "Write an X thread that makes someone read the post.\n\n"
        "Hard rules:\n"
        f"- Between {THREAD_MIN} and {THREAD_MAX} tweets.\n"
        "- Each tweet at most 275 characters, counted including spaces.\n"
        "- Tweet 1 is the hook and carries NO link and NO URL of any kind. It opens "
        "on the concrete fact or scene from the post, never on MolTrust, never on "
        "'We' or 'Our'.\n"
        "- The last tweet carries the URL, exactly once, and it is the only URL in "
        "the whole thread.\n"
        "- At least one concrete number from the article appears somewhere.\n"
        "- No hashtags. No emoji. No 'thread 🧵'. No numbering like 1/5.\n"
        "- Do not build sentences as contrast pairs ('not X but Y', 'it's not X — "
        "it's Y', 'rather than X, Y'). State things directly.\n\n"
        "Then write a LinkedIn company-page post about the same article: same "
        "voice, plain paragraphs, the URL on its own line at the end, no "
        "hashtags.\n"
        f"{linkedin_rules.drafter_rules()}\n"
        "Return strict JSON and nothing else:\n"
        '{"thread": ["tweet 1", "tweet 2", ...], "linkedin": "post text"}'
    )


def draft(item: dict) -> dict | None:
    """Ask Claude for {'thread': [...], 'linkedin': str}. None when unusable."""
    key = load_anthropic_key()
    if not key:
        log.error("No Anthropic API key available")
        return None
    _, tier = register_of(item)
    client = anthropic.Anthropic(api_key=key)
    try:
        # The voice profiles run to ~25k tokens and are identical on every run,
        # so they are cached; the article text sits after them and varies.
        with client.messages.stream(
            model=MODEL_DRAFT,
            max_tokens=8000,
            system=[{"type": "text", "text": _system_prompt(),
                     "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": _thread_instructions(item, tier)}],
        ) as stream:
            resp = stream.get_final_message()
    except anthropic.APIStatusError as e:
        log.error(f"Claude API {e.status_code}: {str(e)[:300]}")
        return None
    except anthropic.APIConnectionError as e:
        log.error(f"Claude connection failed: {e}")
        return None

    if resp.stop_reason == "refusal":
        # stop_details only exists on newer SDK builds; the server runs 0.79.0.
        details = getattr(resp, "stop_details", None)
        log.error(f"Claude refused: {getattr(details, 'category', 'unknown')}")
        return None
    if resp.stop_reason == "max_tokens":
        log.error("Draft hit max_tokens — treating as unusable")
        return None

    text = "".join(b.text for b in resp.content if b.type == "text").strip()
    try:
        start, end = text.find("{"), text.rfind("}")
        data = json.loads(text[start:end + 1])
    except Exception as e:
        log.error(f"Draft JSON unparseable: {e}")
        return None

    thread = [str(t).strip() for t in data.get("thread", []) if str(t).strip()]
    linkedin = str(data.get("linkedin", "")).strip()
    if not thread:
        log.error("Draft carried no thread")
        return None
    if not THREAD_MIN <= len(thread) <= THREAD_MAX:
        log.warning(f"Draft has {len(thread)} tweets, outside {THREAD_MIN}-{THREAD_MAX}")
    return {"thread": thread, "linkedin": linkedin}


# ── Bluesky ──

def bluesky_creds() -> tuple[str, str] | None:
    handle = os.getenv("BLUESKY_HANDLE", "")
    app_pw = os.getenv("BLUESKY_APP_PASSWORD", "")
    return (handle, app_pw) if handle and app_pw else None


def _facets(text: str) -> list[dict]:
    """Link facets, with byte offsets as the AT protocol wants them."""
    out = []
    raw = text.encode("utf-8")
    for m in re.finditer(rb"https?://[^\s]+", raw):
        url = m.group(0).rstrip(b".,;:)").decode("utf-8", "ignore")
        out.append({
            "index": {"byteStart": m.start(), "byteEnd": m.start() + len(url.encode("utf-8"))},
            "features": [{"$type": "app.bsky.richtext.facet#link", "uri": url}],
        })
    return out


def bluesky_mirror(parts: list[str]) -> list[str]:
    """Mirror the thread to Bluesky. Returns posted URIs, empty when unavailable."""
    for part in parts:
        if social_release.refusal("bluesky", part):
            return []
    creds = bluesky_creds()
    if not creds:
        log.info("Bluesky skipped: BLUESKY_HANDLE / BLUESKY_APP_PASSWORD not set")
        return []
    handle, app_pw = creds
    base = "https://bsky.social/xrpc"

    def login(identifier: str):
        return httpx.post(f"{base}/com.atproto.server.createSession",
                          json={"identifier": identifier, "password": app_pw}, timeout=20)

    try:
        s = login(handle)
        # A domain handle only works once its _atproto DNS record is in place and
        # Bluesky has checked it. Until then the account is still reachable under
        # its original <name>.bsky.social, and the mirror should post rather than
        # wait for a DNS change nobody has been asked for yet.
        if s.status_code != 200 and "." in handle and not handle.endswith(".bsky.social"):
            fallback = handle.split(".")[0] + ".bsky.social"
            log.warning(f"Bluesky login as {handle} returned {s.status_code}; "
                        f"retrying as {fallback}")
            s = login(fallback)
        if s.status_code != 200:
            log.error(f"Bluesky login {s.status_code}: {s.text[:200]}")
            return []
        sess = s.json()
        if sess.get("handle") != handle:
            log.info(f"Bluesky posting as {sess.get('handle')} "
                     f"(BLUESKY_HANDLE is {handle}, not verified yet)")
        headers = {"Authorization": f"Bearer {sess['accessJwt']}"}
        did = sess["did"]
    except Exception as e:
        log.error(f"Bluesky login failed: {e}")
        return []

    uris, root, parent = [], None, None
    for part in parts:
        text = part if len(part) <= BLUESKY_LIMIT else part[:BLUESKY_LIMIT - 1] + "…"
        record = {
            "$type": "app.bsky.feed.post",
            "text": text,
            "createdAt": datetime.datetime.now(datetime.timezone.utc)
                         .isoformat().replace("+00:00", "Z"),
            "facets": _facets(text),
        }
        if root and parent:
            record["reply"] = {"root": root, "parent": parent}
        try:
            r = httpx.post(f"{base}/com.atproto.repo.createRecord", headers=headers,
                           json={"repo": did, "collection": "app.bsky.feed.post",
                                 "record": record}, timeout=20)
        except Exception as e:
            log.error(f"Bluesky post failed: {e}")
            break
        if r.status_code != 200:
            log.error(f"Bluesky createRecord {r.status_code}: {r.text[:200]}")
            break
        ref = {"uri": r.json()["uri"], "cid": r.json()["cid"]}
        uris.append(ref["uri"])
        root = root or ref
        parent = ref
    log.info(f"Bluesky: {len(uris)}/{len(parts)} posts mirrored")
    return uris


# ── Main ──

# ── Armed or not (2026-10-08) ──
#
# Seven tweets went out from this module without anybody's approval: on
# 2026-09-30 and 2026-10-01, both times from a run outside the cron. The rule
# is that external posts go through Lars. So posting to X or Bluesky needs
# SYNDICATE_ARMED=1 in the cron line that starts the run. Without it the thread
# is delivered as a draft to Telegram, nothing is posted, and the run ends with
# exit 0. The variable must not come from ~/.moltrust_secrets, which every cron
# line sources: a switch in a shared file arms every caller at once.

ARMED_VAR = "SYNDICATE_ARMED"
SECRETS_FILE = os.path.expanduser("~/.moltrust_secrets")


def armed() -> tuple[bool, str]:
    """(armed, reason). Armed only with the variable set to 1 by the caller.

    Since 26.12.2026 (ops SOCIAL-FREIGABE-1226) no cron line arms a post by
    itself: the draft goes to Telegram and nothing to X or Bluesky.
    """
    off = social_release.automatic_off()
    if off:
        return False, off
    try:
        with open(SECRETS_FILE) as f:
            if re.search(rf"^\s*(?:export\s+)?{ARMED_VAR}\s*=", f.read(), re.M):
                return False, (f"{ARMED_VAR} steht in {SECRETS_FILE} — dort zählt er "
                               f"nicht, er gehört in die Cron-Zeile")
    except OSError:
        pass
    if os.environ.get(ARMED_VAR, "") == "1":
        return True, f"{ARMED_VAR}=1"
    return False, f"{ARMED_VAR} nicht gesetzt"


def hold_unarmed(kind: str, item: dict, parts: list[str], linkedin: str,
                 reason: str) -> None:
    """Hand the draft to Telegram instead of posting it. No X, no Bluesky."""
    log.info(f"NOT POSTED ({kind}): {reason} — draft to Telegram, nothing sent to X or Bluesky")
    body = "\n\n".join(f"[{i}/{len(parts)}] {p}" for i, p in enumerate(parts, 1))
    msg = (f"\U0001f4dd <b>Syndicate-Entwurf ({kind}), nicht gepostet</b>\n"
           f"{html.escape(item['title'])}\n{item['link']}\n"
           f"Grund: {html.escape(reason)}\n\n<pre>{html.escape(body[:2500])}</pre>")
    if linkedin:
        # ops CN2: a LinkedIn text that breaks rule 1 or 5 does not reach Lars,
        # on this path either. The X draft still goes; the reason is counted.
        cn2 = linkedin_rules.cn2_problems(linkedin)
        if cn2:
            linkedin_rules.record_refusal(cn2, "unarmed", linkedin_key(item))
            log.warning("LinkedIn draft refused (CN2): " + "; ".join(cn2))
            msg += ("\n\n<b>LinkedIn</b>: zurückgehalten, "
                    + html.escape(" · ".join(linkedin_rules.rules_of(cn2))))
        else:
            msg += f"\n\n<b>LinkedIn</b>\n<pre>{html.escape(linkedin[:1500])}</pre>"
    send_telegram(msg, channel=notify.STATS, art="social-entwurf")


# ── Guards before any post (2026-10-08) ──
#
# Armed is necessary and not sufficient. Before a thread leaves, four things
# have to hold, and any one of them failing stops the run with exit 1 and a
# message that says which:
#
#   * the post is fresh: on the new-post path only feed items published in the
#     last 48 hours may go out. Anything older is the archive, even when it is
#     missing from `seen` — that is the shape of a lost state file or a feed
#     backfill, and either would otherwise fire threads at old posts;
#   * at most 2 posts in one run and 4 in one UTC day, counted in a file of
#     their own, so a damaged state file cannot reset the count;
#   * the state file exists and has not shrunk since the last run. A smaller
#     state is a fault, not a fresh start;
#   * the X breaker is open. x_post already books every write against the
#     meter; when the breaker has closed the day, syndication waits too.

FRESH_HOURS = 48
MAX_POSTS_PER_RUN = 2
MAX_POSTS_PER_DAY = 4
COUNTER_FILE = os.path.join(DATA_DIR, "syndicate_counter.json")
_RUN_POSTS = 0


class Halt(Exception):
    """A guard refused. The message is the reason."""


def load_counter() -> dict:
    try:
        with open(COUNTER_FILE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except Exception as e:
        # An unreadable counter cannot prove the day is under its cap.
        raise Halt(f"{COUNTER_FILE} nicht lesbar: {type(e).__name__}: {e}")


def save_counter(c: dict) -> None:
    tmp = COUNTER_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(c, f, indent=2, sort_keys=True)
    os.replace(tmp, COUNTER_FILE)


def is_fresh(item: dict, now: datetime.datetime) -> bool:
    """Published within FRESH_HOURS. An unreadable date is not fresh."""
    from email.utils import parsedate_to_datetime
    try:
        pub = parsedate_to_datetime(item.get("pub_date") or "")
    except (TypeError, ValueError):
        return False
    if pub is None:
        return False
    if pub.tzinfo is None:
        pub = pub.replace(tzinfo=datetime.timezone.utc)
    return datetime.timedelta(0) <= now - pub <= datetime.timedelta(hours=FRESH_HOURS) \
        or pub > now  # a post dated slightly ahead of the server clock is fresh


def state_guard(state: dict) -> None:
    if not os.path.exists(STATE_FILE):
        raise Halt(f"{STATE_FILE} fehlt — ein fehlender State ist ein Fehler, kein Neuanfang")
    n = len(state.get("seen", []))
    last = int(load_counter().get("last_seen_count", 0))
    if n < last:
        raise Halt(f"{STATE_FILE} ist geschrumpft: {n} Einträge in seen, "
                   f"beim letzten Lauf {last}")


def remember_state_size(state: dict) -> None:
    c = load_counter()
    c["last_seen_count"] = max(int(c.get("last_seen_count", 0)), len(state.get("seen", [])))
    save_counter(c)


def post_guard(now: datetime.datetime | None = None) -> None:
    """Raise Halt unless one more post fits the run cap, the day cap and the breaker."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if _RUN_POSTS >= MAX_POSTS_PER_RUN:
        raise Halt(f"{_RUN_POSTS} Posts in diesem Lauf, höchstens {MAX_POSTS_PER_RUN}")
    c = load_counter()
    day = now.strftime("%Y-%m-%d")
    today = int(c.get("days", {}).get(day, 0))
    if today >= MAX_POSTS_PER_DAY:
        raise Halt(f"{today} Posts am {day} (UTC), höchstens {MAX_POSTS_PER_DAY}")
    paused = x_meter.reads_paused(now)
    if paused:
        raise Halt(f"X-Breaker zu: {paused}")


def note_post(now: datetime.datetime | None = None) -> None:
    global _RUN_POSTS
    now = now or datetime.datetime.now(datetime.timezone.utc)
    _RUN_POSTS += 1
    c = load_counter()
    days = c.setdefault("days", {})
    day = now.strftime("%Y-%m-%d")
    days[day] = int(days.get(day, 0)) + 1
    for k in sorted(days)[:-14]:
        days.pop(k, None)
    save_counter(c)


def halt(reason: str) -> int:
    log.error(f"HALT: {reason} — nothing posted")
    write_heartbeat("halted", reason[:200])
    send_telegram(f"\U0001f6d1 <b>Syndicate angehalten</b>\n{html.escape(reason)}\n"
                  f"Nichts gepostet.", channel=notify.ALERTS, art="pipeline-fehler")
    return 1


# ── Evergreen ──
#
# The feed carries posts nobody has seen. Syndication only ever fired on
# publication, so a post written in March was announced once and never again.
# Evergreen picks one that has never been syndicated — or not for three months
# — and gives it a teaser.
#
# The shape is the digest's, and for the same reason (CLAUDE.md, "kein
# Füller-Zweittweet"): a hook that carries no link, because X throttles a post
# with an outbound URL and the URL costs 42 of the 280 characters that decide
# whether the timeline shows it at all, and the link as a reply underneath.

REGISTER_FILE = os.path.join(DATA_DIR, "syndicated.json")
EVERGREEN_COOLDOWN_DAYS = 90
HOOK_MAX = 275
# Its own file. Both modes wrote HEARTBEAT_FILE, so the half-hourly run at
# 09:30 overwrote the evergreen run's "error" with "ok, no new posts".
EVERGREEN_HEARTBEAT_FILE = os.path.join(DATA_DIR, "syndicate_evergreen_heartbeat.json")

# ── a post the gate blocks does not hold up the path (2026-10-15) ──
#
# From 2026-10-06 to 2026-10-15 every scheduled run drafted the same post,
# kernel-level-agent-enforcement, first in config/evergreen_priority.json,
# and every hook failed g2f for the same reason. A blocked post stayed due,
# so the next run drafted it again, and the path posted nothing for four runs.
#
# Now a block is counted on the post, and the run moves on to the next due
# post: at most EVERGREEN_DRAFTS_PER_RUN drafts, so one blocked post costs one
# extra draft and not a walk through the whole archive. A draft that passes
# clears the count.
#
# After EVERGREEN_MAX_BLOCKS blocks in a row the post is deferred, not dropped
# (ops EG3, 2026-10-27): it goes to the end of the order and the run reports it
# once as a proposal. Until then the third block took the post out of the
# queue, and on 2026-10-27 that is how the kernel post left it. Taking a post
# out is a decision, and the register field `evergreen_removed` is where a
# person records it; nothing here writes that field.
EVERGREEN_MAX_BLOCKS = 3
EVERGREEN_DRAFTS_PER_RUN = 2
BLOCKED = 2      # post_evergreen: the gate refused the draft, nothing was posted
NO_FIGURE = 3    # post_evergreen: the article carries no figure, nothing was drafted


def load_register() -> dict:
    try:
        with open(REGISTER_FILE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except Exception as e:
        log.error(f"Cannot read {REGISTER_FILE}: {e}")
        return {}


def save_register(reg: dict) -> None:
    try:
        os.makedirs(os.path.dirname(REGISTER_FILE), exist_ok=True)
        with open(REGISTER_FILE, "w") as f:
            json.dump(reg, f, indent=2, sort_keys=True)
        os.chmod(REGISTER_FILE, 0o640)
    except Exception as e:
        log.error(f"Cannot write {REGISTER_FILE}: {e}")


def _posted_recently(entry: dict, now: datetime.datetime) -> bool:
    try:
        last = datetime.datetime.fromisoformat(
            (entry.get("last") or "").replace("Z", "+00:00"))
    except ValueError:
        return False
    if not last.tzinfo:
        last = last.replace(tzinfo=datetime.timezone.utc)
    return (now - last).days < EVERGREEN_COOLDOWN_DAYS


def blocks_in_a_row(entry: dict) -> int:
    try:
        return int((entry.get("evergreen_blocked") or {}).get("in_a_row", 0))
    except (TypeError, ValueError):
        return 0


def gate_reasons(report: str) -> str:
    """The failing rules from check_teaser's report, each with the scan it came from."""
    scan, out = "thread", []
    for line in report.splitlines():
        if line.startswith("--- hook"):
            scan = "hook"
        elif line.strip().startswith("! "):
            out.append(f"{scan}: {line.strip()[2:]}")
    return "; ".join(out) or "gate blocked, no rule named in the report"


def note_block(item: dict, reg: dict, reason: str) -> int:
    """Count a block on the post, log it with its reason, and say when it drops out."""
    entry = reg.setdefault(item["link"], {})
    n = blocks_in_a_row(entry) + 1
    entry["evergreen_blocked"] = {
        "in_a_row": n, "reason": reason[:500],
        "last": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    entry.setdefault("title", item["title"])
    save_register(reg)
    log.warning(f"GATE BLOCKED ({n}/{EVERGREEN_MAX_BLOCKS} in a row): "
                f"{item['title']} — {reason}")
    # Once, at the crossing. A deferred post that is drafted and blocked again
    # later counts on, but the proposal is already with Lars.
    if n == EVERGREEN_MAX_BLOCKS:
        log.warning(f"DEFERRED to the end of the evergreen queue after {n} blocks "
                    f"in a row: {item['title']} ({item['link']})")
        send_telegram(
            f"⏸ <b>Evergreen: zurückgestellt</b>\n"
            f"{html.escape(item['title'])}\n{item['link']}\n\n"
            f"{n} Ablehnungen in Folge, zuletzt:\n<pre>{html.escape(reason[:800])}</pre>\n"
            f"Der Beitrag bleibt in der Liste und kommt nach allen anderen fälligen "
            f"wieder dran. Vorschlag: aus der Liste nehmen. Das entscheidest du; "
            f"die Automatik nimmt ihn nicht heraus.",
            channel=notify.STATS, art="inhalt-entscheidung")
    return n


def deferred(entry: dict) -> bool:
    return blocks_in_a_row(entry) >= EVERGREEN_MAX_BLOCKS


# ── the figure for the hook comes from the article (ops EG2, 2026-10-27) ──
#
# g2f wants a digit in the hook and g2g wants every figure carried by the
# article. The drafter was told both and still wrote a hook without a number
# three times for the kernel post. Now the run reads the figures out of the
# article first and names them in the instruction; a post without one is not
# drafted at all and goes to Lars once, for a hook by hand.
#
# A figure stands on its own: "386", "1,184", "71%", "Gap 1". Digits inside a
# name ("Ed25519", "L2", "CVE-2026-25253") are not a figure, and neither is a
# bare year: "RSAC 2026" dates a claim and grounds nothing.
_FIGURE_RE = re.compile(r"(?<![\w.,/-])\d+(?:[.,]\d+)*%?(?![\w/-])")
# The page around the article, not the article: the byline date, the reading
# time, and CSS that the text extraction lets through ("padding:40px 0;"). On
# the kernel post these gave 4, 5 and 0 (2026-10-27).
_FIGURE_NOISE = [
    re.compile(r"\b(?:January|February|March|April|May|June|July|August|September"
               r"|October|November|December)\s+\d{1,2},\s+\d{4}"),
    re.compile(r"\b\d+\s+min read\b", re.I),
    re.compile(r"[\w-]+:[^;\"<>]*;"),
]


def article_figures(text: str) -> list[str]:
    """The figures in the article, as written, first occurrence first."""
    text = text or ""
    for pat in _FIGURE_NOISE:
        text = pat.sub(" ", text)
    out = []
    for m in _FIGURE_RE.finditer(text):
        f = m.group(0)
        if re.fullmatch(r"(19|20)\d\d", f):
            continue
        if f not in out:
            out.append(f)
    return out


def carries_figure(text: str, figures: list[str]) -> bool:
    return any(re.search(rf"(?<![\w.,]){re.escape(f)}(?![\w]|[.,]\d)", text)
               for f in figures)


def note_no_figure(item: dict, reg: dict) -> None:
    """Report a post without a figure once; the post stays in the list."""
    entry = reg.setdefault(item["link"], {})
    entry.setdefault("title", item["title"])
    log.warning(f"No figure in the article, no hook drafted: "
                f"{item['title']} ({item['link']})")
    if entry.get("evergreen_manual"):
        return
    entry["evergreen_manual"] = {
        "since": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "reason": "no figure in the article text"}
    save_register(reg)
    send_telegram(
        f"✍️ <b>Evergreen: Aufhänger von Hand</b>\n"
        f"{html.escape(item['title'])}\n{item['link']}\n\n"
        f"Im Text des Beitrags steht keine Zahl, die einen Aufhänger tragen "
        f"kann. Der Generator schreibt deshalb keinen. Der Beitrag bleibt in "
        f"der Liste; diese Meldung kommt einmal.",
        channel=notify.STATS, art="inhalt-entscheidung")


def clear_no_figure(item: dict, reg: dict) -> None:
    entry = reg.get(item["link"])
    if entry and entry.pop("evergreen_manual", None) is not None:
        save_register(reg)


# ── a closing fragment is struck, not rewritten (ops EG4, 2026-10-27) ──
#
# The 2026-10-27 link post ended "… blockchain anchor. With code." and the gate
# refused it under g1x_fragment_coda. The fragment carried nothing; without it
# the post passed. HD1 fixed the same shape in the digest template, and here
# the instruction says it too. What the model still writes is struck on the
# gate's own finding and scanned once more, the gate unchanged.
_CODA_RE = re.compile(r"g1x_fragment_coda .*? — tweet (\d+) coda: "
                      r"short coda with no finite verb: “(.+?)”")


def strike_codas(parts: list[str], report: str) -> list[str] | None:
    """Parts without the codas the gate named, or None if there is nothing to strike."""
    out, struck, section = list(parts), False, "thread"
    for line in report.splitlines():
        if line.startswith("--- hook"):
            section = "hook"
        m = _CODA_RE.search(line)
        if not m:
            continue
        i = 0 if section == "hook" else int(m.group(1)) - 1
        coda = m.group(2)
        if not 0 <= i < len(out) or coda not in out[i]:
            continue
        rest = out[i].replace(coda, "", 1)
        rest = re.sub(r"[ \t]+\n", "\n", re.sub(r"[ \t]{2,}", " ", rest)).strip()
        if not re.sub(r"https?://\S+", "", rest).strip():
            continue                 # the coda was all there was; nothing to keep
        out[i], struck = rest, True
    return out if struck else None


def clear_blocks(item: dict, reg: dict) -> None:
    """A draft that passed the gate ends the run of blocks."""
    entry = reg.get(item["link"])
    if entry and entry.pop("evergreen_blocked", None) is not None:
        save_register(reg)


PRIORITY_FILE = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "config", "evergreen_priority.json")


# A LinkedIn draft handed to Telegram and nowhere else is a post whose numbers
# nobody can ask for later: there is no API, so this line is the only record
# that it went out at all. scripts/linkedin_metrics.py reads it to know what is
# outstanding, and an outstanding post stays `pending` rather than becoming a
# zero.
LINKEDIN_DRAFTS = os.path.join(DATA_DIR, "linkedin_drafts.jsonl")


# ── the LinkedIn handover, with a button ──
#
# The draft goes out with two buttons and nothing posts without one being
# pressed. It is Lars's personal profile and his voice: there is no schedule
# here, no retry that posts, and no path from a cron to the write.
#
# Gates 1 and 2 run first and block, as they do for X. A draft that fails is
# still delivered — so it can be read and judged — but without a Posten button,
# because the button is what makes a bad draft postable with one tap.

LINKEDIN_MAX_CHARS = 2800     # LinkedIn's own limit is 3000; leave headroom


def linkedin_key(item: dict) -> str:
    """A short id for the callback. Telegram caps callback_data at 64 bytes."""
    return hashlib.sha256(
        (item.get("link") or item.get("title") or "").encode()).hexdigest()[:16]


def no_source_state_path() -> str:
    """CO5 state, through app.paths so MOLTRUST_ROOT redirects it."""
    from app import paths
    return paths.data("linkedin_no_source.json")


def note_no_source(item: dict, problem: str,
                   today: datetime.date | None = None) -> bool:
    """CO5: once a day, tell Lars no LinkedIn draft was built, and why.

    Returns True when the message went out. A second refusal on the same day
    stays in the log only.
    """
    today = today or datetime.datetime.now(datetime.timezone.utc).date()
    try:
        with open(no_source_state_path()) as f:
            last = json.load(f).get("date")
    except (OSError, json.JSONDecodeError):
        last = None
    if last == today.isoformat():
        log.info(f"LinkedIn: no fresh source ({problem}), already reported today")
        return False
    sent = notify.send_telegram_message(
        "Kein LinkedIn-Entwurf: keine Quelle aus den letzten "
        f"{linkedin_rules.SOURCE_MAX_DAYS} Tagen.\n"
        f"Zuletzt geprüft: {item.get('title') or item.get('link') or '?'} ({problem}).",
        channel=notify.STATS, art="linkedin-keine-quelle")
    if sent:
        from app import paths
        with open(paths.ensure(no_source_state_path()), "w") as f:
            json.dump({"date": today.isoformat(), "problem": problem}, f)
    return bool(sent)


def deliver_linkedin(item: dict, text: str, extra: str = "") -> bool:
    """Gate the share, park it, and send it with the two buttons."""
    from agents import linkedin_post
    # CO4/CO8: a draft on a source older than seven days, or without a date,
    # is refused before anything else and never shown (Lars 08./09.11.2026).
    problem = linkedin_rules.source_problem(item)
    if problem:
        log.warning(f"LinkedIn draft refused: {problem} ({item.get('link')})")
        note_no_source(item, problem)
        return False
    # ops CN2 rules 1 and 5: refused, not shown, counted per rule for the
    # watch message (Lars 03.11.2026).
    cn2 = linkedin_rules.cn2_problems(text)
    if cn2:
        linkedin_rules.record_refusal(cn2, "deliver", linkedin_key(item))
        log.warning("LinkedIn draft refused (CN2): " + "; ".join(cn2))
        return False
    when = linkedin_rules.source_date(item)
    item = {**item, "source_date": when.isoformat()}
    # g2g needs the article as its source (2026-10-08): without it every figure
    # in the draft fails, and the 05:01 draft of 2026-10-08 was blocked for
    # exactly that.
    source = item.get("article_text") or fetch_article_text(item["link"])
    scan = voice_gate.scan([text], source_text=source or None, mode="post",
                           max_chars=LINKEDIN_MAX_CHARS)
    # CO7/CO9: the LinkedIn rules block like a voice-gate finding.
    rule_problems = linkedin_rules.text_problems(text)
    ok = not scan["violations"] and not rule_problems
    key = linkedin_key(item)
    report = voice_gate.format_report(scan)
    if rule_problems:
        report += "\n" + "\n".join(rule_problems)
    quelle = (f"Quelle: {html.escape(item.get('link') or '')} · "
              f"{when.date().isoformat()}")
    head = ("\U0001f4dd <b>LinkedIn-Entwurf</b>" if ok
            else "⚠️ <b>LinkedIn-Entwurf — Gate blockiert</b>")
    # ops CN4: the message names the fixed image the share will carry (CN3).
    # Right under the head, so it stays inside the first 80 characters that
    # ~/selftest/telegram-sent.jsonl keeps of every send.
    bild = f"Bild: {linkedin_post.image_for(item)}"
    body = (f"{head}\n{bild}\n{html.escape(item.get('title') or '')}\n{quelle}\n\n"
            f"<pre>{html.escape(text[:2500])}</pre>\n\n"
            f"{html.escape(report)}" + (f"\n{extra}" if extra else ""))
    if not ok:
        # Delivered without a Posten button. A blocked draft that still carries
        # the button is a blocked draft one tap from being posted.
        send_telegram(body, channel=notify.STATS, art="entwurf-blockiert")
        log.warning("LinkedIn draft blocked: "
                    + "; ".join(list(scan["violations"]) + rule_problems))
        return False
    linkedin_post.remember(key, text, item)
    keyboard = {"inline_keyboard": [[
        {"text": "\u2705 Posten", "callback_data": f"li|post|{key}"},
        {"text": "\U0001f5d1 Verwerfen", "callback_data": f"li|drop|{key}"},
    ]]}
    # ops NOTIFY-4 criterion 4: at most four lines; the gate report and any
    # extra go to the filing with the full message.
    from app import ablage
    ablage.ablegen("linkedin-entwurf", notify.STATS, body, vermerk="Volltext")
    kurz = (f"{head}\n{bild}\n{html.escape(item.get('title') or '')}\n{quelle}\n"
            f"<pre>{html.escape(text[:2500])}</pre>\n"
            "Voice-Gate bestanden. Posten oder verwerfen über die Knöpfe darunter.")
    sent = notify.send_telegram_message(kurz, channel=notify.STATS,
                                        parse_mode="HTML",
                                        reply_markup=keyboard, art="linkedin-entwurf")
    # ops CN1-LI: a reply to this message is feedback on this draft, matched
    # by the message id kept here.
    if sent:
        linkedin_post.note_message(key, sent, notify.chat_id_for(notify.STATS))
    log.info(f"LinkedIn draft offered, key {key}, buttons {'ok' if sent else 'FAILED'}")
    return bool(sent)


# ── A new LinkedIn version after Lars's reply (ops CN1-LI) ──

LINKEDIN_REVISE = (
    "Blog post the LinkedIn draft is about:\n"
    "Title: {title}\nURL: {url}\n\nArticle text:\n{article}\n\n"
    "Your previous LinkedIn draft:\n{previous}\n\n"
    "Lars answered it with this feedback:\n{feedback}\n\n"
    "Write a new version of the LinkedIn company-page post that follows the "
    "feedback: same voice, plain paragraphs, the URL on its own line at the "
    "end, no hashtags.\n{rules}\nReturn strict JSON and nothing else:\n"
    '{{"linkedin": "post text", "change": "one line in German, at most 120 '
    'characters, naming what you changed, concrete, no filler"}}'
)


def redraft_linkedin(entry: dict, feedback: str) -> tuple[str, str] | None:
    """(new text, change line) for a parked LinkedIn draft, or None."""
    key = load_anthropic_key()
    if not key:
        log.error("No Anthropic API key available")
        return None
    url = entry.get("source") or ""
    article = fetch_article_text(url) if url else ""
    user = LINKEDIN_REVISE.format(title=entry.get("title") or "", url=url,
                                  article=article, previous=entry.get("text") or "",
                                  feedback=feedback,
                                  rules=linkedin_rules.drafter_rules())
    client = anthropic.Anthropic(api_key=key)
    try:
        with client.messages.stream(
            model=MODEL_DRAFT, max_tokens=4000,
            system=[{"type": "text", "text": _system_prompt(),
                     "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
        ) as stream:
            resp = stream.get_final_message()
    except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
        log.error(f"LinkedIn redraft failed: {type(e).__name__}: {str(e)[:300]}")
        return None
    if resp.stop_reason in ("refusal", "max_tokens"):
        log.error(f"LinkedIn redraft unusable: {resp.stop_reason}")
        return None
    raw = "".join(b.text for b in resp.content if b.type == "text").strip()
    try:
        data = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
    except Exception as e:
        log.error(f"LinkedIn redraft JSON unparseable: {e}")
        return None
    text = str(data.get("linkedin") or "").strip()
    change = " ".join(str(data.get("change") or "").split())[:160]
    return (text, change) if text else None


def record_linkedin_draft(item: dict, mode: str) -> None:
    """Best-effort: a failed note must never cost a draft that went out."""
    try:
        with open(LINKEDIN_DRAFTS, "a") as f:
            f.write(json.dumps({
                "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "mode": mode,
                "title": item.get("title"),
                "topic": item.get("category") or item.get("title"),
                "source": item.get("link"),
            }, sort_keys=True) + "\n")
        os.chmod(LINKEDIN_DRAFTS, 0o640)
    except Exception as e:
        log.warning(f"LinkedIn draft not recorded: {type(e).__name__}: {e}")


def evergreen_priority() -> list[str]:
    """Links to run before the oldest-first walk, in order.

    Oldest first is the right default and became the wrong one on 2026-10-03,
    when the feed backfill added 28 posts in a single commit: the three oldest
    are then the first three out, and age is not strength. The file says which
    go first and why; anything not named in it keeps the old order.
    """
    try:
        with open(PRIORITY_FILE) as f:
            d = json.load(f)
    except FileNotFoundError:
        return []
    except (OSError, json.JSONDecodeError) as e:
        # A priority file that does not parse must not silently restore
        # oldest-first - the order was a decision, and losing it quietly is how
        # the weakest post of the set goes out first.
        log.error(f"{PRIORITY_FILE} unreadable: {type(e).__name__}: {e}")
        return []
    return [u.rstrip("/") for u in (d.get("first") or []) + (d.get("then") or [])]


def evergreen_candidates(items: list[dict], reg: dict,
                         now: datetime.datetime) -> list[dict]:
    """Feed entries that may be posted today: priority first, then oldest.

    Oldest first for the rest, on purpose: the point is to reach the posts the
    timeline never saw, not to circle the three most recent ones. A deferred
    post comes after every other due post; only a person's `evergreen_removed`
    takes one out.
    """
    out = [i for i in items if not _posted_recently(reg.get(i["link"], {}), now)
           and not reg.get(i["link"], {}).get("evergreen_removed")]
    # The feed is newest first, so reversing it is oldest first. pub_date is
    # RFC 822 and does not sort as a string; position in the feed does.
    out = list(reversed(out))
    rank = {link: n for n, link in enumerate(evergreen_priority())}
    # A stable sort keeps the oldest-first order inside each group, so the
    # unnamed posts come out exactly as they would have without this file.
    return sorted(out, key=lambda i: (deferred(reg.get(i["link"], {})),
                                      rank.get(i["link"].rstrip("/"), len(rank))))


def _teaser_instructions(item: dict) -> str:
    return (
        f"Blog post from the archive:\n"
        f"Title: {item['title']}\n"
        f"Register: {register_of(item)[0]}\n"
        f"URL: {item['link']}\n"
        f"Standfirst: {item['description']}\n\n"
        f"Article text:\n{item.get('article_text', '')}\n\n"
        "Write a two-part teaser that makes someone open the post.\n\n"
        "Hard rules:\n"
        f"- The hook is one post, at most {HOOK_MAX} characters, and carries NO "
        "link and NO URL of any kind. It opens on a concrete fact or scene from "
        "the article, never on MolTrust, never on 'We' or 'Our'.\n"
        "- The hook carries at least one of these figures from the article, "
        f"exactly as written there: {', '.join(item.get('figures') or [])}. "
        "Do not invent a figure and do not round one.\n"
        "- Every sentence has a finite verb. No part ends on a short tag without "
        "one, such as 'With code.' or 'All three in the image.': end on the "
        "sentence that carries the content.\n"
        f"- The second part is the link post, at most {HOOK_MAX} characters "
        "INCLUDING the URL, which is about 60 of them. It says what the reader "
        "gets and carries the URL exactly once. It is the only URL anywhere.\n"
        "- Nothing announces that this is old. No 'revisiting', no 'from the "
        "archive', no 'still relevant'.\n"
        "- No hashtags. No emoji. No numbering.\n"
        "- Do not build sentences as contrast pairs ('not X but Y'). State "
        "things directly.\n\n"
        "Then write a LinkedIn company-page post about the same article: "
        "same voice, plain paragraphs, the URL on its own line at the end, no "
        "hashtags.\n"
        f"{linkedin_rules.drafter_rules()}\n"
        "Return strict JSON and nothing else:\n"
        '{"hook": "the hook post", "link_post": "the reply carrying the URL", '
        '"linkedin": "post text"}'
    )


def draft_teaser(item: dict) -> dict | None:
    """{"parts": [hook, link post], "linkedin": str} or None."""
    key = load_anthropic_key()
    if not key:
        log.error("ANTHROPIC_API_KEY not available")
        return None
    try:
        r = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                     "content-type": "application/json"},
            # 8000, the same as the thread drafter. At 1500 every output token
            # went to thinking and the text block never arrived: stop_reason
            # max_tokens, content [{"type": "thinking", "text": ""}]. The first
            # evergreen post got through because its thinking happened to fit.
            json={"model": MODEL_DRAFT, "max_tokens": 8000,
                  "system": _system_prompt(),
                  "messages": [{"role": "user",
                                "content": _teaser_instructions(item)}]},
            timeout=120)
    except Exception as e:
        log.error(f"draft request failed: {type(e).__name__}: {e}")
        return None
    if r.status_code != 200:
        log.error(f"anthropic {r.status_code}: {r.text[:300]}")
        return None
    body = r.json()
    if body.get("stop_reason") == "max_tokens":
        log.error("Teaser hit max_tokens — treating as unusable")
        return None
    text = "".join(b.get("text", "") for b in body.get("content", [])
                   if b.get("type") != "thinking")
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        log.error(f"no JSON in the draft: {text[:200]}")
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError as e:
        log.error(f"draft JSON unparseable: {e}")
        return None
    hook = str(data.get("hook", "")).strip()
    link_post = str(data.get("link_post", "")).strip()
    if not hook or not link_post:
        return None
    return {"parts": [hook, link_post],
            "linkedin": str(data.get("linkedin", "")).strip()}


def check_teaser(parts: list[str], item: dict) -> tuple[bool, str]:
    """Both gates, and rule (h) against the blog post itself.

    Two scans, because the rules are written for two shapes. The thread scan
    checks the pair — one link, in the last part, every figure carried by the
    article. The reply scan checks the hook on its own, which is the part that
    makes the claims and the only mode in which rule (h) runs at all.
    """
    article = item.get("article_text", "")
    thread = voice_gate.scan(parts, source_text=article, mode="thread")
    hook = voice_gate.scan([parts[0]], source_text=article, mode="reply",
                           sources={item["link"]: article})
    report = (voice_gate.format_report(thread) + "\n\n--- hook, rule (h) ---\n"
              + voice_gate.format_report(hook))
    return bool(thread["ok"] and hook["ok"]), report


def process_item(item: dict, state: dict, dry_run: bool = False) -> bool:
    """Draft, scan, post. Returns True when the item is done with (posted or given up)."""
    guid = item["guid"]
    record = state.setdefault("items", {}).setdefault(guid, {"attempts": 0})
    record["attempts"] = record.get("attempts", 0) + 1
    record["title"] = item["title"]
    record["link"] = item["link"]

    log.info(f"New post: {item['title']} [{item['category']}] (attempt {record['attempts']})")
    item["article_text"] = fetch_article_text(item["link"])

    drafted = draft(item)
    if not drafted:
        if record["attempts"] >= MAX_DRAFT_ATTEMPTS:
            record["status"] = "draft_failed"
            send_telegram(f"⚠️ <b>Syndicate</b>\nDrafting failed "
                          f"{MAX_DRAFT_ATTEMPTS}x, giving up:\n{item['title']}\n{item['link']}", art="pipeline-fehler")
            return True
        return False

    parts = drafted["thread"]
    scan = voice_gate.scan(parts, source_text=item.get("article_text", ""), mode="thread")
    log.info(voice_gate.format_report(scan))
    body = "\n\n".join(f"[{i}/{len(parts)}] {p}" for i, p in enumerate(parts, 1))

    if dry_run:
        print(f"\n{'=' * 60}\nDRY RUN — {item['title']} [{item['category']}]\n")
        for i, p in enumerate(parts, 1):
            print(f"[{i}/{len(parts)}] ({len(p)} chars)\n{p}\n")
        print(f"--- LinkedIn draft ---\n{drafted.get('linkedin', '(none)')}\n")
        print(voice_gate.format_report(scan))
        print(f"{'=' * 60}")
        return True

    if not scan["ok"]:
        record["status"] = "blocked"
        record["violations"] = scan["violations"]
        log.error("Pre-send scan BLOCKED the thread — not posting")
        give_up = record["attempts"] >= MAX_DRAFT_ATTEMPTS
        send_telegram(
            f"⚠️ <b>Syndicate blocked</b>{' (giving up)' if give_up else ''}\n"
            f"{html.escape(item['title'])}\n\n<pre>{html.escape(body[:1500])}</pre>\n\n"
            f"<pre>{html.escape(voice_gate.format_report(scan))}</pre>", art="pipeline-fehler")
        return give_up

    is_armed, why = armed()
    if not is_armed:
        hold_unarmed("neuer Post", item, parts, drafted.get("linkedin", ""), why)
        record["status"] = "held_unarmed"
        record["held_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        record["held_reason"] = why
        return True

    post_guard()
    x_off = x_meter.posting_paused()
    if x_off:
        # Paused by Lars (ops X-PAUSE): X is skipped, not failed. The item is
        # done with once Bluesky and the LinkedIn draft have gone, so lifting
        # the switch later does not post a backlog of old threads to X.
        note_post()
        record["status"] = "posted"
        record["tweet_ids"] = []
        record["x_skipped"] = x_off[:200]
        record["posted_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        thread_url = f"— (X pausiert: {x_meter.PAUSE_SILENCE})"
        log.warning(f"{x_off} — X thread skipped; Bluesky and LinkedIn go ahead")
    else:
        ids = x_post.post_thread(parts, kind="syndication")
        if not ids:
            record["status"] = "post_failed"
            send_telegram(f"⚠️ <b>Syndicate</b>\nX post failed:\n{item['title']}", channel=notify.ALERTS, art="pipeline-fehler")
            return record["attempts"] >= MAX_DRAFT_ATTEMPTS
        if len(ids) < len(parts):
            note_post()
            record["status"] = "partial"
            record["tweet_ids"] = ids
            send_telegram(f"⚠️ <b>Syndicate</b>\nThread stopped at "
                          f"{len(ids)}/{len(parts)} tweets:\n{item['title']}\n"
                          f"https://x.com/MolTrust/status/{ids[0]}", art="pipeline-fehler")
            return True

        note_post()
        record["status"] = "posted"
        record["tweet_ids"] = ids
        record["posted_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        thread_url = f"https://x.com/MolTrust/status/{ids[0]}"
        log.info(f"Thread posted: {thread_url}")

    record["bluesky"] = bluesky_mirror(parts)

    linkedin = drafted.get("linkedin", "")
    if linkedin:
        # Booked as delivered only when it was: a draft refused by the source,
        # CN2 or gate rules (or whose send failed) returns False and was never
        # shown to anyone (ops LI-UPLOAD criterion 4).
        delivered = deliver_linkedin(item, linkedin,
                                     extra=f"X thread: {thread_url}\n"
                                           f"Bluesky: {len(record['bluesky'])} posts")
        record["linkedin_drafted"] = bool(delivered)
        if delivered:
            record_linkedin_draft(item, "regular")
    else:
        send_telegram(f"✅ <b>Syndicate</b>\n{html.escape(item['title'])}\n"
                      f"{thread_url}\n(no LinkedIn draft returned)", art="pipeline-bericht")

    report = os.path.join(LOG_DIR, f"syndicate_{datetime.datetime.now().strftime('%Y%m%d_%H%M')}.md")
    try:
        with open(report, "w") as f:
            f.write(f"# Syndication — {item['title']}\n\n")
            f.write(f"**Source:** {item['link']}\n**Register:** {item['category']}\n")
            f.write(f"**Thread:** {thread_url}\n")
            f.write(f"**Bluesky:** {len(record['bluesky'])} posts\n\n## Thread\n\n{body}\n\n")
            f.write(f"## LinkedIn draft\n\n{linkedin}\n\n")
            f.write(f"## Pre-send scan\n```\n{voice_gate.format_report(scan)}\n```\n")
        log.info(f"Report: {report}")
    except Exception as e:
        log.warning(f"Report write failed: {e}")
    return True


def bluesky_web_url(uri: str) -> str:
    """at://did:plc:…/app.bsky.feed.post/<rkey> → a link a person can open.

    The AT URI is what the API returns and what the register should keep; it is
    not something to paste into Telegram, where it is neither clickable nor
    readable.
    """
    if not uri.startswith("at://"):
        return uri
    rkey = uri.rsplit("/", 1)[-1]
    handle = os.getenv("BLUESKY_HANDLE", "moltrust.ch")
    return f"https://bsky.app/profile/{handle}/post/{rkey}"


def post_evergreen(item: dict, reg: dict, dry_run: bool = False) -> int:
    """One archive post, teased on X and mirrored to Bluesky."""
    now = datetime.datetime.now(datetime.timezone.utc)
    item["article_text"] = fetch_article_text(item["link"])
    if not item["article_text"]:
        log.info(f"Evergreen: {item['title']}  ({item['link']})")
        log.error("article text empty — not drafting against nothing")
        return 1
    # Before the "Evergreen:" line on purpose: that line means a draft, and
    # c-evergreen-drops-a-blocked-post counts it per run.
    item["figures"] = article_figures(item["article_text"])
    if not item["figures"]:
        if not dry_run:
            note_no_figure(item, reg)
        return NO_FIGURE
    clear_no_figure(item, reg)
    log.info(f"Evergreen: {item['title']}  ({item['link']})")

    drafted = draft_teaser(item)
    if not drafted:
        log.error("drafting failed")
        return 1
    parts = drafted["parts"]
    ok, report = check_teaser(parts, item)
    if not ok and (struck := strike_codas(parts, report)):
        log.info(f"closing fragment struck, scanning again: {struck[-1][:120]}")
        parts = drafted["parts"] = struck
        ok, report = check_teaser(parts, item)
    if ok and not carries_figure(parts[0], item["figures"]):
        ok = False
        report += ("\n\n--- hook, figure from the article ---\n"
                   "  ! the hook carries none of the article's figures: "
                   + ", ".join(item["figures"][:8]))
    log.info(report)
    for i, part in enumerate(parts, 1):
        log.info(f"  [{i}/{len(parts)}] ({len(part)}) {part}")

    if dry_run:
        print(f"\n{'=' * 60}\nDRY RUN — {item['title']}\n")
        for i, part in enumerate(parts, 1):
            print(f"[{i}/2] ({len(part)} chars)\n{part}\n")
        li = drafted.get("linkedin", "")
        print(f"--- LinkedIn draft ({len(li.split())} words) ---\n"
              f"{li or '(none)'}\n")
        print(report)
        return 0 if ok else 1

    if not ok:
        reason = gate_reasons(report)
        n = note_block(item, reg, reason)
        send_telegram(
            f"\u26a0\ufe0f <b>Evergreen blockiert</b> ({n}/{EVERGREEN_MAX_BLOCKS} in Folge)\n"
            f"{html.escape(item['title'])}\nGrund: {html.escape(reason)}\n\n"
            f"<pre>{html.escape(chr(10).join(parts)[:1200])}</pre>\n\n"
            f"<pre>{html.escape(report[:1200])}</pre>", channel=notify.STATS, art="pipeline-fehler")
        return BLOCKED
    clear_blocks(item, reg)

    is_armed, why = armed()
    if not is_armed:
        hold_unarmed("Evergreen", item, parts, drafted.get("linkedin", ""), why)
        return 0

    try:
        state_guard(load_state())
        post_guard()
    except Halt as e:
        return halt(str(e))
    x_off = x_meter.posting_paused()
    if x_off:
        # Paused by Lars (ops X-PAUSE): the teaser goes to Bluesky only.
        log.warning(f"{x_off} \u2014 X teaser skipped; Bluesky and LinkedIn go ahead")
        ids: list[str] = []
        note_post()
        url = f"\u2014 (X pausiert: {x_meter.PAUSE_SILENCE})"
    else:
        ids = x_post.post_thread(parts, kind="syndication")
        if ids:
            note_post()
        if not ids:
            send_telegram(f"\u26a0\ufe0f <b>Evergreen</b>: X-Post fehlgeschlagen\n"
                          f"{html.escape(item['title'])}", channel=notify.ALERTS, art="pipeline-fehler")
            return 1
        url = f"https://x.com/MolTrust/status/{ids[0]}"
    bluesky = bluesky_mirror(parts)

    entry = reg.setdefault(item["link"], {})
    entry.update({"last": now.isoformat(), "title": item["title"],
                  "tweet_ids": ids, "bluesky": bluesky,
                  "count": int(entry.get("count", 0)) + 1})
    if x_off:
        entry["x_skipped"] = x_off[:200]
    save_register(reg)

    bsky_url = bluesky_web_url(bluesky[0]) if bluesky else "—"
    # A confirmation without an action: daily report, not Telegram (ops NOTIFY-3c).
    tagesbericht_eingang.ablegen(
        "syndicate",
        f"\U0001f331 <b>Evergreen</b>\n{html.escape(item['title'])}\n"
        f"{item['link']}\n\nX: {url}\nBluesky: {bsky_url}\n\n"
        f"<pre>{html.escape(parts[0])}</pre>", html=True)

    # The same handoff the regular syndication path makes: LinkedIn has no
    # write path here, so the draft goes where a person can paste it.
    linkedin = drafted.get("linkedin", "")
    if linkedin:
        delivered = deliver_linkedin({**item, "_mode": "evergreen"}, linkedin,
                                     extra=f"X thread: {url}\nBluesky: {bsky_url}")
        entry["linkedin_drafted"] = bool(delivered)
        save_register(reg)
        if delivered:
            record_linkedin_draft(item, "evergreen")
    else:
        log.warning("no LinkedIn draft returned")
    log.info(f"Posted: {url}  ·  bluesky {bsky_url}")
    print(f"X:       {url}\nBluesky: {bsky_url}")
    return 0


def run_evergreen(dry_run: bool = False, url: str | None = None) -> int:
    now = datetime.datetime.now(datetime.timezone.utc)
    log.info("=" * 60)
    log.info(f"EVERGREEN — {now:%Y-%m-%d %H:%M UTC}" + ("  *** DRY RUN ***" if dry_run else ""))
    # Credits depleted (ops DEPX-KLASSE): declared silence, no draft, no alert.
    # Paused by Lars (ops X-PAUSE): the teaser still goes to Bluesky, so the
    # credits hold, which stops the whole run for X, does not apply.
    no_credits = (None if dry_run or x_meter.posting_paused()
                  else x_meter.credits_paused())
    if no_credits:
        log.warning(f"{no_credits} — evergreen not drafted")
        write_heartbeat("paused", no_credits[:200], path=EVERGREEN_HEARTBEAT_FILE)
        return 0
    items = fetch_feed()
    if not items:
        log.error("feed empty or unreadable")
        write_heartbeat("error", "feed unreadable", path=EVERGREEN_HEARTBEAT_FILE)
        return 1
    reg = load_register()

    if url:
        # An explicit URL is a decision that has already been made; the cooldown
        # is there to stop the scheduled run repeating itself, not to argue.
        chosen = next((i for i in items if i["link"].rstrip("/") == url.rstrip("/")), None)
        if not chosen:
            log.error(f"{url} is not in the feed")
            return 1
        tries = [chosen]
    else:
        candidates = evergreen_candidates(items, reg, now)
        log.info(f"{len(candidates)} of {len(items)} posts are due "
                 f"(never syndicated, or older than {EVERGREEN_COOLDOWN_DAYS} days)")
        if not candidates:
            write_heartbeat("ok", "nothing due", path=EVERGREEN_HEARTBEAT_FILE)
            return 0
        tries = candidates

    # A post without a figure costs no draft, so it does not use up one of the
    # EVERGREEN_DRAFTS_PER_RUN.
    drafts, code = 0, NO_FIGURE
    for chosen in tries:
        code = post_evergreen(chosen, reg, dry_run=dry_run)
        if code == NO_FIGURE:
            continue
        drafts += 1
        if code != BLOCKED or drafts >= EVERGREEN_DRAFTS_PER_RUN:
            break
    if code == NO_FIGURE:
        write_heartbeat("ok", "no due post carries a figure; reported for a hook by hand",
                        path=EVERGREEN_HEARTBEAT_FILE)
        return 0
    if code == BLOCKED:
        write_heartbeat("error", f"gate blocked: {chosen['title'][:80]}",
                        path=EVERGREEN_HEARTBEAT_FILE)
        return 1
    write_heartbeat("ok" if code == 0 else "error", chosen["title"][:80],
                    path=EVERGREEN_HEARTBEAT_FILE)
    return code


def run(dry_run: bool = False, force_guid: str | None = None) -> int | None:
    now = datetime.datetime.now(datetime.timezone.utc)
    log.info("=" * 60)
    log.info(f"SYNDICATE — {now.strftime('%Y-%m-%d %H:%M UTC')}"
             + ("  *** DRY RUN ***" if dry_run else ""))

    items = fetch_feed()
    if not items:
        log.warning("Feed empty or unreachable")
        write_heartbeat("error", "feed empty or unreachable")
        return
    log.info(f"Feed: {len(items)} items")

    # A dry run never touches state: it drafts the newest item (or the one named
    # by --guid) and prints the result, so the gate can be exercised on demand.
    if dry_run:
        target = next((i for i in items if i["guid"] == force_guid), None) if force_guid \
            else items[0]
        if not target:
            log.error(f"No feed item with guid {force_guid}")
            return
        process_item(target, {}, dry_run=True)
        return

    state = load_state()
    try:
        state_guard(state)
    except Halt as e:
        return halt(str(e))
    if "seen" not in state:
        return halt(f"{STATE_FILE} hat kein seen-Feld — kein Neuanfang aus einem leeren State")

    seen = set(state["seen"])
    pending = [i for i in items if i["guid"] not in seen]
    done_items = state.get("items", {})
    pending = [i for i in pending
               if done_items.get(i["guid"], {}).get("status") not in
               ("posted", "partial", "draft_failed")]

    # Only the last FRESH_HOURS are news. The rest is the archive, whatever
    # `seen` says: mark it, say so once, post nothing.
    legacy = [i for i in pending if not is_fresh(i, now)]
    pending = [i for i in pending if is_fresh(i, now)]
    if legacy:
        for i in legacy:
            rec = state.setdefault("items", {}).setdefault(i["guid"], {})
            rec.update({"status": "legacy_not_posted", "title": i["title"],
                        "at": now.isoformat(),
                        "why": f"pubDate older than {FRESH_HOURS} h"})
            state["seen"] = list(dict.fromkeys(state["seen"] + [i["guid"]]))
        save_state(state)
        names = "\n".join(f"- {html.escape(i['title'])}" for i in legacy[:10])
        log.warning(f"{len(legacy)} feed item(s) older than {FRESH_HOURS} h not in seen — "
                    f"marked as archive, nothing posted")
        send_telegram(f"\u2139\ufe0f <b>Syndicate</b>: {len(legacy)} Feed-Einträge älter als "
                      f"{FRESH_HOURS} h, nicht in seen — als Altbestand markiert, nichts "
                      f"gepostet.\n{names}", art="pipeline-bericht")

    remember_state_size(state)
    if not pending:
        log.info("No new posts")
        write_heartbeat("ok", "no new posts")
        return 0

    # Credits depleted (ops DEPX-KLASSE): the item stays pending and costs no
    # draft attempt; the run says why it is quiet instead of trying and
    # alerting every half hour. The pause lifts on evidence, not on a timer.
    # Paused by Lars (ops X-PAUSE) is different: the X leg is skipped inside
    # process_item and Bluesky and LinkedIn go ahead, so this hold, which
    # keeps the whole item back for X, does not apply.
    x_off = x_meter.posting_paused()
    no_credits = None if x_off else x_meter.credits_paused()
    if no_credits:
        log.warning(f"{no_credits} — {len(pending)} pending, not drafted")
        write_heartbeat("paused", no_credits[:200])
        return 0

    # Oldest first, so a burst of posts syndicates in publication order.
    for item in reversed(pending):
        try:
            finished = process_item(item, state)
        except Halt as e:
            save_state(state)
            return halt(str(e))
        except Exception as e:
            log.error(f"Item failed: {e}\n{traceback.format_exc()}")
            finished = False
        if finished:
            state["seen"] = list(dict.fromkeys(state["seen"] + [item["guid"]]))
        save_state(state)
        remember_state_size(state)
        break  # one post per run; the next run picks up the rest

    write_heartbeat("ok", f"{len(pending)} pending"
                    + (f" · X skipped: {x_meter.PAUSE_SILENCE}" if x_off else ""))
    return 0


if __name__ == "__main__":
    try:
        guid = None
        if "--guid" in sys.argv:
            idx = sys.argv.index("--guid")
            guid = sys.argv[idx + 1] if idx + 1 < len(sys.argv) else None
        if "--evergreen" in sys.argv:
            target = None
            if "--now" in sys.argv:
                i = sys.argv.index("--now")
                target = sys.argv[i + 1] if i + 1 < len(sys.argv) else None
            raise SystemExit(run_evergreen(dry_run="--dry-run" in sys.argv,
                                           url=target))
        raise SystemExit(run(dry_run="--dry-run" in sys.argv, force_guid=guid) or 0)
    except SystemExit:
        raise
    except Exception as e:
        log.error(f"FATAL: {e}\n{traceback.format_exc()}")
        write_heartbeat("crash", str(e))
        send_telegram(f"\U0001f6a8 <b>Syndicate CRASHED</b>\n<code>{str(e)[:300]}</code>", channel=notify.ALERTS, art="pipeline-fehler")
        sys.exit(1)
