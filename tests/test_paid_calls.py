"""A priced call is charged once and run once, also when it is sent again
(ops FIX-API-WIEDERHOLUNG-1225, app/paid_calls.py).

The cases are those of moltrust-security ops/x402-selbsttest-api-1224:

  a   the answer is lost, the same request comes again
  b   same key, changed request
  c   the same request comes while the first one still runs
  d   the charge commits and the acknowledgement is lost
  e1  the process is killed between charge and handler
  e2  the process is killed between handler and answer

a to d run in this process on every priced route. A hang-up and `kill -9` need a
real server: the tests at the end start uvicorn against the same database.
"""
import asyncio
import datetime as dt
import hashlib
import json
import os
import signal
import socket
import subprocess
import sys
import uuid
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
import yaml

from app.credits import ENDPOINT_COSTS

ROOT = Path(__file__).resolve().parent.parent
PRICED = sorted(k for k, v in ENDPOINT_COSTS.items() if v > 0)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _soon() -> str:
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")


_DECLARATION = {"ai_system_name": "tc", "ai_system_reference": "r1", "provider_name": "p",
                "provider_address": "a", "place_of_issue": "Zurich", "signatory_name": "n",
                "signatory_function": "f", "on_behalf_of": "p"}

# POST routes: (body for the caller's DID and another one, the change of case b,
# the rows the call writes). None where the route stores nothing of its own.
_POST = {
    "/identity/register": (
        lambda a, o: {"display_name": f"tc-{uuid.uuid4().hex[:12]}", "platform": "test"},
        {"source": "changed"}, None),
    "/credentials/issue": (
        lambda a, o: {"subject_did": a}, {"delegation_chain": []},
        "SELECT count(*) FROM credentials WHERE subject_did = $1"),
    "/credentials/verify": (
        lambda a, o: {"credential": {"id": "urn:tc:1"}}, {"credential": {"id": "urn:tc:2"}}, None),
    "/canary/issue": (
        lambda a, o: {"counterparty_did": o, "mode": "decoy"}, {"on_leak": "none"},
        "SELECT count(*) FROM leak_canaries WHERE issuer_did = $1"),
    "/compliance/assess": (
        lambda a, o: {"did": a, "use_case": "ticket triage", "intended_purpose": "routing"},
        {"use_case": "credit scoring"},
        "SELECT count(*) FROM compliance_assessments WHERE did = $1"),
    "/compliance/declaration": (
        lambda a, o: {"subject_did": a, **_DECLARATION}, {"ai_system_name": "tc-2"},
        "SELECT count(*) FROM credentials WHERE subject_did = $1"),
    "/compliance/incident": (
        lambda a, o: {"did": a, "category": "fundamental_rights", "description": "one"},
        {"description": "two"}, "SELECT count(*) FROM compliance_incidents WHERE did = $1"),
    "/anchors/batch": (
        lambda a, o: {"hashes": [_sha("one")]}, {"hashes": [_sha("two")]}, None),
    "/delegation/create": (
        lambda a, o: {"delegator_did": a, "audience_did": o,
                      "capabilities": {"tc:res": {"tc/read": [{}]}}}, {"ttl_seconds": 7200}, None),
    "/delegation/verify": (
        lambda a, o: {"token": "tc.one.x"}, {"token": "tc.two.x"}, None),
    "/reputation/rate": (
        lambda a, o: {"from_did": a, "to_did": o, "score": 5}, {"score": 1},
        "SELECT count(*) FROM ratings WHERE from_did = $1"),
    "/reputation/batch-sync": (lambda a, o: {"dids": [a]}, {"dids": ["did:moltrust:" + "0" * 16]},
                               None),
    "/sports/predictions/commit": (
        lambda a, o: {"agent_did": a, "event_id": f"tc-{uuid.uuid4().hex[:12]}",
                      "prediction": {"winner": "home"}, "event_start": _soon()},
        {"prediction": {"winner": "away"}},
        "SELECT count(*) FROM sports_predictions WHERE agent_did = $1"),
    "/sports/signals/register": (
        lambda a, o: {"agent_did": a, "provider_name": "tc"}, {"provider_name": "tc-2"},
        "SELECT count(*) FROM signal_providers WHERE agent_did = $1"),
    "/sports/fantasy/lineups/commit": (
        lambda a, o: {"agent_did": a, "contest_id": f"c-{uuid.uuid4().hex[:12]}",
                      "platform": "draftkings", "sport": "nfl", "contest_start_iso": _soon(),
                      "lineup": {"QB": "one"}},
        {"lineup": {"QB": "two"}}, "SELECT count(*) FROM fantasy_lineups WHERE agent_did = $1"),
}


