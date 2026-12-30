"""Change subscriptions for an agent's own DID (ops ADOPT-1-WATCH).

The adoption analysis of 2026-12-06 found two callers, llmrt-agent/1.0 and a
Python-urllib client, reading the same own DID publicly every day for 28 to 31
days. They poll because nothing tells them. This module tells them: a
registered agent subscribes with its API key, and is told when the trust
score, a credential or the revocation status of the DID its key is bound to
changes. Only its own DID; a key cannot watch anybody else.

Why a watcher and not the CAEP emitters. `app/caep.py` already stores events,
but only `trust_score_change` ever reaches the table: the revocation path
inserts `agent_revoked`, which the table's CHECK constraint refuses (the
insert is swallowed), and nothing emits for credentials. Measured 2026-12-06:
363 rows, all trust_score_change. So the watcher reads the three sources
directly, every RUN_INTERVAL_MIN minutes, and compares against the last value
it saw (`agent_watch_state`). The routes sit under /caep/ next to the existing
pull endpoints and are declared in the same agent-card extension.

Rules this module keeps:

- A source that fails produces no change. The DID is skipped for the run, its
  last value stays, and no subscription is touched. "Could not read" is never
  turned into "changed" or into "unchanged and fine": the heartbeat says
  `degraded` and names how many DIDs were skipped (CLAUDE.md, "Kein
  Rückfallwert in der erlaubenden Richtung"). Only named exceptions are
  caught.
- No subscription is ever deleted here. Deletion is the owner's DELETE call.
  Persistent delivery failure disables a subscription and says why; the row
  and its changes stay readable.
- A webhook target passes app/egress.py: https only, every resolved address
  public, connection pinned to the checked address, no redirects, timeout.
- Each change is attempted at most 1 + MAX_RETRIES times, one attempt per run,
  so the run interval is the backoff. After DISABLE_AFTER changes in a row
  that could not be delivered, the subscription is disabled.
- The HMAC secret is shown once, at creation. At rest it is Fernet
  ciphertext under a key derived from NONCE_SECRET, the same pattern as
  app/linkedin_oauth.py: a database dump alone does not carry it.
"""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import hmac
import json
import logging
import os
import pathlib
import secrets
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

logger = logging.getLogger("agent_watch")

KINDS = ("trust_score", "credential", "revocation")

# A score moves with time decay by hundredths a day. Reporting every hundredth
# would turn the webhook into a ticker; a change is a step of at least one
# point against the value last reported, or a change of grade or of withheld.
SCORE_STEP = 1.0

# Delivery. One attempt per run, so a change is tried for up to
# (1 + MAX_RETRIES) * RUN_INTERVAL_MIN = 40 minutes before it is given up.
MAX_RETRIES = 3
# Three changes in a row given up -> the subscription is disabled. One dead
# change can be a receiver deploy; three in a row is a receiver that is gone.
DISABLE_AFTER = 3
DELIVERY_TIMEOUT_S = 5.0
RUN_INTERVAL_MIN = 10
DELIVERIES_PER_RUN = 50

MAX_SUBSCRIPTIONS_PER_DID = 5
CHANGES_RETENTION_DAYS = 90
POLL_LIMIT_MAX = 200
SIGNATURE_TOLERANCE_S = 300

SIGNATURE_HEADER = "X-MolTrust-Signature"
EVENT_ID_HEADER = "X-MolTrust-Event-Id"
SUBSCRIPTION_HEADER = "X-MolTrust-Subscription"
USER_AGENT = "MolTrust-Webhook/1.0 (+https://api.moltrust.ch/llms.txt)"
EVENT_TYPE = "moltrust.did.change"
TEST_EVENT_TYPE = "moltrust.did.change.test"

BASE = pathlib.Path(__file__).resolve().parents[1]
# Under logs/, because that is the one directory the moltstack.service sandbox
# lets the API write (ProtectSystem=strict, ProtectHome=read-only,
# ReadWritePaths=.../logs). The first run on 2026-12-06 18:26Z tried data/ and
# got "Read-only file system". logrotate takes logs/*.log only, not this file.
HEARTBEAT = BASE / "logs" / "agent_watch_heartbeat.json"


class SourceUnavailable(Exception):
    """A source for a DID could not be read; nothing about it is concluded."""


