"""One outcome per charged call, one execution per Idempotency-Key
(ops FIX-API-WIEDERHOLUNG-1225).

Until 25.12.2026 a caller who lost the answer of a priced route and sent the
request again was charged and served twice (17 of 21 routes) or read a 409
without the first result (the other four). A charge whose call never ran, after
a lost commit acknowledgement or a killed process, stayed. Measured in
moltrust-security, ops/x402-selbsttest-api-1224.

Every charge now has a row in credit_calls, written in the transaction of the
charge (app/credit_charge.py), and that row gets an outcome: done, void with the
charge given back, or unknown. `sweep` closes what a stopped process left open.

With an `Idempotency-Key` header the row also keeps what the handler returned,
for KEEP_HOURS, per caller and route:

- same key, same request: the kept answer, no charge, no second run
- same key, other request (method, path, query or body): 409
- same key while the first call still runs: wait for its answer, then 409
- first call refused or failed: nothing is kept, the key is free again
- the process ended inside a handler that writes: whether it wrote is unknown,
  so it is not run again. 409, and the charge is given back.

Header, key form, 24 hours and error codes follow
docs/specs/2026-05-18_credit-middleware-idempotency-SPEC.md. Two points differ,
because a repeated request must not run a second time: a request that comes while
the first one runs waits for the answer before it reads 409, and an interrupted
handler that writes is not run again (the spec repeats it without a charge). Free
calls are covered too.

The answer is recorded around the endpoint function (`PaidRoute`), not in the
middleware: the only moment without a record is then the function itself. A
replay takes the same way as the first call, so the key check, the response
model and the outbound filter apply to it as well.

One uvicorn process serves the API, so "is this call still running" is a
question to `_live` and to the runner id in the row.

Invariant: docs/invariants/c-charge-has-an-outcome.yaml.
"""
from __future__ import annotations

import asyncio
import contextvars
import functools
import hashlib
import inspect
import json
import logging
import os
import re
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from app import credit_charge
from app import credits as _credits
from app.api_key_store import stored_form
from app.free_tier import FREE_TIER_ENDPOINTS

logger = logging.getLogger("moltrust.paid_calls")

HEADER = "Idempotency-Key"
REPLAYED_HEADER = "Idempotency-Replayed"
KEEP_HOURS = 24
# How long a second request waits for the first one with the same key. Below the
# 60 seconds after which nginx gives up on us.
WAIT_SECONDS = 20
SWEEP_MINUTES = 5
# A larger answer is not kept, the retry reads 409 idempotency_no_replay. The
# largest of a priced route is /anchors/batch with 1000 hashes and their proofs,
# about 1 MB.
MAX_ANSWER_BYTES = 2 * 1024 * 1024
# Rows of another process are left alone for this long by the sweep, in case a
# second one is running against the same database.
OTHER_RUNNER_GRACE_SECONDS = 120

REGISTER = "POST /identity/register"
# Reading and verifying: running one of these again changes nothing.
REPEATABLE = FREE_TIER_ENDPOINTS

RUNNER = uuid.uuid4().hex
_KEY_RE = re.compile(r"[A-Za-z0-9._:-]{1,255}")
_SCHEMA = Path(__file__).resolve().parent.parent / "migrations" / "2026-12-25_credit_calls.sql"
_ROW = ("SELECT call_id, did, ref, cost, charge_tx, refund_tx, state, runner, started_at, "
        "fingerprint, answer, extract(epoch FROM now() - created_at)::float8 AS age "
        "FROM credit_calls ")

_live: dict[str, asyncio.Event] = {}
_current: contextvars.ContextVar["Call | None"] = contextvars.ContextVar("paid_call", default=None)


class Call:
    """One request to a priced route by a caller we know."""

    def __init__(self, did: str | None):
        self.id = uuid.uuid4()
        self.did = did
        self.tracked = False      # credit_calls has a row for it
        self.recorded = False     # that row says done
        self.charging = False     # a charge was tried and may have been committed
        self.replay: dict | None = None
        self.replay_age = 0
        self._material = b""      # caller, route and key; never stored

    def _digest(self, label: bytes) -> "hashlib._Hash":
        return hashlib.sha256(label + b"\0" + self._material)

    @property
    def idem_hash(self) -> str:
        return self._digest(b"credit_calls id").hexdigest()

    def seal(self, plain: bytes) -> bytes:
        nonce = os.urandom(12)
        return nonce + AESGCM(self._digest(b"credit_calls answer").digest()).encrypt(
            nonce, plain, None)

    def unseal(self, sealed: bytes) -> bytes:
        return AESGCM(self._digest(b"credit_calls answer").digest()).decrypt(
            sealed[:12], sealed[12:], None)