class Caller:
    """An agent and one request of it to a priced route."""

    def __init__(self, route, did, key, other):
        self.route, self.did, self.key = route, did, key
        self.method, path = route.split(" ")
        self.cost = ENDPOINT_COSTS[route]
        self.idem = "tc-" + uuid.uuid4().hex
        self.path, self.changed_path = path.replace("{did}", did), path.replace("{did}", did)
        self.body = self.changed = self.rows_sql = None
        if self.method == "GET":
            self.path += "?format=json" if "report" in path else ""
            self.changed_path = self.path + ("&" if "?" in self.path else "?") + "x=2"
        else:
            body, change, self.rows_sql = _POST[path]
            self.body = body(did, other)
            self.changed = {**self.body, **change}

    async def send(self, client, changed=False, idem=True, **headers):
        if idem:
            headers["Idempotency-Key"] = self.idem
        return await client.request(
            self.method, self.changed_path if changed else self.path,
            json=self.changed if changed else self.body,
            headers={"X-API-Key": self.key, **headers})


async def _booked(did) -> tuple[int, int]:
    """(credits charged minus refunded, balance)."""
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        net = await conn.fetchval(
            "SELECT coalesce(sum(CASE tx_type WHEN 'api_call' THEN amount ELSE -amount END), 0)::int "
            "FROM credit_transactions WHERE tx_type IN ('api_call', 'api_refund') "
            "AND $1 IN (from_did, to_did)", did)
        return net, await conn.fetchval("SELECT balance FROM credit_balances WHERE did = $1", did)


async def _written(caller) -> int | None:
    from app.main import db_pool
    if caller.rows_sql is None:
        return None
    async with db_pool.acquire() as conn:
        return await conn.fetchval(caller.rows_sql, caller.did)


async def _once(caller):
    """Charged for one call, balance to match, written once."""
    net, balance = await _booked(caller.did)
    assert net == caller.cost, f"{caller.route}: {net} credits booked, one call costs {caller.cost}"
    assert balance == 1000 - caller.cost
    assert await _written(caller) in (1, None), f"{caller.route} wrote {await _written(caller)} times"


@pytest_asyncio.fixture
async def pool_closed_after():
    """Ends the pool of this test while its event loop still runs. The one in
    conftest.py is ended by the next start, on a closed loop, and keeps its
    connections until the garbage collector comes by: with the 170 starts here
    PostgreSQL once ran out of them in a later suite."""
    yield
    import app.main as m
    m.db_pool.terminate()
    await asyncio.sleep(0.01)