def _db_errors() -> tuple:
    try:
        import asyncpg
    except ImportError:  # the unit job installs no driver
        return ()
    return (asyncpg.PostgresError, asyncpg.InterfaceError)


SOURCE_ERRORS = _db_errors() + (OSError, asyncio.TimeoutError, ConnectionError)


# ── secrets and signatures ─────────────────────────────────────────────────

def _fernet():
    from cryptography.fernet import Fernet
    secret = os.getenv("NONCE_SECRET")
    if not secret:
        raise RuntimeError("NONCE_SECRET not set — cannot open the webhook secret store")
    key = base64.urlsafe_b64encode(
        hashlib.sha256(b"moltrust-agent-watch-secret-v1:" + secret.encode()).digest())
    return Fernet(key)


def new_secret() -> str:
    # Hex on purpose. The response filter in app/main.py (SENSITIVE_PATTERNS)
    # redacts Stripe-style `whsec_...` values and any 40-character base64 run,
    # so a base64 secret came back as "[REDACTED]" in the one answer that shows
    # it (CI, 2026-12-06). 64 hex characters match none of the patterns.
    return "mtws_" + secrets.token_hex(32)


def encrypt_secret(secret: str) -> bytes:
    return _fernet().encrypt(secret.encode())


def decrypt_secret(blob: bytes) -> str:
    return _fernet().decrypt(bytes(blob)).decode()


def sign(secret: str, body: bytes, ts: int) -> str:
    """`t=<unix>,v1=<hex HMAC-SHA256 over "<t>." + body>`."""
    mac = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


def verify_signature(secret: str, body: bytes, header: str, now: int,
                     tolerance: int = SIGNATURE_TOLERANCE_S) -> bool:
    """What a receiver does. Kept here so the docs and the tests use one rule."""
    try:
        parts = dict(p.split("=", 1) for p in header.split(","))
        ts = int(parts["t"])
        given = parts["v1"]
    except (ValueError, KeyError):
        return False
    if abs(now - ts) > tolerance:
        return False
    want = sign(secret, body, ts).split("v1=", 1)[1]
    return hmac.compare_digest(want, given)


# ── observation ─────────────────────────────────────────────────────────────

def _iso(v) -> str | None:
    if v is None:
        return None
    return v.isoformat() if hasattr(v, "isoformat") else str(v)


def _naive_utc(now: dt.datetime) -> dt.datetime:
    return now.astimezone(dt.timezone.utc).replace(tzinfo=None) if now.tzinfo else now


async def _default_score(did: str, conn) -> dict:
    from app.swarm.trust_score import compute_phase2_score
    return await compute_phase2_score(did, conn)


def _grade(score) -> str:
    from app.swarm.trust_score import score_to_grade
    return score_to_grade(score)


async def observe(conn, did: str, now: dt.datetime,
                  score_fn: Callable[[str, Any], Awaitable[dict]] | None = None,
                  grade_fn: Callable[[Any], str] | None = None) -> dict:
    """Current value per (kind, subject) for `did`. Raises SourceUnavailable.

    revocation  {revoked, at, reason}, the same reading as app/revocation.py
    credential  one entry per credential id: {type, status, expires_at},
                status valid | revoked | expired. For a credential of MoltGuard
                only once it is revoked, with expires_at null
    trust_score {score, grade, withheld}; a revoked DID reads 0.0 / REVOKED,
                as /skill/trust-score answers for it
    """
    score_fn = score_fn or _default_score
    grade_fn = grade_fn or _grade
    try:
        agent = await conn.fetchrow(
            "SELECT revoked_at, revocation_reason FROM agents WHERE did = $1", did)
        if agent is None:
            # Not "not revoked": a DID we cannot find is a DID we cannot judge.
            raise SourceUnavailable("agent row not found")
        # A credential of MoltGuard is stored nowhere and appears once it is
        # revoked, under its entry in the status list.
        creds = await conn.fetch(
            "SELECT id::text AS id, credential_type, expires_at, revoked FROM credentials "
            "WHERE subject_did = $1 UNION ALL "
            "SELECT 'status-lists/revocation/' || list_no || '#' || idx, credential_type, NULL, TRUE "
            "FROM credential_revocations WHERE subject_did = $1 AND credential_id IS NULL "
            "ORDER BY 1", did)
        revoked = agent["revoked_at"] is not None
        if revoked:
            score = {"score": 0.0, "grade": "REVOKED", "withheld": False}
        else:
            r = await score_fn(did, conn)
            if r is None or "score" not in r:
                raise SourceUnavailable("trust score returned no result")
            if r.get("withheld_reason") == "violations_unreadable":
                # Withheld by a failed query, not by anything the agent did.
                raise SourceUnavailable("violations not readable")
            s = r["score"]
            score = {"score": None if s is None else round(float(s), 2),
                     "grade": grade_fn(s),
                     "withheld": bool(r.get("withheld", s is None))}
    except SOURCE_ERRORS as exc:
        raise SourceUnavailable(f"{type(exc).__name__}") from exc

    naive_now = _naive_utc(now)
    values: dict[tuple[str, str], Any] = {
        ("revocation", ""): {"revoked": revoked, "at": _iso(agent["revoked_at"]),
                             "reason": agent["revocation_reason"] if revoked else None},
        ("trust_score", ""): score,
    }
    for c in creds:
        exp = c["expires_at"]
        if c["revoked"]:
            status = "revoked"
        elif exp is not None and _naive_utc(exp) < naive_now:
            status = "expired"
        else:
            status = "valid"
        values[("credential", str(c["id"]))] = {
            "type": c["credential_type"], "status": status, "expires_at": _iso(exp)}
    return values