@contextmanager
def current(call: Call):
    """`call` is the running one, here and in the endpoint below."""
    done = _live[str(call.id)] = asyncio.Event()
    token = _current.set(call)
    try:
        yield
    finally:
        _current.reset(token)
        _live.pop(str(call.id), None)
        done.set()


async def ensure_table(conn) -> None:
    await conn.execute(_SCHEMA.read_text(encoding="utf-8"))


# ------------------------------------------------------------------- the key

def _refusal(status: int, code: str, detail: str, **headers: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": code, "detail": detail},
                        headers=headers or None)


def _fingerprint(method: str, path: str, query: str, body: bytes) -> str:
    """What makes two requests the same one. JSON counts by content: a client that
    writes the same body with other spaces or another order repeats its request."""
    try:
        body = json.dumps(json.loads(body), sort_keys=True).encode()
    except (ValueError, RecursionError):
        pass  # no JSON, compared byte by byte
    return hashlib.sha256(json.dumps(
        [method, path, query, hashlib.sha256(body).hexdigest()]).encode()).hexdigest()


async def begin(pool, request, call: Call, api_key: str, max_body: int) -> Response | None:
    """Read the Idempotency-Key and claim it. The answer to give instead, or None
    when the request goes on: as a new call, or as a replay (`call.replay`)."""
    key = request.headers.get(HEADER)
    if key is None:
        return None
    if not _KEY_RE.fullmatch(key):
        return _refusal(400, "invalid_idempotency_key",
                        f"{HEADER} takes 1 to 255 letters, digits and . _ : - characters. "
                        "Nothing was run or charged.")
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > max_body:
        return None  # body_size_limit_middleware answers 413
    method, path = request.method, request.url.path
    ref = _credits.resolve_endpoint_key(method, path)
    # A registration turns a key without an agent into a key with one. The
    # retry has to find the first call, so it is filed under the key.
    owner = "key:" + stored_form(api_key) if ref == REGISTER else str(call.did)
    call._material = "\0".join((owner, ref, key)).encode()
    fingerprint = _fingerprint(method, path, request.url.query, await request.body())
    try:
        return await _claim(pool, call, ref, fingerprint)
    except Exception as e:  # noqa: BLE001 - class only, the text can carry a connection string
        logger.error("idempotency claim failed on %s: %s", ref, type(e).__name__)
        return _refusal(503, "idempotency_unavailable",
                        f"The {HEADER} could not be checked. Nothing was run or charged by this "
                        "request; send it again with the same key.", **{"Retry-After": "5"})


async def _claim(pool, call: Call, ref: str, fingerprint: str) -> Response | None:
    give_up = time.monotonic() + WAIT_SECONDS
    while True:
        async with pool.acquire() as conn, conn.transaction():
            if await conn.fetchval(
                    "INSERT INTO credit_calls (call_id, did, ref, runner, idem_hash, fingerprint) "
                    "VALUES ($1, $2, $3, $4, $5, $6) "
                    "ON CONFLICT (idem_hash) WHERE idem_hash IS NOT NULL DO NOTHING RETURNING 1",
                    call.id, call.did, ref, RUNNER, call.idem_hash, fingerprint):
                call.tracked = True
                return None
            row = await conn.fetchrow(_ROW + "WHERE idem_hash = $1 FOR UPDATE", call.idem_hash)
            if row is None:
                continue  # given free since the insert
            running = _live.get(str(row["call_id"]))
            state = row["state"]
            if state == "open" and running is None:
                state = await _settle(conn, row)
                if state == "void":
                    continue
            if state != "open" and row["age"] > KEEP_HOURS * 3600:
                await _forget(conn, row["call_id"])
                continue
            if row["fingerprint"] != fingerprint:
                return _refusal(409, "idempotency_key_reused",
                                f"This {HEADER} was used on this route for a different request "
                                "(method, path, query or body). Nothing was run or charged. "
                                "Use a new key for a new request.")
            if state == "unknown":
                return _refusal(409, "idempotency_outcome_unknown",
                                f"The first call with this {HEADER} was interrupted while it ran. "
                                "It may have written, so it is not run again. Look whether its "
                                "result exists, and use a new key to run it again.")
            if state == "done":
                if row["answer"] is None:
                    return _refusal(409, "idempotency_no_replay",
                                    f"The first call with this {HEADER} succeeded, its answer "
                                    "could not be kept. Nothing was run or charged again.")
                call.replay = json.loads(call.unseal(row["answer"]))
                call.replay_age = int(row["age"])
                return None
        left = give_up - time.monotonic()
        if left <= 0:
            return _refusal(409, "idempotency_in_progress",
                            f"The first call with this {HEADER} is still running. Nothing was run "
                            "or charged by this request; send it again for the answer.",
                            **{"Retry-After": "5"})
        try:
            await asyncio.wait_for(running.wait(), left)
        except asyncio.TimeoutError:
            pass