@pytest_asyncio.fixture
async def caller(pool_closed_after, async_client, credit_test_agent, ephemeral_signing_key,
                 monkeypatch):
    import app.main as m
    from app.api_key_store import stored_form

    async def _no_anchor(*a, **k):
        return None

    monkeypatch.setattr(m, "anchor_to_base", _no_anchor)
    monkeypatch.setattr(m, "anchor_single_calldata", _no_anchor)
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)
    made = []
    async with m.db_pool.acquire() as conn:
        # Live has these, .github/scripts/ci_init_db.sh does not run them.
        for name in ("2026-10-20_leak_canary.sql", "2026-10-20_leak_canary_token.sql",
                     "2026-10-20_vc_archive.sql"):
            await conn.execute((ROOT / "migrations" / name).read_text())

    async def make(route):
        did, key = await credit_test_agent(balance=1000)
        other, _ = await credit_test_agent(balance=0)
        made.extend((did, other))
        async with m.db_pool.acquire() as conn:
            # The one free credential is used up, so /credentials/issue is charged.
            # A mail domain of its own, for the cap of /identity/register.
            await conn.execute(
                "UPDATE free_tier_state SET first_credential_at = now() WHERE did = $1", did)
            await conn.execute("UPDATE api_keys SET email = $1 WHERE key = $2",
                               f"t@{did[-12:]}.local", stored_form(key))
        return Caller(route, did, key, other)

    yield make

    async with m.db_pool.acquire() as conn:
        for sql in ("DELETE FROM leak_canaries WHERE issuer_did = ANY($1::text[])",
                    "DELETE FROM ratings WHERE from_did = ANY($1::text[])",
                    "DELETE FROM compliance_assessments WHERE did = ANY($1::text[])",
                    "DELETE FROM compliance_incidents WHERE did = ANY($1::text[])",
                    "DELETE FROM sports_predictions WHERE agent_did = ANY($1::text[])",
                    "DELETE FROM signal_providers WHERE agent_did = ANY($1::text[])",
                    "DELETE FROM fantasy_lineups WHERE agent_did = ANY($1::text[])"):
            await conn.execute(sql, made)


@pytest.fixture
def slow_handlers(monkeypatch):
    """Every handler starts 0.4 s late, so two requests sent together overlap."""
    import fastapi.routing
    run = fastapi.routing.run_endpoint_function

    async def late(**kwargs):
        await asyncio.sleep(0.4)
        return await run(**kwargs)

    monkeypatch.setattr(fastapi.routing, "run_endpoint_function", late)


@pytest.fixture
def lost_acknowledgement(monkeypatch):
    """The first charge commits, the caller of `charge` gets an exception instead."""
    from app import credit_charge
    real, state = credit_charge.charge, {"lost": 0}

    async def charge(*args, **kwargs):
        balance = await real(*args, **kwargs)
        if not state["lost"]:
            state["lost"] = 1
            raise ConnectionResetError("commit acknowledgement lost")
        return balance

    monkeypatch.setattr(credit_charge, "charge", charge)
    return state


def test_every_priced_route_is_covered_here():
    assert {k.split(" ")[1] for k in PRICED if k.startswith("POST")} == set(_POST)


# ------------------------------------------------------- the cases on every route

@pytest.mark.parametrize("route", PRICED)
async def test_a_sent_again_gets_the_first_answer(async_client, caller, route):
    c = await caller(route)
    first = await c.send(async_client)
    assert first.status_code < 300, first.text[:300]
    again = await c.send(async_client)
    await _once(c)
    assert (again.status_code, again.json()) == (first.status_code, first.json())
    assert again.headers.get("idempotency-replayed") == "true"
    assert "idempotency-replayed" not in first.headers


@pytest.mark.parametrize("route", PRICED)
async def test_b_a_changed_request_under_the_same_key_is_refused(async_client, caller, route):
    c = await caller(route)
    first = await c.send(async_client)
    assert first.status_code < 300, first.text[:300]
    changed = await c.send(async_client, changed=True)
    assert changed.status_code == 409, changed.text[:300]
    assert changed.json()["error"] == "idempotency_key_reused"
    await _once(c)
    # The first request still has its answer.
    assert (await c.send(async_client)).json() == first.json()


@pytest.mark.parametrize("route", PRICED)
async def test_c_two_at_once_run_once(async_client, caller, slow_handlers, route):
    c = await caller(route)
    one, two = await asyncio.gather(c.send(async_client), c.send(async_client))
    assert one.status_code < 300 and two.status_code < 300, (one.text[:200], two.text[:200])
    assert one.json() == two.json()
    await _once(c)


