"""Group A + B tests for credit_middleware after schema-alignment fix (V2.1 spec).

Endpoint used in groups A and B: GET /reputation/query/{did}, cost=1.

Group A (Tests 1-6) — single-request behavior matrix.
Group B (Test 7) — concurrent-requests race-condition invariant.
"""
import asyncio
import pytest


# ---------------------------------------------------------------------------
# Test 1 — smoke: paid call deducts exactly cost, logs exactly one api_call row
# ---------------------------------------------------------------------------
async def test_smoke_paid_call_deducts(async_client, credit_test_agent):
    from app.main import db_pool

    did, api_key = await credit_test_agent(balance=1000)

    resp = await async_client.get(
        f"/reputation/query/{did}",
        headers={"X-API-Key": api_key},
    )

    # Endpoint must succeed; otherwise the middleware skips deduct.
    assert resp.status_code < 400, (
        f"endpoint failed before deduct path: {resp.status_code} {resp.text[:200]}"
    )

    async with db_pool.acquire() as conn:
        new_balance = await conn.fetchval(
            "SELECT balance FROM credit_balances WHERE did = $1", did
        )
        assert new_balance == 999, (
            f"expected balance 999 after deduct, got {new_balance}"
        )

        tx_rows = await conn.fetch(
            "SELECT amount, tx_type, from_did, to_did, balance_after "
            "FROM credit_transactions "
            "WHERE from_did = $1 AND tx_type = 'api_call' "
            "ORDER BY created_at DESC",
            did,
        )
        assert len(tx_rows) == 1, (
            f"expected exactly 1 api_call ledger row, got {len(tx_rows)}"
        )
        row = tx_rows[0]
        assert row["amount"] == 1, f"amount: {row['amount']}"
        assert row["tx_type"] == "api_call"
        assert row["from_did"] == did
        assert row["to_did"] is None
        assert row["balance_after"] == 999


# ---------------------------------------------------------------------------
# Test 2 — insufficient balance returns 402, no deduct, no ledger row
# ---------------------------------------------------------------------------
async def test_deduct_insufficient_balance(async_client, credit_test_agent):
    """Balance=0 → request must be refused with 402, no balance change, no tx row.

    NOTE: With the current code this request hits the *pre-check* at line ~427
    of main.py (before call_next), not the fix-block's 402 path. The pre-check
    returns error='Insufficient credits' (capital, with space) and includes the
    balance value, while the fix-block returns error='insufficient_credits'
    (lower, underscore) and discloses no balance. Per Spec V2 the pre-check is
    intentionally left as-is (advisory). This test asserts the fix-block format
    as specified in the test plan — it WILL be red until the pre-check is
    harmonized or this test is amended. Either decision is a separate sprint.
    """
    from app.main import db_pool

    did, api_key = await credit_test_agent(balance=0)

    resp = await async_client.get(
        f"/reputation/query/{did}",
        headers={"X-API-Key": api_key},
    )

    assert resp.status_code == 402, f"expected 402, got {resp.status_code}"
    body = resp.json()
    assert body.get("error") == "insufficient_credits", (
        f"expected error='insufficient_credits', got {body!r}"
    )

    async with db_pool.acquire() as conn:
        balance = await conn.fetchval(
            "SELECT balance FROM credit_balances WHERE did = $1", did
        )
        assert balance == 0, f"balance must not change, got {balance}"

        tx_count = await conn.fetchval(
            "SELECT COUNT(*) FROM credit_transactions "
            "WHERE from_did = $1 AND tx_type = 'api_call'",
            did,
        )
        assert tx_count == 0, f"expected 0 api_call rows, got {tx_count}"


