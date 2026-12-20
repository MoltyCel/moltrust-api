"""Inbound Telegram updates, stored for whoever wants them.

`getUpdates` is exclusive per bot token. Two pollers on one token steal each
other's updates, which is why ThreadWatch owned the token alone and the reply
radar could not have an approval loop at all. A webhook has no such limit: the
route writes every update here and each consumer claims what it recognises.

The endpoint does as little as possible — verify the shared secret, insert,
return 200. Telegram retries anything that is not a fast 200, so parsing,
routing and business logic belong to the consumers, not to the request.

Delivery is at-least-once: `update_id` is the primary key and the insert is
`ON CONFLICT DO NOTHING`, so a retried update is stored once.
"""
from __future__ import annotations

import json
import logging
import os

logger = logging.getLogger("moltrust")

SECRET_ENV = "TELEGRAM_WEBHOOK_SECRET"
SECRETS_FILE = os.path.expanduser("~/.moltrust_secrets")

# Telegram sends everything by default; we want the two kinds of update that
# carry a human decision. Anything else is noise we would store and never read.
ALLOWED_UPDATES = ["message", "callback_query"]

# A single update is small. This is the ceiling before we stop believing it.
MAX_PAYLOAD_BYTES = 262_144


def webhook_secret() -> str:
    """The shared secret, from the environment or the secrets file.

    Same fallback as app/notify.py: the standalone scripts load the secrets
    file into a dict of their own and never touch os.environ.
    """
    value = os.environ.get(SECRET_ENV, "").strip()
    if value:
        return value
    try:
        with open(os.environ.get("MOLTRUST_SECRETS_FILE", SECRETS_FILE)) as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("export "):
                    line = line[7:]
                if line.startswith(SECRET_ENV + "="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


async def ensure_telegram_inbox_tables(conn) -> None:
    """Create `telegram_inbox` if it is missing.

    Same DDL as migrations/2026-09-21_telegram_inbox.sql. Additive, idempotent,
    and created fresh by the `moltstack` role.
    """
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS telegram_inbox (
            update_id    BIGINT      PRIMARY KEY,
            payload      JSONB       NOT NULL,
            consumed_by  TEXT,
            consumed_at  TIMESTAMPTZ,
            ts           TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    await conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_telegram_inbox_unconsumed
            ON telegram_inbox (ts) WHERE consumed_by IS NULL
        """
    )


async def store_update(conn, update: dict) -> bool:
    """Insert one update. False when it was already there (a Telegram retry)."""
    update_id = update.get("update_id")
    if not isinstance(update_id, int):
        raise ValueError("update without an integer update_id")
    row = await conn.fetchrow(
        """INSERT INTO telegram_inbox (update_id, payload)
                VALUES ($1, $2::jsonb)
           ON CONFLICT (update_id) DO NOTHING
             RETURNING update_id""",
        update_id, json.dumps(update),
    )
    return row is not None


TELEGRAM_API = "https://api.telegram.org/bot{token}/{method}"
ACK_TIMEOUT = 5          # the webhook must answer Telegram fast; this is a side trip

# Every press leaves one line here, answered or not, so the check below can
# tell a press that got its answer from one that kept spinning.
CALLBACK_LOG_ENV = "TELEGRAM_CALLBACK_LOG"


def callback_log_path() -> str:
    """<checkout>/logs/telegram-callbacks.jsonl, read at call time.

    Under logs/ because that is the one directory the moltstack.service
    sandbox lets the API write (ProtectSystem=strict, ProtectHome=read-only,
    ReadWritePaths=<checkout>/logs), the same reason as app/agent_watch.py.
    Until 21.12.2026 the log sat in ~/selftest next to notify's send log; the
    webhook got OSError on every press and the check below had nothing to
    compare (ops BOT-ANCHAT-1220). Not *.log, so logrotate leaves it alone.
    TELEGRAM_CALLBACK_LOG overrides it, so a test run never writes the live one.
    """
    if os.environ.get(CALLBACK_LOG_ENV):
        return os.environ[CALLBACK_LOG_ENV]
    import pathlib
    return str(pathlib.Path(__file__).resolve().parents[1] / "logs" / "telegram-callbacks.jsonl")
# A press must be answered within this many seconds (ops BOT-ANCHAT-1220).
ANSWER_LIMIT_S = 60

MAIL_CHAT_LABEL = "\U0001f4ac Übergabe an den Chat läuft"


def callback_label(data: str) -> str | None:
    """What a pressed button turns into on the message; None leaves the keyboard alone."""
    verb = data.split("|")[1] if "|" in data else ""
    if data.startswith("ma|"):
        # Mail drafts (agents/mail_agent.py): the keyboard goes dead on the
        # first press, so a draft cannot be approved twice from the same
        # message. "chat" was missing here until 20.12.2026 (ops
        # BOT-ANCHAT-1220): the press got no answer and the button spun.
        return {"send": "✅ Freigegeben", "drop": "\U0001f5d1 Verworfen",
                "edit": "✍️ Änderung angefragt", "later": "⏰ Später",
                "wrong": "❓ Fehleinordnung vermerkt",
                "chat": MAIL_CHAT_LABEL}.get(verb)
    if not data.startswith("rr|"):
        return None
    # The reason keys under a discard (ops CM6, agents/reply_radar.py).
    if verb == "why-frei":
        return "✍️ Freitext"
    if verb.startswith("why-"):
        return "✔️ Grund festgehalten"
    return {"post": "✅ Freigegeben", "drop": "\U0001f5d1 Verworfen"}.get(verb)


def _now_iso() -> str:
    import datetime as dt
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _log_callback(update: dict, answered: bool, status) -> None:
    """One line per press: update id, prefix, verb, answered or not. Best-effort."""
    data = (update.get("callback_query") or {}).get("data") or ""
    parts = data.split("|")
    line = {"ts": _now_iso(), "update_id": update.get("update_id"),
            "prefix": parts[0] if len(parts) > 1 else "",
            "verb": parts[1] if len(parts) > 1 else "",
            "answered": bool(answered), "status": status}
    path = callback_log_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as fh:
            fh.write(json.dumps(line) + "\n")
    except OSError as e:
        logger.warning("callback log not written: %s", type(e).__name__)


def acknowledge_callback(update: dict) -> bool:
    """Answer a button press inside the webhook request, not later.

    Telegram invalidates a callback id in about thirty seconds. The consumer
    runs minutes afterwards, so answering there left the button spinning
    forever and the person pressing it with no idea whether anything happened —
    observed on 2026-09-22, pressed at 13:03 and read at 14:05.

    Every press is answered, whatever button it is. Until 20.12.2026 only
    presses with a label here were, and "an Chat" under a mail draft had none
    (ops BOT-ANCHAT-1220): Lars pressed it at 20:19:33Z, the button pulsed,
    and the result came 31 seconds later as a separate message.

    Two calls: answerCallbackQuery stops the spinner, editMessageReplyMarkup
    replaces the keyboard with what was chosen so the message itself records
    the decision (only for buttons with a label). Both are best-effort;
    neither may cost the 200. Returns whether Telegram took the answer.
    """
    cq = update.get("callback_query") or {}
    data, cq_id = cq.get("data") or "", cq.get("id")
    if not cq_id:
        return False
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        logger.warning("callback arrived but TELEGRAM_BOT_TOKEN is unset")
        _log_callback(update, False, "no token")
        return False
    label = callback_label(data)

    import requests
    answered, status = False, None
    try:
        r = requests.post(TELEGRAM_API.format(token=token, method="answerCallbackQuery"),
                          data={"callback_query_id": cq_id, "text": label or ""},
                          timeout=ACK_TIMEOUT)
        status = getattr(r, "status_code", None)
        answered = status == 200
    except Exception as e:
        status = type(e).__name__
        logger.warning("answerCallbackQuery failed: %s", status)
    _log_callback(update, answered, status)
    if not label:
        return answered
    msg = cq.get("message") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    message_id = msg.get("message_id")
    if not chat_id or not message_id:
        return answered
    # A single dead button, so the record of the decision stays on the message
    # and it cannot be pressed twice.
    markup = {"inline_keyboard": [[{"text": label, "callback_data": "rr|noop|0"}]]}
    try:
        requests.post(TELEGRAM_API.format(token=token, method="editMessageReplyMarkup"),
                      data={"chat_id": chat_id, "message_id": message_id,
                            "reply_markup": json.dumps(markup)},
                      timeout=ACK_TIMEOUT)
    except Exception as e:
        logger.warning("editMessageReplyMarkup failed: %s", type(e).__name__)
    return answered


def edit_message(chat_id, message_id, text: str, *, reply_markup: dict | None = None,
                 parse_mode: str | None = "HTML") -> bool:
    """Write an outcome into the message whose button was pressed. True when Telegram took it.

    The answer to a press belongs in the message that carries the button, not
    in a new one further down (ops BOT-ANCHAT-1220). Bot API editMessageText
    (core.telegram.org/bots/api#editmessagetext): chat_id, message_id, text,
    optional parse_mode and reply_markup. No new message goes out.
    """
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not (token and chat_id and message_id and text):
        return False
    body = {"chat_id": chat_id, "message_id": message_id, "text": text[:4096],
            "disable_web_page_preview": True}
    if parse_mode:
        body["parse_mode"] = parse_mode
    if reply_markup is not None:
        body["reply_markup"] = json.dumps(reply_markup)
    import requests
    try:
        r = requests.post(TELEGRAM_API.format(token=token, method="editMessageText"),
                          data=body, timeout=15)
    except Exception as e:
        logger.warning("editMessageText failed: %s", type(e).__name__)
        return False
    if getattr(r, "status_code", None) != 200:
        logger.warning("editMessageText refused: HTTP %s", getattr(r, "status_code", None))
        return False
    return True


def kind(update: dict) -> str:
    """Which of the allowed shapes this update is, or 'other'."""
    for name in ALLOWED_UPDATES:
        if name in update:
            return name
    return "other"


# ── Sync side, for the standalone consumers ──
#
# The scripts that read this table are plain synchronous programs; the API is
# async. Both shapes live here so the claim semantics are written once.

DB_DSN = os.environ.get("DATABASE_URL", "dbname=moltstack user=moltstack")


def claim(consumer: str, kinds: list[str], limit: int = 100, *,
          reply_to: list[int] | None = None,
          commands_only: bool = False,
          text_prefix: str | None = None,
          leftover: tuple[int, int] | None = None) -> list[dict]:
    """Take up to `limit` unclaimed updates of the given kinds.

    A claim is a single UPDATE … RETURNING with `FOR UPDATE SKIP LOCKED`, so
    two consumers running at the same moment never hand each other the same
    row. Each consumer names the kinds it understands: ThreadWatch takes
    `message`, the reply radar takes `callback_query`, and neither eats the
    other's post.

    Claiming marks the row consumed whether or not the consumer then succeeds.
    That is deliberate — a poison update that crashes its reader must not be
    re-served forever. The payload stays in the table to be looked at.

    Two narrower claims, both for `message` (ops CM6). `reply_to` takes only
    messages that answer one of the given message ids — the free-text reason
    under a discarded reply draft. `commands_only` takes only messages whose
    text starts with "/", which is all ThreadWatch ever acted on; without it
    ThreadWatch claimed every message in the chat and a free-text reason typed
    shortly before its run was gone before the radar's consumer saw it.

    `text_prefix` takes only messages whose text starts with that prefix,
    ignoring case and leading blanks: the answers "ENTSCH-20261117 1A" to a
    decision message (app/entscheidungen.py, ops MELD-RUECKKANAL).

    `leftover=(min_age_s, max_age_s)` takes text messages that every other
    consumer has left alone: older than `min_age_s`, younger than `max_age_s`,
    not a command. Before 21.11.2026 a free-text approval ("CB-BAZAAR 0,05
    USDC freigegeben") matched no consumer, stayed in the table and got no
    reply. The minimum age leaves the narrower consumers their five-minute
    turn; the maximum keeps a backlog of old chat out of the filing.
    """
    if not kinds:
        return []
    import psycopg2

    # `?|` is jsonb "has any of these keys" and takes a text[], so the
    # statement is a constant however many kinds a consumer asks for. Building
    # one OR-clause per kind would have been dynamic SQL for no gain.
    sql = """
        UPDATE telegram_inbox SET consumed_by = %s, consumed_at = now()
         WHERE update_id IN (
               SELECT update_id FROM telegram_inbox
                WHERE consumed_by IS NULL AND payload ?| %s
                  {extra}
                ORDER BY ts
                LIMIT %s
                FOR UPDATE SKIP LOCKED)
     RETURNING payload
    """
    extra, params = "", [consumer, list(kinds)]
    if reply_to is not None:
        if not reply_to:
            return []
        extra = ("AND payload->'message'->'reply_to_message'->>'message_id' "
                 "= ANY(%s)")
        params.append([str(int(m)) for m in reply_to])
    elif commands_only:
        extra = "AND payload->'message'->>'text' LIKE '/%%'"
    elif text_prefix:
        extra = "AND upper(ltrim(payload->'message'->>'text')) LIKE %s"
        params.append(text_prefix.upper() + "%")
    elif leftover is not None:
        extra = ("AND payload->'message'->>'text' IS NOT NULL "
                 "AND ltrim(payload->'message'->>'text') NOT LIKE '/%%' "
                 "AND ts < now() - make_interval(secs => %s) "
                 "AND ts > now() - make_interval(secs => %s)")
        params += [int(leftover[0]), int(leftover[1])]
    sql = sql.format(extra=extra)
    params.append(limit)
    conn = psycopg2.connect(DB_DSN)
    try:
        with conn, conn.cursor() as cur:
            cur.execute(sql, tuple(params))
            rows = cur.fetchall()
        return [r[0] for r in rows]
    finally:
        conn.close()


def pending(kinds: list[str] | None = None) -> int:
    """How many unclaimed updates are waiting. For health checks."""
    import psycopg2
    conn = psycopg2.connect(DB_DSN)
    try:
        with conn, conn.cursor() as cur:
            if kinds:
                cur.execute("SELECT count(*) FROM telegram_inbox "
                            "WHERE consumed_by IS NULL AND payload ?| %s", (list(kinds),))
            else:
                cur.execute("SELECT count(*) FROM telegram_inbox WHERE consumed_by IS NULL")
            return int(cur.fetchone()[0])
    finally:
        conn.close()


# ── Check: no button press stays unanswered (ops BOT-ANCHAT-1220) ──

# Presses before the answer log existed have no line in it and are not checked.
CHECK_FROM = "2026-12-20T22:06:00+00:00"   # first minute after the deploy of #1247 (22:05:09Z)
CHECK_WINDOW_H = 26


def unanswered(presses: list[tuple[int, "object", str]], log_lines: list[dict], now,
               limit_s: int = ANSWER_LIMIT_S) -> list[str]:
    """Findings: presses older than `limit_s` without an answer within `limit_s`.

    `presses` are (update_id, ts, data) rows from telegram_inbox, `log_lines`
    the parsed lines of callback_log_path(). A press younger than the limit is not
    a finding yet; an answer that came later than the limit is one.
    """
    import datetime as dt
    answers: dict[int, list] = {}
    for z in log_lines:
        if z.get("answered") and isinstance(z.get("update_id"), int):
            try:
                answers.setdefault(z["update_id"], []).append(dt.datetime.fromisoformat(z["ts"]))
            except (KeyError, TypeError, ValueError):
                continue
    findings = []
    for update_id, ts, data in presses:
        if (now - ts).total_seconds() <= limit_s:
            continue
        # The log stamp is cut to the second, the inbox stamp is not: 2 s slack backwards.
        ok = any(-2 <= (a - ts).total_seconds() <= limit_s for a in answers.get(update_id, []))
        if not ok:
            knopf = "|".join((data or "").split("|")[:2])
            findings.append(f"update {update_id} at {ts.isoformat(timespec='seconds')} "
                            f"({knopf}): no answer within {limit_s}s")
    return findings


def log_start(log_lines: list[dict]):
    """Stamp of the first line in the answer log, 2 s back for the cut seconds; None when empty.

    An empty or missing log is not a start: the check then compares against
    nothing and every press older than the limit is a finding.
    """
    import datetime as dt
    for z in log_lines:
        try:
            return dt.datetime.fromisoformat(z["ts"]) - dt.timedelta(seconds=2)
        except (KeyError, TypeError, ValueError):
            continue
    return None


def _read_log(path: str) -> list[dict]:
    lines = []
    with open(path) as fh:
        for raw in fh:
            try:
                lines.append(json.loads(raw))
            except ValueError:
                continue
    return lines


def check_unanswered() -> int:
    """Exit 0 clean, 1 with findings printed, 2 when the inbox cannot be read."""
    import datetime as dt
    import psycopg2
    now = dt.datetime.now(dt.timezone.utc)
    start = max(now - dt.timedelta(hours=CHECK_WINDOW_H), dt.datetime.fromisoformat(CHECK_FROM))
    try:
        conn = psycopg2.connect(DB_DSN)
        try:
            with conn, conn.cursor() as cur:
                cur.execute("SELECT update_id, ts, payload->'callback_query'->>'data' "
                            "FROM telegram_inbox WHERE payload ? 'callback_query' AND ts >= %s "
                            "ORDER BY ts", (start,))
                presses = cur.fetchall()
        finally:
            conn.close()
    except Exception as e:
        print(f"telegram_inbox not readable: {type(e).__name__}")
        return 2
    path = callback_log_path()
    try:
        log_lines = _read_log(path) if presses else []
    except OSError as e:
        print(f"{len(presses)} presses since {start.isoformat(timespec='minutes')}, "
              f"answer log not readable: {type(e).__name__}")
        return 1
    erste = log_start(log_lines)
    if erste and erste > start:
        # Presses before the log's first line could not be logged at all: the
        # webhook had no writable path until 21.12.2026 (ops BOT-ANCHAT-1220).
        start = erste
        presses = [p for p in presses if p[1] >= start]
    findings = unanswered(presses, log_lines, now)
    print(f"{len(presses)} presses since {start.isoformat(timespec='minutes')}, "
          f"{len(findings)} without an answer within {ANSWER_LIMIT_S}s")
    for f in findings:
        print("  " + f)
    return 1 if findings else 0


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["--unbeantwortet"]:
        sys.exit(check_unanswered())
    print("usage: python -m app.telegram_inbox --unbeantwortet")
    sys.exit(2)