@pytest.mark.parametrize("idem", [True, False], ids=["with-key", "without-key"])
@pytest.mark.parametrize("route", PRICED)
async def test_d_a_lost_acknowledgement_is_paid_back(
        async_client, caller, lost_acknowledgement, route, idem):
    c = await caller(route)
    first = await c.send(async_client, idem=idem)
    assert first.status_code == 500 and lost_acknowledgement["lost"]
    assert await _booked(c.did) == (0, 1000), "charged for a call that never ran"
    again = await c.send(async_client, idem=idem)
    assert again.status_code < 300, again.text[:300]
    await _once(c)


# ------------------------------------------------------------- around the cases

async def test_without_a_key_nothing_changes(async_client, caller):
    c = await caller("POST /compliance/assess")
    for _ in range(2):
        response = await c.send(async_client, idem=False)
        assert response.status_code == 200 and "idempotency-replayed" not in response.headers
    assert (await _booked(c.did))[0] == 2 * c.cost and await _written(c) == 2


async def test_the_key_belongs_to_the_caller_and_the_route(async_client, caller):
    """Same key: another agent and another route get their own run."""
    one, two = await caller("POST /compliance/assess"), await caller("POST /compliance/assess")
    two.idem = one.idem
    assert (await one.send(async_client)).status_code == 200
    theirs = await two.send(async_client)
    assert theirs.status_code == 200 and theirs.json()["did"] == two.did
    await _once(one)
    await _once(two)
    elsewhere = await async_client.get(
        f"/identity/verify/{one.did}", headers={"X-API-Key": one.key, "Idempotency-Key": one.idem})
    assert elsewhere.status_code == 200 and "idempotency-replayed" not in elsewhere.headers


async def test_the_same_json_in_another_spelling_is_the_same_request(async_client, caller):
    c = await caller("POST /compliance/assess")
    first = await c.send(async_client)
    spelled = json.dumps(dict(reversed(c.body.items())), indent=2)
    again = await async_client.post(c.path, content=spelled, headers={
        "X-API-Key": c.key, "Idempotency-Key": c.idem, "Content-Type": "application/json"})
    assert again.status_code == 200 and again.json() == first.json()
    await _once(c)


def test_a_body_that_is_no_json_still_has_a_fingerprint():
    from app.paid_calls import _fingerprint
    odd = [b"", b"\xff\xfe", b"[" * 200_000, b"1" * 5000, b"{}", b"[]"]
    assert len({_fingerprint("POST", "/x", "", body) for body in odd}) == len(odd)


async def test_a_refused_call_does_not_use_up_the_key(async_client, caller):
    c = await caller("POST /compliance/assess")
    right, c.body = c.body, {"did": c.did}
    assert (await c.send(async_client)).status_code == 422
    assert await _booked(c.did) == (0, 1000)
    c.body = right
    assert (await c.send(async_client)).status_code == 200
    await _once(c)


async def test_a_first_registration_is_found_again(async_client, caller):
    """The key has no agent on the first call and has one on the second."""
    from app.api_key_store import stored_form
    from app.main import db_pool
    c = await caller("POST /identity/register")
    async with db_pool.acquire() as conn:
        await conn.execute("UPDATE api_keys SET owner_did = NULL WHERE key = $1",
                           stored_form(c.key))
    first = await c.send(async_client)
    assert first.status_code == 200, first.text[:300]
    again = await c.send(async_client)
    assert again.status_code == 200 and again.json()["did"] == first.json()["did"]
    async with db_pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM agents WHERE display_name = $1",
                                   c.body["display_name"]) == 1
        # The fixture deletes its key by owner.
        await conn.execute("UPDATE api_keys SET owner_did = $1 WHERE key = $2",
                           c.did, stored_form(c.key))


async def test_the_free_credential_is_issued_once(async_client, caller):
    """Free of charge is no reason to run twice."""
    from app.main import db_pool
    c = await caller("POST /credentials/issue")
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE free_tier_state SET first_credential_at = NULL WHERE did = $1", c.did)
    first, again = await c.send(async_client), await c.send(async_client)
    assert first.status_code == again.status_code == 200 and first.json() == again.json()
    assert await _booked(c.did) == (0, 1000) and await _written(c) == 1


