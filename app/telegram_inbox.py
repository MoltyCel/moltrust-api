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


def acknowledge_callback(update: dict) -> None:
    """Answer a button press inside the webhook request, not later.

    Telegram invalidates a callback id in about thirty seconds. The consumer
    runs minutes afterwards, so answering there left the button spinning
    forever and the person pressing it with no idea whether anything happened —
    observed on 2026-09-22, pressed at 13:03 and read at 14:05.

    Two calls: answerCallbackQuery stops the spinner, editMessageReplyMarkup
    replaces the keyboard with what was chosen so the message itself records
    the decision. Both are best-effort; neither may cost the 200.
    """
    cq = update.get("callback_query") or {}
    data, cq_id = cq.get("data") or "", cq.get("id")
    if not cq_id or not data.startswith(("rr|", "ma|")):
        return
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        logger.warning("callback arrived but TELEGRAM_BOT_TOKEN is unset")
        return
    verb = data.split("|")[1] if "|" in data else ""
    label = {"post": "\u2705 Freigegeben", "drop": "\U0001f5d1 Verworfen"}.get(verb)
    # Mail drafts (agents/mail_agent.py): the keyboard goes dead on the first
    # press, so a draft cannot be approved twice from the same message.
    if data.startswith("ma|"):
        label = {"send": "\u2705 Freigegeben", "drop": "\U0001f5d1 Verworfen",
                 "edit": "\u270d\ufe0f \u00c4nderung angefragt", "later": "\u23f0 Sp\u00e4ter",
                 "wrong": "\u2753 Fehleinordnung vermerkt"}.get(verb)
    # The reason keys under a discard (ops CM6, agents/reply_radar.py).
    if verb == "why-frei":
        label = "\u270d\ufe0f Freitext"
    elif verb.startswith("why-"):
        label = "\u2714\ufe0f Grund festgehalten"
    if not label:
        return

    import requests
    try:
        requests.post(TELEGRAM_API.format(token=token, method="answerCallbackQuery"),
                      data={"callback_query_id": cq_id, "text": label},
                      timeout=ACK_TIMEOUT)
    except Exception as e:
        logger.warning("answerCallbackQuery failed: %s", type(e).__name__)

    msg = cq.get("message") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    message_id = msg.get("message_id")
    if not chat_id or not message_id:
        return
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