def mark_replayed(call: Call, response: Response) -> Response:
    response.headers[REPLAYED_HEADER] = "true"
    response.headers["Age"] = str(call.replay_age)
    return response


# ------------------------------------------------------------ charge and outcome

async def charge(pool, call: Call, cost: int, ref: str) -> int | None:
    """app/credit_charge.py `charge` for this call."""
    call.charging = True
    balance = await credit_charge.charge(pool, call.did, cost, ref, call.id, RUNNER)
    if balance is None:
        call.charging = False
    else:
        call.tracked = True
    return balance


async def _close(conn, row, state: str, refund_reason: str | None) -> str:
    refund_tx = row["refund_tx"]
    if refund_reason and row["charge_tx"] is not None and refund_tx is None:
        refund_tx = await credit_charge.refund(
            conn, row["did"], row["cost"], row["ref"], refund_reason)
    if state == "void" and row["charge_tx"] is None:
        # No charge to explain and nothing to replay.
        await conn.execute("DELETE FROM credit_calls WHERE call_id = $1", row["call_id"])
    else:
        await conn.execute(
            "UPDATE credit_calls SET state = $2, refund_tx = $3, closed_at = now(), answer = NULL "
            "WHERE call_id = $1", row["call_id"], state, refund_tx)
        if state == "void":
            await _forget(conn, row["call_id"])
    return state


async def _forget(conn, call_id) -> None:
    await conn.execute(
        "UPDATE credit_calls SET idem_hash = NULL, fingerprint = NULL, answer = NULL "
        "WHERE call_id = $1", call_id)


async def _settle(conn, row) -> str:
    """The outcome of an open call that no longer runs. `row` is locked.

    `started_at` is set right before a handler that writes. Without it the call
    has done nothing, and the charge goes back. With it nobody knows. If the
    process is gone, that was our doing and the charge goes back as well. In a
    process that still runs the request was cancelled, which a caller can bring
    about, and the charge stays.
    """
    if row["started_at"] is None:
        return await _close(conn, row, "void", "never answered")
    return await _close(conn, row, "unknown",
                        "interrupted" if row["runner"] != RUNNER else None)


async def fail(pool, call: Call, reason: str) -> None:
    """The call was refused or raised: give back its charge and free its key.

    Never raises, the caller is already answering a failure. A call that could
    not be closed stays open and is closed by `sweep`.
    """
    if not (call.tracked or call.charging):
        return
    try:
        async with pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(_ROW + "WHERE call_id = $1 FOR UPDATE", call.id)
            if row is not None and row["state"] != "void":
                await _close(conn, row, "void", reason)
    except Exception as e:  # noqa: BLE001 - class only, no message
        logger.error("call %s of %s not closed: %s", call.id, call.did, type(e).__name__)


async def close(pool, call: Call) -> None:
    """The call was answered. Normally its endpoint has recorded that already."""
    if call.recorded or not call.tracked:
        return
    try:
        async with pool.acquire() as conn:
            await conn.execute(
                "UPDATE credit_calls SET state = 'done', closed_at = now() "
                "WHERE call_id = $1 AND state = 'open'", call.id)
    except Exception as e:  # noqa: BLE001 - class only, no message
        logger.error("call %s of %s not closed: %s", call.id, call.did, type(e).__name__)


async def sweep(pool) -> int:
    """Close the calls nobody runs any more, erase what is older than KEEP_HOURS.
    Returns the number of calls closed."""
    if pool is None:
        return 0
    closed = 0
    async with pool.acquire() as conn:
        left_open = await conn.fetch(
            "SELECT call_id FROM credit_calls WHERE state = 'open' AND (runner = $1 "
            "OR created_at < now() - make_interval(secs => $2))",
            RUNNER, OTHER_RUNNER_GRACE_SECONDS)
        for found in left_open:
            if str(found["call_id"]) in _live:
                continue
            async with conn.transaction():
                row = await conn.fetchrow(_ROW + "WHERE call_id = $1 FOR UPDATE", found["call_id"])
                if row is None or row["state"] != "open":
                    continue
                state = await _settle(conn, row)
            closed += 1
            logger.warning("call %s (%s, %s credits) was left open, now %s",
                           row["call_id"], row["ref"], row["cost"], state)
        await conn.execute(
            "UPDATE credit_calls SET idem_hash = NULL, fingerprint = NULL, answer = NULL "
            "WHERE idem_hash IS NOT NULL AND state <> 'open' "
            "AND created_at < now() - make_interval(hours => $1)", KEEP_HOURS)
        await conn.execute(
            "DELETE FROM credit_calls WHERE charge_tx IS NULL AND idem_hash IS NULL "
            "AND state <> 'open'")
    return closed


# --------------------------------------------------------------- the endpoint