def _score_changed(old: dict | None, new: dict) -> bool:
    if old is None:
        return True
    if old.get("withheld") != new.get("withheld") or old.get("grade") != new.get("grade"):
        return True
    a, b = old.get("score"), new.get("score")
    if (a is None) != (b is None):
        return True
    return a is not None and abs(b - a) >= SCORE_STEP


def diff(previous: dict, current: dict) -> list[tuple[str, str, Any, Any]]:
    """(kind, subject, old, new) for every change from `previous` to `current`.

    A credential that disappears from the table is a change to `None`. Below
    SCORE_STEP the trust score counts as unchanged, and the caller keeps the
    previous value, so slow drift is reported once it adds up to a step.
    """
    out = []
    for key in sorted(set(previous) | set(current)):
        kind, subject = key
        old, new = previous.get(key), current.get(key)
        if kind == "trust_score":
            if new is not None and _score_changed(old, new):
                out.append((kind, subject, old, new))
        elif old != new:
            out.append((kind, subject, old, new))
    return out


# ── delivery ───────────────────────────────────────────────────────────────

def payload(change: dict, subscription_id: str, event_type: str = EVENT_TYPE) -> dict:
    return {
        "type": event_type,
        "subscription_id": subscription_id,
        "change_id": change["id"],
        "did": change["did"],
        "kind": change["kind"],
        "subject": change["subject"] or None,
        "old": change["old_value"],
        "new": change["new_value"],
        "observed_at": _iso(change["observed_at"]),
    }


def encode(body: dict) -> bytes:
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


@dataclass
class Attempt:
    ok: bool
    status: str  # "200", "405", "refused: ...", "failed: ...", "secret unreadable"


def _egress_post(url, body, headers):
    from app import egress
    return egress.post(url, body, headers=headers, timeout=DELIVERY_TIMEOUT_S,
                       user_agent=USER_AGENT)


async def attempt(sub: dict, body: dict, now: dt.datetime, post_fn=None) -> Attempt:
    """One POST of `body` to the subscription's webhook. Never raises for
    anything the receiver or the network does; the outcome is the Attempt."""
    from cryptography.fernet import InvalidToken
    from app import egress
    post_fn = post_fn or _egress_post
    try:
        secret = decrypt_secret(sub["secret_enc"])
    except (InvalidToken, RuntimeError, TypeError):
        return Attempt(False, "secret unreadable")
    raw = encode(body)
    headers = {
        SIGNATURE_HEADER: sign(secret, raw, int(now.timestamp())),
        EVENT_ID_HEADER: f"chg_{body['change_id']}",
        SUBSCRIPTION_HEADER: sub["id"],
    }
    try:
        resp = await asyncio.to_thread(post_fn, sub["webhook_url"], raw, headers)
    except egress.EgressRefused as exc:
        return Attempt(False, f"refused: {exc}"[:200])
    except egress.EgressFailed as exc:
        return Attempt(False, f"failed: {exc}"[:200])
    return Attempt(200 <= resp.status < 300, str(resp.status))