async def test_a_raising_handler_runs_once(async_client, caller, monkeypatch):
    """The free tier caught the exception of the handler and ran it again, charged."""
    import fastapi.routing
    from app.main import db_pool
    c = await caller("POST /credentials/issue")
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE free_tier_state SET first_credential_at = NULL WHERE did = $1", c.did)
    runs = []

    async def boom(**kwargs):
        runs.append(1)
        raise RuntimeError("simulated handler failure")

    monkeypatch.setattr(fastapi.routing, "run_endpoint_function", boom)
    try:
        assert (await c.send(async_client)).status_code == 500
    except RuntimeError:
        pass  # the transport raises the exception of the app again
    assert runs == [1]
    assert await _booked(c.did) == (0, 1000)
    async with db_pool.acquire() as conn:
        assert await conn.fetchval(
            "SELECT first_credential_at FROM free_tier_state WHERE did = $1", c.did) is None


@pytest.mark.parametrize("key", ["", "with space", "x" * 256, "schl\xfcssel", "a/b"])
async def test_a_malformed_key_is_refused(async_client, caller, key):
    c = await caller("POST /compliance/assess")
    response = await async_client.post(
        c.path, json=c.body, headers=[("X-API-Key", c.key), ("Idempotency-Key", key.encode("latin-1"))])
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_idempotency_key"
    assert await _booked(c.did) == (0, 1000)


async def test_no_run_when_the_key_cannot_be_checked(async_client, caller, monkeypatch):
    from app import paid_calls

    async def broken(*a, **k):
        raise ConnectionResetError("database gone")

    monkeypatch.setattr(paid_calls, "_claim", broken)
    c = await caller("POST /compliance/assess")
    assert (await c.send(async_client)).status_code == 503
    assert await _booked(c.did) == (0, 1000) and await _written(c) == 0


async def test_still_running_after_the_wait_is_409(async_client, caller, monkeypatch):
    import fastapi.routing
    from app import paid_calls
    run, let_go = fastapi.routing.run_endpoint_function, asyncio.Event()

    async def held(**kwargs):
        await let_go.wait()
        return await run(**kwargs)

    monkeypatch.setattr(fastapi.routing, "run_endpoint_function", held)
    monkeypatch.setattr(paid_calls, "WAIT_SECONDS", 0.3)
    c = await caller("POST /compliance/assess")
    first = asyncio.create_task(c.send(async_client))
    await asyncio.sleep(0.3)
    second = await c.send(async_client)
    assert second.status_code == 409 and second.json()["error"] == "idempotency_in_progress"
    assert second.headers["retry-after"]
    let_go.set()
    assert (await first).status_code == 200
    assert (await c.send(async_client)).json() == (await first).json()
    await _once(c)


async def test_an_answer_too_large_to_keep_is_not_run_again(async_client, caller, monkeypatch):
    from app import paid_calls
    monkeypatch.setattr(paid_calls, "MAX_ANSWER_BYTES", 100)
    c = await caller("POST /compliance/assess")
    assert (await c.send(async_client)).status_code == 200
    again = await c.send(async_client)
    assert again.status_code == 409 and again.json()["error"] == "idempotency_no_replay"
    await _once(c)


async def test_the_largest_batch_is_kept(async_client, caller):
    c = await caller("POST /anchors/batch")
    c.body = {"hashes": [_sha(str(i)) for i in range(1000)]}
    first = await c.send(async_client)
    assert first.status_code == 200
    again = await c.send(async_client)
    assert again.content == first.content and again.headers["idempotency-replayed"] == "true"


# --------------------------------------------------------- what is kept, how long