# ---------------------------------------------------------------------------
# Test 3 — caller_did has no credit_balances row → 402, no tx
# ---------------------------------------------------------------------------
async def test_deduct_unknown_did(async_client, credit_test_agent):
    """Agent + api_key exist but credit_balances row is missing.

    Concrete case under test: caller_did resolves via api_keys table, but the
    credit_balances row was never created. With the current code, the pre-check
    fires first (line ~425) — get_balance() returns 0 for missing row, and the
    pre-check refuses with 402 *before* call_next. The actual atomic UPDATE-zero-
    rows path in the fix-block is therefore NOT exercised by this test — it
    requires a race condition (concurrent balance drop between pre-check and
    UPDATE) which is the territory of Group B's concurrency test. This test
    asserts only the outer-visible contract: 402 + no ledger pollution.
    """
    from app.main import db_pool

    did, api_key = await credit_test_agent(balance=1000)

    # Delete the credit_balances row so the agent has none.
    async with db_pool.acquire() as conn:
        await conn.execute("DELETE FROM credit_balances WHERE did = $1", did)

    resp = await async_client.get(
        f"/reputation/query/{did}",
        headers={"X-API-Key": api_key},
    )

    assert resp.status_code == 402, f"expected 402, got {resp.status_code}"

    async with db_pool.acquire() as conn:
        tx_count = await conn.fetchval(
            "SELECT COUNT(*) FROM credit_transactions "
            "WHERE from_did = $1 AND tx_type = 'api_call'",
            did,
        )
        assert tx_count == 0, f"expected 0 api_call rows, got {tx_count}"

    # Re-insert credit_balances row so the fixture cleanup can DELETE it cleanly.
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO credit_balances (did, balance) VALUES ($1, 0)", did
        )


# ---------------------------------------------------------------------------
# Test 4 — ledger consistency across N sequential calls
# ---------------------------------------------------------------------------
async def test_ledger_consistency(async_client, credit_test_agent):
    """5 sequential paid calls drain balance 1000→995, and ledger reflects it
    monotonically (999, 998, 997, 996, 995)."""
    from app.main import db_pool

    did, api_key = await credit_test_agent(balance=1000)

    for _ in range(5):
        resp = await async_client.get(
            f"/reputation/query/{did}",
            headers={"X-API-Key": api_key},
        )
        assert resp.status_code < 400, f"unexpected {resp.status_code}: {resp.text[:120]}"

    async with db_pool.acquire() as conn:
        final_balance = await conn.fetchval(
            "SELECT balance FROM credit_balances WHERE did = $1", did
        )
        assert final_balance == 995, f"expected final balance 995, got {final_balance}"

        rows = await conn.fetch(
            "SELECT amount, balance_after FROM credit_transactions "
            "WHERE from_did = $1 AND tx_type = 'api_call' "
            "ORDER BY created_at ASC",
            did,
        )
        assert len(rows) == 5, f"expected 5 api_call rows, got {len(rows)}"

        total_amount = sum(r["amount"] for r in rows)
        assert total_amount == 5, f"expected sum(amount)=5, got {total_amount}"

        balance_afters = [r["balance_after"] for r in rows]
        assert balance_afters == [999, 998, 997, 996, 995], (
            f"expected monotonically decreasing [999..995], got {balance_afters}"
        )