def next_state(sub: dict, change_id: int, result: Attempt, now: dt.datetime) -> dict:
    """The subscription fields after one attempt on change `change_id`.

    `advance` says whether the cursor moved past the change (delivered, or
    given up after MAX_RETRIES retries).
    """
    st = {k: sub[k] for k in ("delivered_through", "head_attempts",
                              "consecutive_failures", "active",
                              "disabled_at", "disabled_reason")}
    st["last_delivery_at"] = now
    st["last_delivery_status"] = result.status
    if result.ok:
        st.update(delivered_through=change_id, head_attempts=0, consecutive_failures=0)
        st["advance"] = True
        return st
    st["head_attempts"] += 1
    st["advance"] = False
    if st["head_attempts"] > MAX_RETRIES:
        st.update(delivered_through=change_id, head_attempts=0)
        st["consecutive_failures"] += 1
        st["advance"] = True
        if st["consecutive_failures"] >= DISABLE_AFTER:
            st.update(active=False, disabled_at=now,
                      disabled_reason=(f"{DISABLE_AFTER} changes in a row could not be "
                                       f"delivered after {1 + MAX_RETRIES} attempts each; "
                                       f"last: {result.status}"[:300]))
    return st


# ── storage ────────────────────────────────────────────────────────────────

# The subscription columns are spelled out in each query below, literal SQL
# only, so no query is assembled from strings.


class Store:
    """The SQL. Tests replace it with an in-memory store of the same shape."""

    def __init__(self, conn):
        self.conn = conn

    async def watched_dids(self) -> list[str]:
        rows = await self.conn.fetch(
            "SELECT DISTINCT did FROM agent_watch_subscriptions WHERE active ORDER BY did")
        return [r["did"] for r in rows]

    async def state(self, did: str) -> dict:
        rows = await self.conn.fetch(
            "SELECT kind, subject, value FROM agent_watch_state WHERE did = $1", did)
        return {(r["kind"], r["subject"]): _json(r["value"]) for r in rows}

    async def replace_state(self, did: str, values: dict, now: dt.datetime) -> None:
        async with self.conn.transaction():
            await self.conn.execute("DELETE FROM agent_watch_state WHERE did = $1", did)
            for (kind, subject), v in values.items():
                await self.conn.execute(
                    "INSERT INTO agent_watch_state (did, kind, subject, value, observed_at) "
                    "VALUES ($1, $2, $3, $4::jsonb, $5)", did, kind, subject, json.dumps(v), now)

    async def record(self, did: str, changes: list, now: dt.datetime) -> None:
        async with self.conn.transaction():
            for kind, subject, old, new in changes:
                await self.conn.execute(
                    "INSERT INTO agent_watch_changes (did, kind, subject, old_value, new_value, "
                    "observed_at) VALUES ($1, $2, $3, $4::jsonb, $5::jsonb, $6)",
                    did, kind, subject, json.dumps(old), json.dumps(new), now)
                if new is None:
                    await self.conn.execute(
                        "DELETE FROM agent_watch_state WHERE did = $1 AND kind = $2 "
                        "AND subject = $3", did, kind, subject)
                else:
                    await self.conn.execute(
                        "INSERT INTO agent_watch_state (did, kind, subject, value, observed_at) "
                        "VALUES ($1, $2, $3, $4::jsonb, $5) ON CONFLICT (did, kind, subject) "
                        "DO UPDATE SET value = EXCLUDED.value, observed_at = EXCLUDED.observed_at",
                        did, kind, subject, json.dumps(new), now)

    async def touch(self, did: str, now: dt.datetime) -> None:
        """The DID was read and nothing changed: say when."""
        await self.conn.execute(
            "UPDATE agent_watch_state SET observed_at = $2 WHERE did = $1", did, now)

    async def webhook_subscriptions(self) -> list[dict]:
        rows = await self.conn.fetch(
            "SELECT id, did, webhook_url, secret_enc, kinds, active, created_at, "
            "delivered_through, head_attempts, consecutive_failures, last_delivery_at, "
            "last_delivery_status, disabled_at, disabled_reason FROM agent_watch_subscriptions "
            "WHERE active AND webhook_url IS NOT NULL ORDER BY created_at")
        return [dict(r) for r in rows]

    async def pending(self, sub: dict, limit: int) -> list[dict]:
        rows = await self.conn.fetch(
            "SELECT id, did, kind, subject, old_value, new_value, observed_at "
            "FROM agent_watch_changes WHERE did = $1 AND id > $2 AND kind = ANY($3::text[]) "
            "ORDER BY id LIMIT $4", sub["did"], sub["delivered_through"], list(sub["kinds"]), limit)
        return [_change(r) for r in rows]

    async def save_delivery(self, sub_id: str, st: dict) -> None:
        await self.conn.execute(
            "UPDATE agent_watch_subscriptions SET delivered_through = $2, head_attempts = $3, "
            "consecutive_failures = $4, active = $5, disabled_at = $6, disabled_reason = $7, "
            "last_delivery_at = $8, last_delivery_status = $9 WHERE id = $1",
            sub_id, st["delivered_through"], st["head_attempts"], st["consecutive_failures"],
            st["active"], st["disabled_at"], st["disabled_reason"], st["last_delivery_at"],
            st["last_delivery_status"])

    async def prune(self, now: dt.datetime) -> None:
        # Old changes only. Subscriptions are never removed here.
        await self.conn.execute(
            "DELETE FROM agent_watch_changes WHERE observed_at < $1",
            now - dt.timedelta(days=CHANGES_RETENTION_DAYS))