async def test_the_kept_answer_is_not_readable_and_is_erased_after_a_day(async_client, caller):
    from app import paid_calls
    from app.main import db_pool
    c = await caller("POST /delegation/create")
    first = await c.send(async_client)
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM credit_calls WHERE did = $1", c.did)
        assert first.json()["ucan"][:40].encode() not in bytes(row["answer"])
        assert c.idem not in str(dict(row)) and c.key not in str(dict(row))
        await paid_calls.sweep(db_pool)
        assert await conn.fetchval("SELECT answer IS NOT NULL FROM credit_calls WHERE did = $1", c.did)
        await conn.execute(
            "UPDATE credit_calls SET created_at = now() - interval '25 hours' WHERE did = $1", c.did)
    # Past its time the key is free, whether the sweep came by or not.
    again = await c.send(async_client)
    assert again.status_code == 200 and "idempotency-replayed" not in again.headers
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE credit_calls SET created_at = now() - interval '25 hours' WHERE did = $1", c.did)
        await paid_calls.sweep(db_pool)
        rows = await conn.fetch("SELECT * FROM credit_calls WHERE did = $1", c.did)
    assert len(rows) == 2, "the outcome of a charge stays"
    assert all(r["state"] == "done" and r["charge_tx"] and
               r["answer"] is r["idem_hash"] is r["fingerprint"] is None for r in rows)


async def _invariant(name, conn) -> tuple[str, str]:
    inv = yaml.safe_load((ROOT / "docs" / "invariants" / f"{name}.yaml").read_text())
    return await conn.fetchval(inv["abfrage"]["wert"]), inv["erwartung"]["wert"]


_FAULTS = {
    "unlinked": "INSERT INTO credit_transactions (from_did, amount, tx_type, reference, balance_after) "
                "VALUES ('did:moltrust:tc', 1, 'api_call', 'POST /reputation/rate', 0)",
    "open": "INSERT INTO credit_calls (call_id, did, ref, cost, charge_tx, runner, created_at) VALUES "
            "(gen_random_uuid(), 'did:moltrust:tc', 'x', 1, 2000000001, 'gone', now() - interval '30 minutes')",
    "unreturned": "INSERT INTO credit_calls (call_id, did, ref, cost, charge_tx, runner, state) VALUES "
                  "(gen_random_uuid(), 'did:moltrust:tc', 'x', 1, 2000000002, 'gone', 'void')",
    "overdue": "INSERT INTO credit_calls (call_id, did, ref, runner, state, idem_hash, created_at) VALUES "
               "(gen_random_uuid(), 'did:moltrust:tc', 'x', 'gone', 'done', 'tc', now() - interval '26 hours')",
}


@pytest.mark.parametrize("fault", _FAULTS)
async def test_the_invariant_finds_each_fault_and_is_silent_without(async_client, caller, fault):
    from app.main import db_pool
    c = await caller("POST /reputation/rate")
    assert (await c.send(async_client)).status_code == 200
    async with db_pool.acquire() as conn:
        tx = conn.transaction()
        await tx.start()
        try:
            # The rest of the suite shares the table: only this call counts.
            await conn.execute("DELETE FROM credit_calls WHERE did IS DISTINCT FROM $1", c.did)
            before, silent = await _invariant("c-charge-has-an-outcome", conn)
            assert silent in before, before
            assert "calls-24h=1" in before
            await conn.execute(_FAULTS[fault])
            after, _ = await _invariant("c-charge-has-an-outcome", conn)
            assert silent not in after and f"{fault}=1;" in after, after
        finally:
            await tx.rollback()


def test_the_header_is_in_the_openapi_document():
    """PaidRoute adds it, so a priced route on a router without PaidRoute, which
    would be charged and never replayed, is found here as well."""
    from app.main import app
    paths = app.openapi()["paths"]
    for route in PRICED:
        method, path = route.split(" ")
        operation = next(op[method.lower()] for p, op in paths.items()
                         if p.split("{")[0] == path.split("{")[0] and method.lower() in op)
        assert [p["name"] for p in operation["parameters"]].count("Idempotency-Key") == 1, route
        assert "409" in operation["responses"], route
    assert "Idempotency-Key" not in json.dumps(paths["/credits/deposit"])


# ------------------------------------------- hang-up and kill -9, on a real server