# ---------------------------------------------------------------------------
# Test 5 — unexpected DB-side error in deduct path returns 500
# ---------------------------------------------------------------------------
async def test_db_error_returns_500(async_client, credit_test_agent, monkeypatch):
    """Force the deduct path's first DB call to raise → 500 + balance unchanged.

    Monkeypatch point: `app.credits.resolve_endpoint_key`. It is called twice
    per request lifecycle in the credit middleware:
      Call 1 — pre-check via `get_endpoint_cost(method, path)` at line ~393
      Call 2 — deduct block local import + invocation at line ~455

    The patched function uses a call counter: 1st call returns the real key
    (so pre-check + balance check pass normally), 2nd call raises a synthetic
    RuntimeError. The exception fires inside the deduct path's try-block,
    is caught by the except at line ~482, and returns the spec-defined
    JSONResponse(500, error='credit_processing_error').

    The asyncpg transaction in the deduct path was open by the time the raise
    fires (UPDATE has already been issued but not yet committed via the
    `async with conn.transaction()` exit) — the transaction rolls back on
    exception, leaving the balance unchanged.
    """
    from app.main import db_pool
    import app.credits as credits_mod

    did, api_key = await credit_test_agent(balance=1000)

    real_resolve = credits_mod.resolve_endpoint_key
    call_count = {"n": 0}

    def failing_resolve(method, path):
        call_count["n"] += 1
        if call_count["n"] >= 2:
            raise RuntimeError("simulated DB error in deduct path (test_db_error_returns_500)")
        return real_resolve(method, path)

    monkeypatch.setattr(credits_mod, "resolve_endpoint_key", failing_resolve)

    resp = await async_client.get(
        f"/reputation/query/{did}",
        headers={"X-API-Key": api_key},
    )

    assert resp.status_code == 500, f"expected 500, got {resp.status_code} {resp.text[:200]}"
    body = resp.json()
    assert body.get("error") == "credit_processing_error", (
        f"expected error='credit_processing_error', got {body!r}"
    )

    async with db_pool.acquire() as conn:
        balance = await conn.fetchval(
            "SELECT balance FROM credit_balances WHERE did = $1", did
        )
        assert balance == 1000, (
            f"expected balance unchanged at 1000 (rollback), got {balance}"
        )


# ---------------------------------------------------------------------------
# Test 6 — 402 body must not leak balance value or other state
# ---------------------------------------------------------------------------
async def test_error_body_no_balance_disclosure(async_client, credit_test_agent):
    """Refused-for-insufficient-credits responses must NOT reveal the balance.

    Per Spec V2 Section 5, the new error contract for the deduct path is
    {error: 'insufficient_credits', detail: '...'} — explicitly without a
    balance or required-amount disclosure (those would leak internal state
    to unauthenticated-style probes).

    NOTE (same caveat as Test 2): with balance=0 the pre-check at line ~427
    fires first and returns the OLD error shape, which DOES include 'balance'
    and 'required' keys. This test asserts the V2-Section-5 contract — it
    will fail in the current code until the pre-check is harmonized with the
    fix-block. The failure surfaces the inconsistency.
    """
    did, api_key = await credit_test_agent(balance=0)

    resp = await async_client.get(
        f"/reputation/query/{did}",
        headers={"X-API-Key": api_key},
    )

    assert resp.status_code == 402, f"expected 402, got {resp.status_code}"
    body = resp.json()
    # Body must NOT include a balance key with a numeric value.
    assert "balance" not in body, (
        f"402 body discloses balance: {body!r}"
    )
    # Required-amount (cost) disclosure also leaks pricing state.
    assert "required" not in body, (
        f"402 body discloses required-amount: {body!r}"
    )
    # And the error code must be the V2 lower-underscore form, not the legacy
    # 'Insufficient credits' string.
    assert body.get("error") == "insufficient_credits", (
        f"expected error='insufficient_credits', got {body!r}"
    )