def _json(v):
    return json.loads(v) if isinstance(v, str) else v


def _change(r) -> dict:
    d = dict(r)
    d["old_value"], d["new_value"] = _json(d["old_value"]), _json(d["new_value"])
    return d


# ── one run ────────────────────────────────────────────────────────────────

@dataclass
class RunResult:
    status: str = "ok"           # ok | degraded | error
    watched: int = 0
    observed: int = 0
    baselines: int = 0
    changes: int = 0
    skipped: list = field(default_factory=list)   # (did, reason)
    delivered: int = 0
    failed_attempts: int = 0
    disabled: int = 0
    reason: str = ""

    def detail(self) -> str:
        if self.status == "error":
            return f"run not done: {self.reason}"
        if not self.watched:
            return "no active subscriptions"
        s = (f"{self.observed}/{self.watched} DIDs read, {self.baselines} baselines, "
             f"{self.changes} changes, {self.delivered} delivered, "
             f"{self.failed_attempts} failed attempts, {self.disabled} disabled")
        if self.skipped:
            reasons = sorted({r for _, r in self.skipped})
            s += f"; source unavailable for {len(self.skipped)} DIDs ({', '.join(reasons)})"
        return s


async def watch_did(store, conn, did: str, now: dt.datetime, result: RunResult,
                    score_fn=None, grade_fn=None) -> None:
    try:
        current = await observe(conn, did, now, score_fn=score_fn, grade_fn=grade_fn)
    except SourceUnavailable as exc:
        result.skipped.append((did, str(exc)))
        return
    previous = await store.state(did)
    result.observed += 1
    if not previous:
        await store.replace_state(did, current, now)
        result.baselines += 1
        return
    changes = diff(previous, current)
    if changes:
        await store.record(did, changes, now)
        result.changes += len(changes)
    else:
        await store.touch(did, now)


async def deliver_all(store, now: dt.datetime, result: RunResult, post_fn=None) -> None:
    for sub in await store.webhook_subscriptions():
        for change in await store.pending(sub, DELIVERIES_PER_RUN):
            outcome = await attempt(sub, payload(change, sub["id"]), now, post_fn=post_fn)
            st = next_state(sub, change["id"], outcome, now)
            await store.save_delivery(sub["id"], st)
            sub.update({k: v for k, v in st.items() if k != "advance"})
            if outcome.ok:
                result.delivered += 1
                continue
            result.failed_attempts += 1
            if not st["active"]:
                result.disabled += 1
            break  # one attempt per change per run; the next run is the backoff


async def run_once(pool, now: dt.datetime | None = None, *, store_factory=Store,
                   score_fn=None, grade_fn=None, post_fn=None,
                   heartbeat: pathlib.Path | None = HEARTBEAT) -> RunResult:
    now = now or dt.datetime.now(dt.timezone.utc)
    result = RunResult()
    if pool is None:
        result.status, result.reason = "error", "database pool not ready"
        write_heartbeat(result, now, heartbeat)
        return result
    try:
        async with pool.acquire() as conn:
            store = store_factory(conn)
            dids = await store.watched_dids()
            result.watched = len(dids)
            for did in dids:
                await watch_did(store, conn, did, now, result, score_fn, grade_fn)
            await deliver_all(store, now, result, post_fn)
            await store.prune(now)
    except SOURCE_ERRORS as exc:
        result.status, result.reason = "error", f"database: {type(exc).__name__}"
        write_heartbeat(result, now, heartbeat)
        return result
    if result.skipped:
        result.status = "degraded"
    write_heartbeat(result, now, heartbeat)
    return result