_SERVER = '''
"""app.main with the two points at which a request can be held (x-tc-hold)."""
import asyncio, contextvars, os, sys
sys.path.insert(0, os.getcwd())
import fastapi.routing
import app.main as m
from app.api_key_store import stored_form

headers = contextvars.ContextVar("h", default={})

async def no_anchor(*a, **k):
    return None

m.limiter.enabled = False
m.anchor_to_base = no_anchor
run = fastapi.routing.run_endpoint_function

async def held(**kwargs):
    where, _, seconds = headers.get().get("x-tc-hold", "").partition(":")
    mark = headers.get().get("x-tc-mark")
    if where == "before":
        open(mark, "w").close()
        await asyncio.sleep(float(seconds))
    result = await run(**kwargs)
    if where == "after":
        open(mark, "w").close()
        await asyncio.sleep(float(seconds))
    return result

fastapi.routing.run_endpoint_function = held

async def app(scope, receive, send):
    if scope["type"] == "http":
        h = {k.decode().lower(): v.decode("latin-1") for k, v in scope["headers"]}
        headers.set(h)
        m.API_KEY_DIGESTS.add(stored_form(h.get("x-api-key", "")))
    await m.app(scope, receive, send)
'''
# One that reads, one that writes again on every run, one that answers 409 to a
# second run and withheld the first result, one behind another router.
_KILLED = ["GET /identity/verify/{did}", "POST /compliance/incident", "POST /identity/register",
           "POST /canary/issue"]


class Server:
    def __init__(self, tmp):
        self.tmp, self.proc = tmp, None
        (tmp / "tc_server.py").write_text(_SERVER)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.base = f"http://127.0.0.1:{self.port}"

    async def start(self):
        with open(self.tmp / "server.log", "a") as log:
            self.proc = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "tc_server:app", "--port", str(self.port),
                 "--log-level", "warning"], cwd=ROOT, stdout=log, stderr=log,
                env={**os.environ, "PYTHONPATH": f"{self.tmp}{os.pathsep}{ROOT}"})
        async with httpx.AsyncClient(base_url=self.base) as client:
            for _ in range(240):
                if self.proc.poll() is not None:
                    break
                try:
                    if (await client.get("/health", timeout=2)).status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.25)
        raise AssertionError((self.tmp / "server.log").read_text()[-3000:])

    def kill(self):
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGKILL)
            self.proc.wait()

    async def lose(self, c, hold, idem=True, then=None):
        """Send, wait until the request is held, `then` (kill or hang up)."""
        mark = self.tmp / uuid.uuid4().hex
        async with httpx.AsyncClient(base_url=self.base, timeout=60) as client:
            task = asyncio.create_task(c.send(
                client, idem=idem, **{"x-tc-hold": hold, "x-tc-mark": str(mark)}))
            for _ in range(200):
                if mark.exists() or task.done():
                    break
                await asyncio.sleep(0.05)
            assert mark.exists(), task.done() and task.result().text[:300]
            if then is None:
                task.cancel()  # closes the connection
            else:
                then()
            await asyncio.gather(task, return_exceptions=True)

    async def send(self, c, **kwargs):
        async with httpx.AsyncClient(base_url=self.base, timeout=60) as client:
            return await c.send(client, **kwargs)


@pytest_asyncio.fixture
async def server(tmp_path, ephemeral_signing_key):
    s = Server(tmp_path)
    await s.start()
    yield s
    s.kill()


@pytest.mark.parametrize("route", _KILLED)
async def test_a_hang_up_then_the_same_request(server, caller, route):
    c = await caller(route)
    await server.lose(c, "after:0.5")
    again = await server.send(c)
    assert again.status_code < 300, again.text[:300]
    await _once(c)
    assert again.headers.get("idempotency-replayed") == "true"


@pytest.mark.parametrize("route", _KILLED)
async def test_e1_killed_before_the_handler(server, caller, route):
    c = await caller(route)
    await server.lose(c, "before:60", then=server.kill)
    await server.start()
    again = await server.send(c)
    assert again.status_code < 300, again.text[:300]
    await _once(c)