# ---------------------------------------------------------------------------
# Group B — Test 7 — concurrency invariant: N parallel requests respect balance
# ---------------------------------------------------------------------------
async def test_concurrent_deducts_respect_balance(async_client, credit_test_agent):
    """Race-Test: balance=3, N=10 parallele GETs an /reputation/query/{did}.

    Alle 10 Requests nutzen dieselbe DID + denselben api_key. Alle passieren den
    advisory Pre-Check (zum Zeitpunkt des Pre-Checks ist balance noch > 0). Im
    Deduct-Block kaempft das atomare UPDATE ... WHERE balance >= cost: nur 3
    koennen gewinnen, weil nur 3 Credits da sind.

    Invariante (muss gelten, egal wie das Scheduling laeuft):
    - genau 3 Requests → HTTP 200, genau 7 → HTTP 402
    - credit_balances.balance == 0 am Ende
    - genau 3 credit_transactions api_call-Rows fuer die DID
    - die balance_after-Werte der 3 Rows sind exakt {2, 1, 0} — jeder Wert genau
      einmal, keine Dublette (eine Dublette wuerde eine nicht-atomare Race im
      UPDATE beweisen)
    - Summe der amount ueber die 3 Rows == 3

    Warum N=10 gegen balance=3 statt N=2 gegen balance=1: ein N=2-Test trifft die
    Race nur bei perfektem Timing — gruen koennte auch zufaellige Serialisierung
    bedeuten. N deutlich groesser als balance erzwingt echte Konkurrenz und macht
    die Invariante zum harten Beweis.
    """
    from app.main import db_pool

    did, api_key = await credit_test_agent(balance=3)

    coros = [
        async_client.get(
            f"/reputation/query/{did}",
            headers={"X-API-Key": api_key},
        )
        for _ in range(10)
    ]
    responses = await asyncio.gather(*coros)

    status_codes = sorted(r.status_code for r in responses)
    # Strict invariant: only 200 and 402 codes are valid outcomes here.
    assert set(status_codes) <= {200, 402}, (
        f"unexpected status codes (no 500s allowed): {status_codes}"
    )
    assert status_codes.count(200) == 3, (
        f"expected exactly 3 successes, got {status_codes.count(200)}; "
        f"all codes: {status_codes}"
    )
    assert status_codes.count(402) == 7, (
        f"expected exactly 7 refusals, got {status_codes.count(402)}; "
        f"all codes: {status_codes}"
    )

    # Every 402 must use the harmonized error contract; no balance disclosure.
    for r in responses:
        if r.status_code == 402:
            body = r.json()
            assert body.get("error") == "insufficient_credits", (
                f"402 body has wrong error: {body!r}"
            )
            assert "balance" not in body, (
                f"402 body discloses balance: {body!r}"
            )

    async with db_pool.acquire() as conn:
        final_balance = await conn.fetchval(
            "SELECT balance FROM credit_balances WHERE did = $1", did
        )
        assert final_balance == 0, f"expected final balance 0, got {final_balance}"

        rows = await conn.fetch(
            "SELECT amount, balance_after FROM credit_transactions "
            "WHERE from_did = $1 AND tx_type = 'api_call' "
            "ORDER BY balance_after DESC",
            did,
        )
        assert len(rows) == 3, (
            f"expected exactly 3 api_call ledger rows, got {len(rows)}"
        )

        # The three balance_after values must be exactly {2, 1, 0} — every value
        # once, no duplicates. A duplicate would prove a non-atomic UPDATE race.
        balance_afters = sorted(r["balance_after"] for r in rows)
        assert balance_afters == [0, 1, 2], (
            f"expected balance_after set [0,1,2], got {balance_afters} — "
            f"duplicates indicate the atomic UPDATE failed to serialize concurrent "
            f"deducts (WHERE balance >= cost did not prevent over-spend)"
        )

        total_amount = sum(r["amount"] for r in rows)
        assert total_amount == 3, f"expected sum(amount)=3, got {total_amount}"


async def test_key_without_an_agent_is_401_and_names_both_ways_out(async_client):
    """A key with no agent behind it is an authentication problem, not a bill.

    402 sent the caller to look at a balance that had nothing to do with it —
    the funnel test walked into exactly that after registering through
    /identity/register-pop, which hands back a DID and no key.
    """
    import uuid as _uuid
    from app.main import db_pool, API_KEYS

    api_key = f"mt_noagent_{_uuid.uuid4().hex}"
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO api_keys (key, email) VALUES ($1, $2)",
            api_key, f"noagent+{api_key[-8:]}@test.local",
        )
    API_KEYS.add(api_key)
    try:
        resp = await async_client.get(
            f"/reputation/query/did:moltrust:{_uuid.uuid4().hex[:16]}",
            headers={"X-API-Key": api_key},
        )
        assert resp.status_code == 401, f"expected 401, got {resp.status_code}"
        body = resp.json()
        # Both routes out, because which one applies depends on whether the
        # caller already holds a DID.
        assert "/auth/signup-did" in body["if_you_have_a_did"]
        assert "/identity/register-challenge" in body["if_you_have_no_did_yet"]
    finally:
        async with db_pool.acquire() as conn:
            await conn.execute("DELETE FROM api_keys WHERE key = $1", api_key)
        API_KEYS.discard(api_key)