def write_heartbeat(result: RunResult, now: dt.datetime, path: pathlib.Path | None) -> None:
    line = f"{result.status}: {result.detail()}"
    (logger.info if result.status == "ok" else logger.warning)("agent_watch %s", line)
    if path is None:
        return
    doc = {"timestamp": now.isoformat(), "status": result.status, "detail": result.detail()}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, sort_keys=True) + "\n")
        tmp.replace(path)
    except OSError as exc:
        logger.error("agent_watch heartbeat not written: %s", exc)


# ── subscription management (used by the routes) ───────────────────────────

def public_view(row: dict) -> dict:
    """A subscription as its owner sees it. Never the secret."""
    return {
        "id": row["id"],
        "did": row["did"],
        "delivery": "webhook" if row["webhook_url"] else "poll",
        "webhook_url": row["webhook_url"],
        "kinds": list(row["kinds"]),
        "active": row["active"],
        "created_at": _iso(row["created_at"]),
        "last_delivery_at": _iso(row["last_delivery_at"]),
        "last_delivery_status": row["last_delivery_status"],
        "consecutive_failures": row["consecutive_failures"],
        "disabled_at": _iso(row["disabled_at"]),
        "disabled_reason": row["disabled_reason"],
    }


async def list_for_did(conn, did: str) -> list[dict]:
    rows = await conn.fetch(
        "SELECT id, did, webhook_url, secret_enc, kinds, active, created_at, delivered_through, "
        "head_attempts, consecutive_failures, last_delivery_at, last_delivery_status, "
        "disabled_at, disabled_reason FROM agent_watch_subscriptions WHERE did = $1 "
        "ORDER BY created_at", did)
    return [public_view(dict(r)) for r in rows]


async def count_for_did(conn, did: str) -> int:
    return await conn.fetchval(
        "SELECT count(*) FROM agent_watch_subscriptions WHERE did = $1", did)


async def create(conn, did: str, webhook_url: str | None, kinds: list[str]) -> tuple[dict, str | None]:
    """Insert a subscription; returns (row, clear secret or None)."""
    secret = new_secret() if webhook_url else None
    row = await conn.fetchrow(
        "INSERT INTO agent_watch_subscriptions (did, webhook_url, secret_enc, kinds, "
        "delivered_through) VALUES ($1, $2, $3, $4::text[], "
        "(SELECT coalesce(max(id), 0) FROM agent_watch_changes)) RETURNING id, did, "
        "webhook_url, secret_enc, kinds, active, created_at, delivered_through, head_attempts, "
        "consecutive_failures, last_delivery_at, last_delivery_status, disabled_at, "
        "disabled_reason",
        did, webhook_url, encrypt_secret(secret) if secret else None, kinds)
    return dict(row), secret


async def get_own(conn, did: str, sub_id: str) -> dict | None:
    row = await conn.fetchrow(
        "SELECT id, did, webhook_url, secret_enc, kinds, active, created_at, delivered_through, "
        "head_attempts, consecutive_failures, last_delivery_at, last_delivery_status, "
        "disabled_at, disabled_reason FROM agent_watch_subscriptions "
        "WHERE id = $1 AND did = $2", sub_id, did)
    return dict(row) if row else None


async def delete_own(conn, did: str, sub_id: str) -> bool:
    status = await conn.execute(
        "DELETE FROM agent_watch_subscriptions WHERE id = $1 AND did = $2", sub_id, did)
    return isinstance(status, str) and status.endswith(" 1")


async def changes_since(conn, did: str, since: dt.datetime, limit: int) -> tuple[list[dict], bool]:
    rows = await conn.fetch(
        "SELECT id, did, kind, subject, old_value, new_value, observed_at "
        "FROM agent_watch_changes WHERE did = $1 AND observed_at > $2 ORDER BY id LIMIT $3",
        did, since, limit + 1)
    out = [_change(r) for r in rows]
    return out[:limit], len(out) > limit


async def last_observed(conn, did: str):
    return await conn.fetchval(
        "SELECT max(observed_at) FROM agent_watch_state WHERE did = $1", did)