@pytest.mark.parametrize("route", _KILLED)
async def test_e2_killed_after_the_handler(server, caller, route):
    c = await caller(route)
    await server.lose(c, "after:60", then=server.kill)
    await server.start()
    again = await server.send(c)
    assert again.status_code < 300, again.text[:300]
    await _once(c)
    assert again.headers.get("idempotency-replayed") == "true"


async def test_e1_without_a_key_the_sweep_pays_back(server, caller):
    from app import paid_calls
    from app.main import db_pool
    c = await caller("POST /compliance/incident")
    await server.lose(c, "before:60", idem=False, then=server.kill)
    assert (await _booked(c.did))[0] == c.cost
    await paid_calls.sweep(db_pool)
    assert (await _booked(c.did))[0] == c.cost, "too young, another process may run it"
    async with db_pool.acquire() as conn:
        await conn.execute("UPDATE credit_calls SET created_at = now() - interval '10 minutes' "
                           "WHERE did = $1", c.did)
    assert await paid_calls.sweep(db_pool) == 1
    assert await _booked(c.did) == (0, 1000)


async def test_killed_inside_a_handler_that_writes(server, caller):
    """Whether it wrote is unknown: not run again, paid back, and no uncharged write."""
    from app.main import db_pool
    c = await caller("POST /compliance/assess")
    async with db_pool.acquire() as conn:
        tx = conn.transaction()
        await tx.start()
        # The INSERT of the handler waits for this lock and is lost with the process.
        await conn.execute("LOCK TABLE compliance_assessments IN ACCESS EXCLUSIVE MODE")
        async with httpx.AsyncClient(base_url=server.base, timeout=60) as client:
            task = asyncio.create_task(c.send(client))
            for _ in range(200):
                if await conn.fetchval("SELECT started_at IS NOT NULL FROM credit_calls "
                                       "WHERE did = $1", c.did):
                    break
                await asyncio.sleep(0.05)
            else:
                raise AssertionError("the handler did not start")
            server.kill()
            await asyncio.gather(task, return_exceptions=True)
        await tx.rollback()
    await server.start()
    for _ in range(2):
        again = await server.send(c)
        assert again.status_code == 409, again.text[:300]
        assert again.json()["error"] == "idempotency_outcome_unknown"
    assert await _booked(c.did) == (0, 1000)
    # Had it written, that row would be no uncharged write. The same row of a
    # call that was refused is one.
    assert (await server.send(c, idem=False)).status_code == 200
    async with db_pool.acquire() as conn:
        tx = conn.transaction()
        await tx.start()
        try:
            await conn.execute("DELETE FROM sports_predictions")
            await conn.execute("DELETE FROM compliance_assessments WHERE did IS DISTINCT FROM $1", c.did)
            await conn.execute("DELETE FROM credit_calls WHERE did = $1 AND state = 'done'", c.did)
            await conn.execute("UPDATE credit_balances SET balance = 1000 WHERE did = $1", c.did)
            await conn.execute(
                "INSERT INTO credit_transactions (to_did, amount, tx_type, reference, balance_after) "
                "VALUES ($1, 2, 'api_refund', 'POST /compliance/assess', 1000)", c.did)
            found, silent = await _invariant("c-no-write-without-charge", conn)
            assert silent in found and found.endswith("=1"), found
            await conn.execute("UPDATE credit_calls SET state = 'void' WHERE did = $1", c.did)
            found, silent = await _invariant("c-no-write-without-charge", conn)
            assert silent not in found, found
        finally:
            await tx.rollback()


async def test_cancelled_inside_a_handler_that_writes_stays_charged(caller):
    """A caller can bring this about, so it is no way to a free write."""
    from app import paid_calls
    from app.main import db_pool
    c = await caller("POST /compliance/assess")
    call = paid_calls.Call(c.did)
    with paid_calls.current(call):
        assert await paid_calls.charge(db_pool, call, c.cost, c.route) == 1000 - c.cost
        await paid_calls._start(call)
        assert await paid_calls.sweep(db_pool) == 0, "still running"
    assert await paid_calls.sweep(db_pool) >= 1
    assert (await _booked(c.did))[0] == c.cost