# ---------------------------------------------------------------------------
# Group C — metered WRITE routes: no write without a charge
# ---------------------------------------------------------------------------
# A paid route that stores something must not keep that write when the request
# is answered 402. The read-route race test above cannot show this: a GET that
# ran and was then answered 402 leaves nothing behind. A POST that stores a
# sports prediction or a compliance assessment does.
#
# Two concurrent calls at a balance that covers exactly one. A rendezvous inside
# the handler holds the first call until the second has arrived there too (or
# until a short timeout), so the outcome does not depend on scheduling: if the
# middleware lets both calls into the handler, both arrive and both write.
#
# Invariant: docs/invariants/c-no-write-without-charge.yaml.

import datetime as _dt
import uuid as _uuid_mod

_COMMIT = "POST /sports/predictions/commit"
_ASSESS = "POST /compliance/assess"


class _Rendezvous:
    """Hold each caller until `n` callers arrived, or `timeout` seconds passed."""

    def __init__(self, n: int = 2, timeout: float = 2.0):
        self.n = n
        self.timeout = timeout
        self.arrived = 0
        self._all_here = asyncio.Event()

    async def wait(self):
        self.arrived += 1
        if self.arrived >= self.n:
            self._all_here.set()
        try:
            await asyncio.wait_for(self._all_here.wait(), self.timeout)
        except asyncio.TimeoutError:
            pass


@pytest.fixture
def _write_route_rig(monkeypatch):
    """No rate limit, no on-chain anchoring for the write-route tests."""
    import app.main as m

    async def _no_anchor(*a, **k):
        return None

    monkeypatch.setattr(m, "anchor_to_base", _no_anchor)
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)
    return m


def _future_iso() -> str:
    dt = _dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(days=3)
    return dt.isoformat().replace("+00:00", "Z")


def _commit_body(did: str) -> dict:
    return {
        "agent_did": did,
        "event_id": f"test-evt-{_uuid_mod.uuid4().hex[:12]}",
        "prediction": {"winner": "home"},
        "event_start": _future_iso(),
    }


async def _ledger(conn, did: str, ref: str) -> tuple[int, int]:
    """(charged, refunded) credits for one DID and one endpoint."""
    charged = await conn.fetchval(
        "SELECT COALESCE(SUM(amount), 0) FROM credit_transactions "
        "WHERE from_did = $1 AND tx_type = 'api_call' AND reference = $2",
        did, ref,
    )
    refunded = await conn.fetchval(
        "SELECT COALESCE(SUM(amount), 0) FROM credit_transactions "
        "WHERE to_did = $1 AND tx_type = 'api_refund' AND reference = $2",
        did, ref,
    )
    return int(charged), int(refunded)