def _pack(result) -> bytes:
    if isinstance(result, Response):
        out = {"status": result.status_code, "body": bytes(result.body).hex(),
               "headers": [[k.decode("latin-1"), v.decode("latin-1")]
                           for k, v in result.raw_headers]}
    else:
        out = {"value": jsonable_encoder(result)}
    return json.dumps(out).encode()


def _unpack(kept: dict):
    if "value" in kept:
        return kept["value"]
    response = Response(content=bytes.fromhex(kept["body"]), status_code=kept["status"])
    response.raw_headers = [(k.encode("latin-1"), v.encode("latin-1")) for k, v in kept["headers"]]
    return response


def _pool():
    from app import main
    return main.db_pool


async def _start(call: Call) -> None:
    """Note that a handler that writes begins. If that cannot be noted it does not begin."""
    try:
        async with _pool().acquire() as conn:
            noted = await conn.fetchval(
                "UPDATE credit_calls SET started_at = now() "
                "WHERE call_id = $1 AND state = 'open' RETURNING 1", call.id)
    except Exception as e:  # noqa: BLE001 - class only, no message
        logger.error("start of call %s not noted: %s", call.id, type(e).__name__)
        noted = None
    if noted is None:
        raise HTTPException(503, "The call could not be recorded. Nothing was run or charged.")


async def _record(call: Call, result) -> None:
    """Outcome and answer in one statement. Never raises: the handler has done its
    work and the caller gets the answer either way."""
    answer = None
    try:
        if call._material:
            packed = _pack(result)
            if len(packed) > MAX_ANSWER_BYTES:
                logger.warning("answer of call %s has %d bytes, not kept", call.id, len(packed))
            else:
                answer = call.seal(packed)
    except Exception as e:  # noqa: BLE001 - class only, the text can carry the answer
        logger.error("answer of call %s cannot be kept: %s", call.id, type(e).__name__)
    try:
        async with _pool().acquire() as conn:
            await conn.execute(
                "UPDATE credit_calls SET state = 'done', closed_at = now(), answer = $2 "
                "WHERE call_id = $1 AND state = 'open'", call.id, answer)
        call.recorded = True
    except Exception as e:  # noqa: BLE001 - class only, no message
        logger.error("outcome of call %s not recorded: %s", call.id, type(e).__name__)


def recorded(endpoint, ref: str):
    """`endpoint`, run once per call and its answer recorded."""
    run = endpoint if inspect.iscoroutinefunction(endpoint) \
        else functools.partial(run_in_threadpool, endpoint)

    @functools.wraps(endpoint)
    async def once(*args, **kwargs):
        call = _current.get()
        if call is None:
            return await run(*args, **kwargs)
        if call.replay is not None:
            return _unpack(call.replay)
        if call.tracked and ref not in REPEATABLE:
            await _start(call)
        result = await run(*args, **kwargs)
        # An answer >= 400 is not kept, `fail` closes that call.
        if call.tracked and not (isinstance(result, Response) and result.status_code >= 400):
            await _record(call, result)
        return result

    once.records_answer = True
    return once


OPENAPI_EXTRA = {
    "parameters": [{
        "name": HEADER, "in": "header", "required": False,
        "schema": {"type": "string", "pattern": "^[A-Za-z0-9._:-]{1,255}$"},
        "description": "Makes a retry safe. Use a new random value (a UUID) per call and send it "
                       "again with the same request if the answer was lost: you get the first "
                       f"answer, with the header {REPLAYED_HEADER}: true and its Age in seconds, "
                       f"without a second charge or a second run. Kept for {KEEP_HOURS} hours per "
                       "caller and route. Calls answered with an error are not kept.",
    }],
    "responses": {"409": {
        "description": f"Conflict. With an {HEADER}: the key was used for a different request "
                       "(idempotency_key_reused), the first call still runs "
                       "(idempotency_in_progress), it was interrupted "
                       "(idempotency_outcome_unknown), or its answer was too large to keep "
                       "(idempotency_no_replay). Nothing was run or charged by this request.",
    }},
}


class PaidRoute(APIRoute):
    """The route class of the app: the endpoint of a priced route is `recorded`."""

    def __init__(self, path: str, endpoint, **kwargs):
        priced = [m for m in (kwargs.get("methods") or ["GET"])
                  if _credits.get_endpoint_cost(m.upper(), path) > 0]
        # A router that is included builds its routes a second time.
        if priced and not getattr(endpoint, "records_answer", False):
            endpoint = recorded(endpoint, _credits.resolve_endpoint_key(priced[0].upper(), path))
            extra = dict(kwargs.get("openapi_extra") or {})
            extra["parameters"] = [*extra.get("parameters", []), *OPENAPI_EXTRA["parameters"]]
            extra["responses"] = {**OPENAPI_EXTRA["responses"], **extra.get("responses", {})}
            kwargs["openapi_extra"] = extra
        super().__init__(path, endpoint, **kwargs)
