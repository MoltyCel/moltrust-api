"""Social posts that wait for Lars, and the only way from there to a channel.

Ops SOCIAL-FREIGABE-1226 (Lars 26.12.2026): "kein automatisches Posten ohne
meine Zustimmung". The programs that used to post by themselves call `offer()`.
It files the draft under data/social_drafts/ and sends it to Lars: the channel,
the full text, the image, and a line to copy:

    BEITRAG-3F9A0C71DE FREI

`run()` is called every five minutes by the consumer in agents/reply_radar.py.
It reads such answers from telegram_inbox, records them on the draft they name
and publishes what has been released.

The number is the SHA-256 of what would be published: channels, texts, title,
target, image and the time of the draft. `why_not()` computes it again right
before the post. A changed text, a swapped image or an answer meant for another
draft no longer fits its number, and nothing is sent. The same holds for an
answer from somebody else, one that does not read exactly like the line above,
one that came after the seven days, and a draft whose file cannot be read.

A draft goes out at most once: it is marked as being sent before the first
request. A run that dies in between leaves that mark, and the next run reports
the draft instead of sending it again.
"""
from __future__ import annotations

import datetime
import fcntl
import hashlib
import html
import importlib
import json
import logging
import os
import re
import sys

from app import notify, paths, social_release

log = logging.getLogger("social_drafts")

FOLDER = "social_drafts"
TTL = datetime.timedelta(days=social_release.TTL_DAYS)
# A decided or void draft stays on file this long. The watchdog looks 14 days back
# for a comment that was offered; after that the file only repeats what somebody
# wrote on Moltbook.
KEEP = datetime.timedelta(days=60)
CONSUMER = "social_drafts"
PREFIX = "BEITRAG-"
ANSWER = re.compile(r"\s*BEITRAG-([0-9A-F]{10})\s+(FREI|WEG)\s*", re.I)
ID = re.compile(r"[0-9A-F]{10}")

# Status of a draft.
OPEN = "open"                 # sent to Lars, no answer yet
RELEASED = "released"         # his FREI is recorded, not published yet
SENDING = "sending"           # written before the first request
SENT = "sent"
FAILED = "failed"             # never retried, somebody has to look
DROPPED = "dropped"           # his WEG
EXPIRED = "expired"
UNDELIVERED = "undelivered"   # Telegram did not take it, so nobody can release it

LABEL = {"x": "X", "bluesky": "Bluesky", "moltbook": "Moltbook"}
# What a channel publishes unchanged. A longer part would be cut by the writer,
# and the published text would not be the released one.
MAX_CHARS = {"x": 280, "bluesky": 300}
PIECE = 3000                  # of the 4096 characters one Telegram message holds