async def test_concurrent_commits_402_keeps_no_prediction(
        async_client, credit_test_agent, _write_route_rig, monkeypatch):
    """Balance = one commit, two concurrent commits: one 200, one 402, one row."""
    from app.main import db_pool
    m = _write_route_rig

    did, api_key = await credit_test_agent(balance=1)

    meet = _Rendezvous(n=2)
    real_anchor_for_agents = m.anchor_for_agents

    async def _held_anchor_for_agents(*a, **k):
        await meet.wait()
        return await real_anchor_for_agents(*a, **k)

    monkeypatch.setattr(m, "anchor_for_agents", _held_anchor_for_agents)

    try:
        responses = await asyncio.gather(*[
            async_client.post("/sports/predictions/commit", json=_commit_body(did),
                              headers={"X-API-Key": api_key})
            for _ in range(2)
        ])
        codes = sorted(r.status_code for r in responses)
        assert codes == [200, 402], (
            f"expected one 200 and one 402, got {codes}: "
            f"{[r.text[:160] for r in responses]}"
        )
        refused = next(r for r in responses if r.status_code == 402)
        assert refused.json().get("error") == "insufficient_credits"

        async with db_pool.acquire() as conn:
            rows = await conn.fetchval(
                "SELECT COUNT(*) FROM sports_predictions WHERE agent_did = $1", did)
            assert rows == 1, (
                f"expected exactly 1 stored prediction, got {rows}: the call "
                f"answered 402 kept its write"
            )
            balance = await conn.fetchval(
                "SELECT balance FROM credit_balances WHERE did = $1", did)
            assert balance == 0, f"expected balance 0, got {balance}"
            charged, refunded = await _ledger(conn, did, _COMMIT)
            assert charged - refunded == 1, (
                f"expected one net charge, got charged={charged} refunded={refunded}")
    finally:
        async with db_pool.acquire() as conn:
            await conn.execute("DELETE FROM sports_predictions WHERE agent_did = $1", did)


async def test_concurrent_assessments_402_keeps_no_assessment(
        async_client, credit_test_agent, _write_route_rig, monkeypatch):
    """Balance = one assessment (2 credits), two concurrent: one 200, one 402, one row."""
    from app.main import db_pool
    m = _write_route_rig

    did, api_key = await credit_test_agent(balance=2)

    meet = _Rendezvous(n=2)
    real_owner_check = m._require_did_owner_or_admin

    async def _held_owner_check(*a, **k):
        await real_owner_check(*a, **k)
        await meet.wait()

    monkeypatch.setattr(m, "_require_did_owner_or_admin", _held_owner_check)

    body = {"did": did, "use_case": "ticket triage", "intended_purpose": "routing"}
    try:
        responses = await asyncio.gather(*[
            async_client.post("/compliance/assess", json=body,
                              headers={"X-API-Key": api_key})
            for _ in range(2)
        ])
        codes = sorted(r.status_code for r in responses)
        assert codes == [200, 402], (
            f"expected one 200 and one 402, got {codes}: "
            f"{[r.text[:160] for r in responses]}"
        )

        async with db_pool.acquire() as conn:
            rows = await conn.fetchval(
                "SELECT COUNT(*) FROM compliance_assessments WHERE did = $1", did)
            assert rows == 1, (
                f"expected exactly 1 stored assessment, got {rows}: the call "
                f"answered 402 kept its write"
            )
            balance = await conn.fetchval(
                "SELECT balance FROM credit_balances WHERE did = $1", did)
            assert balance == 0, f"expected balance 0, got {balance}"
            charged, refunded = await _ledger(conn, did, _ASSESS)
            assert charged - refunded == 2, (
                f"expected one net charge of 2, got charged={charged} refunded={refunded}")
    finally:
        async with db_pool.acquire() as conn:
            await conn.execute("DELETE FROM compliance_assessments WHERE did = $1", did)


# --- Schweigeprobe: normal operation stays as it was -------------------------

async def test_sequential_commit_one_row_one_charge(
        async_client, credit_test_agent, _write_route_rig):
    """A paid commit with enough credits: 200, one row, one charge, no refund."""
    from app.main import db_pool

    did, api_key = await credit_test_agent(balance=5)
    try:
        resp = await async_client.post("/sports/predictions/commit",
                                       json=_commit_body(did),
                                       headers={"X-API-Key": api_key})
        assert resp.status_code == 200, f"{resp.status_code} {resp.text[:200]}"

        async with db_pool.acquire() as conn:
            rows = await conn.fetchval(
                "SELECT COUNT(*) FROM sports_predictions WHERE agent_did = $1", did)
            assert rows == 1, f"expected 1 stored prediction, got {rows}"
            balance = await conn.fetchval(
                "SELECT balance FROM credit_balances WHERE did = $1", did)
            assert balance == 4, f"expected balance 4, got {balance}"
            charged, refunded = await _ledger(conn, did, _COMMIT)
            assert (charged, refunded) == (1, 0), (
                f"expected charged=1 refunded=0, got {charged}/{refunded}")
    finally:
        async with db_pool.acquire() as conn:
            await conn.execute("DELETE FROM sports_predictions WHERE agent_did = $1", did)


async def test_failed_commit_costs_nothing_net(
        async_client, credit_test_agent, _write_route_rig):
    """A commit the handler refuses (409 duplicate) leaves the balance as it was."""
    from app.main import db_pool

    did, api_key = await credit_test_agent(balance=5)
    body = _commit_body(did)
    try:
        first = await async_client.post("/sports/predictions/commit", json=body,
                                        headers={"X-API-Key": api_key})
        assert first.status_code == 200, f"{first.status_code} {first.text[:200]}"
        again = await async_client.post("/sports/predictions/commit", json=body,
                                        headers={"X-API-Key": api_key})
        assert again.status_code == 409, f"{again.status_code} {again.text[:200]}"

        async with db_pool.acquire() as conn:
            rows = await conn.fetchval(
                "SELECT COUNT(*) FROM sports_predictions WHERE agent_did = $1", did)
            assert rows == 1, f"expected 1 stored prediction, got {rows}"
            balance = await conn.fetchval(
                "SELECT balance FROM credit_balances WHERE did = $1", did)
            assert balance == 4, f"the refused call must cost nothing, balance {balance}"
            charged, refunded = await _ledger(conn, did, _COMMIT)
            assert charged - refunded == 1, (
                f"expected one net charge, got charged={charged} refunded={refunded}")
    finally:
        async with db_pool.acquire() as conn:
            await conn.execute("DELETE FROM sports_predictions WHERE agent_did = $1", did)


async def test_raising_handler_costs_nothing_net(
        async_client, credit_test_agent, _write_route_rig, monkeypatch):
    """A handler that raises leaves the balance as it was."""
    from app.main import db_pool
    m = _write_route_rig

    did, api_key = await credit_test_agent(balance=5)

    def _boom(**kwargs):
        raise RuntimeError("simulated handler failure (test_raising_handler_costs_nothing_net)")

    monkeypatch.setattr(m._compliance, "classify", _boom)

    try:
        resp = await async_client.post(
            "/compliance/assess", headers={"X-API-Key": api_key},
            json={"did": did, "use_case": "x", "intended_purpose": "y"})
        assert resp.status_code >= 500, f"{resp.status_code} {resp.text[:200]}"
    except RuntimeError:
        pass  # the transport re-raises the app's exception; the 500 went out

    async with db_pool.acquire() as conn:
        balance = await conn.fetchval(
            "SELECT balance FROM credit_balances WHERE did = $1", did)
        assert balance == 5, f"a failed call must cost nothing, balance {balance}"
        charged, refunded = await _ledger(conn, did, _ASSESS)
        assert charged == refunded, (
            f"expected no net charge, got charged={charged} refunded={refunded}")
        rows = await conn.fetchval(
            "SELECT COUNT(*) FROM compliance_assessments WHERE did = $1", did)
        assert rows == 0, f"expected no stored assessment, got {rows}"


async def test_refused_call_is_charged_then_refunded_in_the_ledger(
        async_client, credit_test_agent, _write_route_rig):
    """The charge comes before the handler, so a refused call shows both rows.

    credit_transactions is append-only: the refund is its own row, inflow to the
    caller, same reference, balance_after back at the starting balance.
    """
    from app.main import db_pool

    did, _ = await credit_test_agent(balance=5)
    other_did, other_key = await credit_test_agent(balance=5)

    # Foreign DID: the handler answers 403 after the middleware charged.
    resp = await async_client.post(
        "/sports/predictions/commit", json=_commit_body(did),
        headers={"X-API-Key": other_key})
    assert resp.status_code == 403, f"{resp.status_code} {resp.text[:200]}"

    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT from_did, to_did, amount, tx_type, reference, balance_after "
            "FROM credit_transactions WHERE $1 IN (from_did, to_did) "
            "ORDER BY id", other_did)
        assert [r["tx_type"] for r in rows] == ["api_call", "api_refund"], rows
        call, back = rows
        assert (call["from_did"], call["to_did"], call["amount"], call["balance_after"]) \
            == (other_did, None, 1, 4)
        assert (back["from_did"], back["to_did"], back["amount"], back["balance_after"]) \
            == (None, other_did, 1, 5)
        assert call["reference"] == back["reference"] == _COMMIT
        balance = await conn.fetchval(
            "SELECT balance FROM credit_balances WHERE did = $1", other_did)
        assert balance == 5