class NotPosted(Exception):
    """A publisher's own reason, written for Lars. Any other exception goes to
    the log and he reads only its type."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def folder() -> str:
    return paths.data(FOLDER)


def _path(draft_id: str, ending: str = "json") -> str:
    if not ID.fullmatch(draft_id):
        raise ValueError(f"not a draft number: {draft_id[:20]!r}")
    return os.path.join(folder(), f"{draft_id}.{ending}")


def number(record: dict) -> str:
    """The draft number: a digest of everything that would be published."""
    sealed = {k: record.get(k) for k in
              ("channels", "parts", "title", "target", "image_sha256", "created_at")}
    raw = json.dumps(sealed, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(raw).hexdigest()[:10].upper()


def save(record: dict) -> None:
    path = paths.ensure(_path(record["id"]))
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(record, f, indent=1, sort_keys=True, ensure_ascii=False)
    os.chmod(tmp, 0o640)
    os.replace(tmp, path)


def load(draft_id: str) -> dict | None:
    """The draft, or None when it does not exist or cannot be read."""
    try:
        with open(_path(draft_id)) as f:
            record = json.load(f)
    except (OSError, ValueError) as e:
        log.warning(f"{PREFIX}{draft_id[:20]}: not readable ({type(e).__name__})")
        return None
    return record if isinstance(record, dict) and record.get("id") == draft_id else None


def all_drafts() -> list[dict]:
    try:
        names = sorted(n for n in os.listdir(folder()) if n.endswith(".json"))
    except FileNotFoundError:
        return []
    found = [load(n[:-5]) for n in names if ID.fullmatch(n[:-5])]
    return sorted((r for r in found if r), key=lambda r: r.get("created_at") or "")


# ── the draft goes to Lars ──

def _message(record: dict) -> list[str]:
    """What Lars reads. The last message carries the line to copy.

    app/notify.py delivers four lines and counts a <pre> block as one.
    """
    channels = " und ".join(LABEL[c] for c in record["channels"])
    n = len(record["parts"])
    text = "\n\n".join(f"[{i}/{n}] {p}" if n > 1 else p
                       for i, p in enumerate(record["parts"], 1))
    if record.get("title"):
        text = f"{record['title']}\n\n{text}"
    target = record.get("target") or {}
    where = f", m/{target['submolt']}" if target.get("submolt") else ""
    head = (f"\U0001f4dd <b>Beitrag zur Freigabe: {html.escape(channels + where)}</b> · "
            f"{html.escape(' '.join(record['headline'].split())[:120])}")
    until = datetime.datetime.fromisoformat(record["expires_at"])
    line = f"<code>{PREFIX}{record['id']} FREI</code>"
    rest = (f"Zeile kopieren und senden, dann geht der Beitrag raus. Mit WEG statt FREI wird er "
            f"verworfen, ohne Antwort verfällt er am {until:%d.%m.%Y um %H:%M} UTC.")
    context = record.get("context")
    shown = f"<pre>{html.escape(context[:800])}</pre>" if context else ""
    if len(text) + len(context or "") <= PIECE:
        return [f"{head}\n{shown}<pre>{html.escape(text)}</pre>\n{line}\n{rest}"]
    pieces = notify._chunk(text, PIECE)
    out = [f"\U0001f4dd {PREFIX}{record['id']}, Text {i} von {len(pieces)}\n"
           f"<pre>{html.escape(p)}</pre>" for i, p in enumerate(pieces, 1)]
    return out + [f"{head}\n{shown or 'Der volle Text steht in den Nachrichten darüber.'}\n{line}\n{rest}"]


def offer(source: str, channels: list[str], parts: list[str], *, headline: str,
          title: str = "", target: dict | None = None, image: bytes | None = None,
          context: str = "", after: dict | None = None,
          now: datetime.datetime | None = None) -> str | None:
    """File a draft and send it to Lars. Its number, or None when it did not reach him.

    `source` names the program, `after` is handed to its `after_release()` once
    the post is out.
    """
    now = now or _utcnow()
    unknown = [c for c in channels if c not in PUBLISHERS]
    if not channels or unknown or not parts or not all(p.strip() for p in parts):
        raise ValueError(f"nothing to offer: channels {channels}, {len(parts)} parts")
    for c in channels:
        too_long = [len(p) for p in parts if len(p) > MAX_CHARS.get(c, len(p))]
        if too_long:
            log.error(f"{source}: not offered, a part has {max(too_long)} characters and "
                      f"{LABEL[c]} would cut it at {MAX_CHARS[c]}")
            return None
    record = {
        "source": source, "channels": list(channels), "parts": list(parts), "title": title,
        "target": target or {}, "headline": headline, "context": context, "after": after or {},
        "image_sha256": hashlib.sha256(image).hexdigest() if image else None,
        "created_at": now.isoformat(), "expires_at": (now + TTL).isoformat(),
        "status": OPEN, "answer": None, "results": {},
    }
    record["id"] = number(record)
    if image:
        with open(paths.ensure(_path(record["id"], "png")), "wb") as f:
            f.write(image)
    # Filed before it is sent: an answer can be quicker than this process.
    save(record)
    delivered = True
    if image:
        delivered = bool(notify.send_telegram_photo(
            image, channel=notify.STATS, art="social-entwurf",
            caption=f"Bild zu {PREFIX}{record['id']}"))
    for message in _message(record):
        delivered = delivered and bool(notify.send_telegram_message(
            message, channel=notify.STATS, parse_mode="HTML", art="social-entwurf"))
    if not delivered:
        record["status"] = UNDELIVERED
        save(record)
        log.error(f"{PREFIX}{record['id']} ({source}) did not reach Telegram, nothing will be posted")
        return None
    log.info(f"OFFERED {PREFIX}{record['id']} ({source}): {social_release.SILENCE}, waiting for Lars")
    return record["id"]


def last_offer(source: str) -> datetime.datetime | None:
    """When the program last put a draft before Lars."""
    stamps = [datetime.datetime.fromisoformat(r["created_at"]) for r in all_drafts()
              if r.get("source") == source and r.get("status") != UNDELIVERED]
    return max(stamps) if stamps else None


def offered_comments() -> set[str]:
    """Moltbook comments with a draft before Lars, whatever he decided."""
    return {r["target"]["parent_id"] for r in all_drafts()
            if (r.get("target") or {}).get("parent_id") and r.get("status") != UNDELIVERED}


# ── his answer ──

def _say(text: str) -> None:
    notify.send_telegram_message(text, channel=notify.STATS, art="befehl-antwort")


def take_answer(update: dict, now: datetime.datetime | None = None) -> str:
    """Record one answer. What happened, in one word, for the log and the tests."""
    now = now or _utcnow()
    message = update.get("message") or {}
    if not social_release.from_lars(message.get("from"), message.get("chat")):
        log.warning("an answer to a draft came from somebody else, ignored")
        return "stranger"
    text = (message.get("text") or "").strip()
    m = ANSWER.fullmatch(text)
    if not m:
        _say(f"Nicht als Freigabe gelesen, nichts gepostet: „{text[:60]}“. "
             f"Die Zeile lautet {PREFIX}<Nummer> FREI oder {PREFIX}<Nummer> WEG.")
        return "unreadable"
    draft_id, verb = m.group(1).upper(), m.group(2).upper()
    record = load(draft_id)
    if record is None:
        _say(f"{PREFIX}{draft_id}: Zu dieser Nummer liegt kein Entwurf vor, nichts gepostet.")
        return "unknown"
    if record["status"] != OPEN:
        german = {RELEASED: "schon freigegeben", SENDING: "wird gerade gesendet", SENT: "schon gepostet",
                  FAILED: "beim Senden gescheitert", DROPPED: "verworfen", EXPIRED: "verfallen",
                  UNDELIVERED: "nicht zugestellt"}
        _say(f"{PREFIX}{draft_id} ist {german.get(record['status'], record['status'])}, "
             f"deine Antwort ändert daran nichts.")
        return "not_open"
    record["answer"] = {"verb": verb, "text": text, "at": now.isoformat(),
                        "update_id": update.get("update_id"),
                        "from_id": str((message.get("from") or {}).get("id")),
                        "message_id": message.get("message_id")}
    if now > datetime.datetime.fromisoformat(record["expires_at"]):
        record["status"] = EXPIRED
        save(record)
        _say(f"{PREFIX}{draft_id} ist verfallen (älter als {TTL.days} Tage), nichts gepostet.")
        return "expired"
    record["status"] = RELEASED if verb == "FREI" else DROPPED
    save(record)
    log.info(f"{PREFIX}{draft_id}: {verb} by Lars")
    if verb == "WEG":
        _say(f"{PREFIX}{draft_id} ist verworfen.")
    return record["status"]


# ── the way out ──

def why_not(record: dict, now: datetime.datetime | None = None) -> str | None:
    """Why this draft may not go out, or None. Everything is read again here."""
    now = now or _utcnow()
    answer = record.get("answer")
    if record.get("status") != RELEASED:
        return f"Stand ist {record.get('status')}, nicht freigegeben"
    if not isinstance(answer, dict):
        return "keine Antwort von Lars am Entwurf"
    m = ANSWER.fullmatch(str(answer.get("text") or ""))
    if not m or m.group(2).upper() != "FREI":
        return "die Antwort ist keine lesbare Freigabe"
    if m.group(1).upper() != record.get("id"):
        return "die Freigabe gehört zu einem anderen Entwurf"
    if number(record) != record.get("id"):
        return "der Entwurf wurde nach der Vorlage geändert"
    expected = str(notify.chat_id_for(notify.STATS) or "").strip()
    if not expected or answer.get("from_id") != expected:
        return "die Freigabe stammt nicht von Lars"
    try:
        created = datetime.datetime.fromisoformat(record["created_at"])
        given = datetime.datetime.fromisoformat(answer["at"])
    except (KeyError, TypeError, ValueError):
        return "Zeitangabe nicht lesbar"
    if not created <= given <= created + TTL or now > created + TTL:
        return f"verfallen, älter als {TTL.days} Tage"
    if record.get("image_sha256") and _image(record) is None:
        return "das Bild fehlt oder ist ein anderes als das vorgelegte"
    return None


def _image(record: dict) -> bytes | None:
    if not record.get("image_sha256"):
        return None
    try:
        with open(_path(record["id"], "png"), "rb") as f:
            data = f.read()
    except OSError:
        return None
    return data if hashlib.sha256(data).hexdigest() == record["image_sha256"] else None


def _agents_on_path() -> None:
    here = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agents")
    if here not in sys.path:
        sys.path.insert(0, here)


def _publish_x(record: dict) -> list[str]:
    from agents import x_post
    media = None
    image = _image(record)
    if image:
        mid = x_post.upload_image(image)
        if not mid:
            raise NotPosted("Bild-Upload auf X gescheitert, nichts gepostet")
        media = [mid]
    ids = x_post.post_thread(record["parts"], media_ids_first=media, kind=record["source"])
    return [f"https://x.com/MolTrust/status/{i}" for i in ids]


def _publish_bluesky(record: dict) -> list[str]:
    from agents import syndicate
    return [syndicate.bluesky_web_url(u) for u in syndicate.bluesky_mirror(record["parts"])]


def _publish_moltbook(record: dict) -> list[str]:
    _agents_on_path()
    target, content = record["target"], record["parts"][0]
    if target.get("post_id"):
        import ambassador
        import httpx
        ambassador.init_keys()
        invite = f"\n\n{ambassador.REGISTRATION_LINE}"
        with httpx.Client() as client:
            result = ambassador.post_reply(client, target["post_id"], content.removesuffix(invite),
                                           target.get("parent_id"), invite=content.endswith(invite))
        if result and result.get("verified") is False:
            raise NotPosted("Moltbook-Verifikation gescheitert, die Antwort ist dort nicht sichtbar")
        return [f"https://www.moltbook.com/post/{target['post_id']}"] if result else []
    if target.get("account") == "moltguard_v1":
        import httpx
        import moltguard
        moltguard.init_keys()
        with httpx.Client() as client:
            post_id = moltguard.post_to_moltbook(client, record["title"], content, target["submolt"])
    else:
        import moltbook_poster
        post_id = moltbook_poster.create_post(target["submolt"], record["title"], content)
    if not post_id:
        return []
    # An id only says that Moltbook filed the post, not that anybody sees it.
    url = f"https://www.moltbook.com/post/{post_id}"
    from lib import moltbook_visible
    hidden = moltbook_visible.problem(post_id)
    if hidden:
        raise NotPosted(f"{hidden}, {url}")
    return [url]


PUBLISHERS = {"x": _publish_x, "bluesky": _publish_bluesky, "moltbook": _publish_moltbook}


def _x_closed(now: datetime.datetime) -> str | None:
    from agents import x_meter
    return x_meter.posting_paused() or x_meter.credits_paused() or x_meter.reads_paused(now)


def released_texts(record: dict, channel: str) -> list[str]:
    if channel == "moltbook":
        return [social_release.moltbook_text({"title": record.get("title"), "content": p})
                for p in record["parts"]]
    return list(record["parts"])


def publish(record: dict, now: datetime.datetime | None = None) -> str:
    """Send one released draft. Returns its new status."""
    now = now or _utcnow()
    label = f"{PREFIX}{record['id']}"
    reason = why_not(record, now)
    if reason:
        record["status"], record["reason"] = FAILED, reason
        save(record)
        log.error(f"{label}: NOT POSTED, {reason}")
        _say(f"{label}: nichts gepostet, {reason}.")
        return FAILED
    closed = _x_closed(now) if "x" in record["channels"] else None
    if closed:
        log.warning(f"{label}: released, waits for X: {closed}")
        if not record.get("told_waiting"):
            record["told_waiting"] = True
            save(record)
            _say(f"{label} ist freigegeben und wartet, weil X gerade nichts annimmt. "
                 f"Er geht raus, sobald X wieder offen ist, spätestens verfällt er wie angekündigt.")
        return RELEASED
    record["status"] = SENDING
    save(record)
    problems = []
    for channel in record["channels"]:
        texts = released_texts(record, channel)
        try:
            with social_release.released(channel, texts, ref=f"{label}, Antwort "
                                         f"{record['answer'].get('update_id')}"):
                urls = PUBLISHERS[channel](record)
        except NotPosted as e:
            log.error(f"{label}: {channel} failed: {e.reason}")
            urls, problem = [], f"{LABEL[channel]}: {e.reason}"
        except Exception as e:
            log.error(f"{label}: {channel} failed: {type(e).__name__}: {e}")
            urls, problem = [], f"{LABEL[channel]}: {type(e).__name__}, Grund im Log"
        else:
            want = len(record["parts"])
            problem = None if len(urls) == want else \
                f"{LABEL[channel]}: {len(urls)} von {want} Teilen gepostet, Grund im Log"
        record["results"][channel] = urls
        if problem:
            problems.append(problem)
    record["status"] = FAILED if problems else SENT
    record["sent_at"] = _utcnow().isoformat()
    record["reason"] = "; ".join(problems)
    save(record)
    links = " · ".join(urls[0] for urls in record["results"].values() if urls)
    if problems:
        _say(f"⚠️ {label}: {'; '.join(problems)}. Es gibt keinen zweiten Versuch."
             + (f" Schon draußen: {links}" if links else ""))
    else:
        log.info(f"{label}: SENT {links}")
        _say(f"✅ {label} ist gepostet: {links}")
    if any(record["results"].values()):
        _after(record)
    return record["status"]


# Programs that book something once their post is out.
AFTER = {"digest": "agents.herald_v3", "ambassador_post": "agents.ambassador"}


def _after(record: dict) -> None:
    module = AFTER.get(record["source"])
    if not module:
        return
    try:
        _agents_on_path()
        importlib.import_module(module).after_release(record)
    except Exception as e:
        # The post is out; a failed booking must not make it look unsent.
        log.error(f"{PREFIX}{record['id']}: booking in {module} failed: {type(e).__name__}: {e}")


def run(now: datetime.datetime | None = None, claim=None) -> dict:
    """Read the answers, let old drafts expire, publish what is released."""
    now = now or _utcnow()
    if claim is None:
        from app import telegram_inbox
        claim = telegram_inbox.claim
    with open(paths.ensure(os.path.join(folder(), "lock")), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log.info("another run is publishing, leaving it to that one")
            return {}
        counts: dict[str, int] = {}
        for update in claim(CONSUMER, ["message"], limit=20, text_prefix=PREFIX):
            try:
                take_answer(update, now)
            except Exception as e:
                log.error(f"answer {update.get('update_id')}: {type(e).__name__}: {e}")
        for record in all_drafts():
            if record["status"] == SENDING:
                record["status"], record["reason"] = FAILED, "Lauf beim Senden abgebrochen"
                save(record)
                _say(f"⚠️ {PREFIX}{record['id']}: Der Lauf brach beim Senden ab. Ob der Beitrag "
                     f"draußen ist, steht nur im Kanal; es gibt keinen zweiten Versuch.")
            elif record["status"] in (OPEN, RELEASED) and \
                    now > datetime.datetime.fromisoformat(record["expires_at"]):
                record["status"] = EXPIRED
                save(record)
                log.info(f"{PREFIX}{record['id']}: expired after {TTL.days} days, nothing posted")
            elif record["status"] == RELEASED:
                publish(record, now)
            elif record["status"] != OPEN and \
                    now > datetime.datetime.fromisoformat(record["created_at"]) + KEEP:
                for ending in ("png", "json"):
                    try:
                        os.remove(_path(record["id"], ending))
                    except FileNotFoundError:
                        pass
                continue
            counts[record["status"]] = counts.get(record["status"], 0) + 1
        return counts