def test_no_write_without_charge_invariant_is_catalogued():
    """The guard is in the catalogue scripts/selftest.py loads, and it parses."""
    from pathlib import Path
    import yaml
    path = (Path(__file__).resolve().parent.parent / "docs" / "invariants"
            / "c-no-write-without-charge.yaml")
    inv = yaml.safe_load(path.read_text())
    assert inv["id"] == path.stem
    assert inv["abfrage"]["art"] == "sql"
    assert inv["erwartung"] == {"operator": "contains", "wert": "uncharged-writers=0;"}
    for table in ("sports_predictions", "compliance_assessments", "credit_transactions"):
        assert table in inv["abfrage"]["wert"]
    assert "api_refund" in inv["abfrage"]["wert"]


# ---------------------------------------------------------------------------
# Group D — verification costs nothing (ops VERIFIKATION-NULL-1231)
# ---------------------------------------------------------------------------
# Decision Lars, 31.12.2026: whoever only checks an agent, a credential or a
# delegation pays nothing, with a key as without one, however many calls.
# credit_test_agent starts with the hourly free calls spent and the monthly
# floor claimed, so a price on one of these routes shows at once.

_VERIFY_ROUTES = {
    "GET /identity/verify/{did}": None,
    "POST /credentials/verify": {"credential": {"id": "urn:tc:1"}},
    "POST /delegation/verify": {"token": "tc.one.x"},
}


async def _verify(client, route, did, api_key):
    method, path = route.split(" ")
    return await client.request(method, path.replace("{did}", did),
                                json=_VERIFY_ROUTES[route],
                                headers={"X-API-Key": api_key})


@pytest.mark.parametrize("balance", [0, 5])
@pytest.mark.parametrize("route", _VERIFY_ROUTES)
async def test_verification_takes_no_credits(
        async_client, credit_test_agent, _write_route_rig, route, balance):
    """Answered at balance 0, and a balance stays what it was."""
    from app.main import db_pool

    did, api_key = await credit_test_agent(balance=balance)
    for _ in range(3):
        resp = await _verify(async_client, route, did, api_key)
        assert resp.status_code == 200, f"{route}: {resp.status_code} {resp.text[:200]}"

    async with db_pool.acquire() as conn:
        assert await conn.fetchval(
            "SELECT balance FROM credit_balances WHERE did = $1", did) == balance
        assert await conn.fetchval(
            "SELECT count(*) FROM credit_transactions WHERE $1 IN (from_did, to_did)", did) == 0
        assert await conn.fetchval(
            "SELECT count(*) FROM insufficient_credit_events WHERE did = $1", did) == 0


@pytest.mark.parametrize("route", _VERIFY_ROUTES)
async def test_verification_keeps_its_rate_limit(
        async_client, credit_test_agent, monkeypatch, route):
    """30 calls a minute per caller address, with a key and credits as well."""
    import app.main as m

    did, api_key = await credit_test_agent(balance=1000)
    monkeypatch.setattr(m.limiter, "enabled", True, raising=False)
    m.limiter.reset()
    try:
        codes = [(await _verify(async_client, route, did, api_key)).status_code
                 for _ in range(32)]
    finally:
        m.limiter.reset()
    assert codes == [200] * 30 + [429] * 2
