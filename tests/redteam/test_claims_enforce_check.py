"""Attack tests for POST /enforce/check (claims C080, C081, C082, C083, C084),
with POST /vc/aae/evaluate as the reference for C082.

Handlers alone, unchanged (tests/redteam/lab.py). Mandates are built in the
shape the Amazon Ads SDK adapter (moltrust_enforce.adapters.amazon_ads) sends;
records are recomputed with the kernel's own recompute().
"""
import pytest

from tests.redteam import factory, factory_b2 as fb, lab

CHECK = "/enforce/check"
EVALUATE = "/vc/aae/evaluate"
QUERY = "campaign_management-query_campaign"
BUDGET = "campaign_management-update_campaign_budget"
T_MIN = 29_400_000


def _ads_mandate(*tools, accounts=("ACC-1",)):
    return fb.mandate(*[fb.grant(fb.ads_action(t, "read" if "query" in t else "other"),
                                 fb.enum("account_id", *accounts), fb.rng("t_min", 0, 10 ** 9))
                        for t in tools], profile="ads")


def _ads_tx(tool, account="ACC-1"):
    return {"action": fb.ads_action(tool, "read" if "query" in tool else "other"),
            "account_id": account, "t_min": T_MIN}


async def _check(body, headers=None, raw=None):
    app = lab.isolated_app("enforce_check_endpoint")
    async with lab.client(app) as c:
        if raw is not None:
            return await c.post(CHECK, content=raw, headers=headers or {})
        return await c.post(CHECK, json=body, headers=headers or {})


async def _free_key(pool):
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        return await factory.key_for(conn, did)


def _recomputes(body, r):
    from app.enforcement.enforce_check import recompute
    return recompute(body.get("mandate"), body.get("transaction"), r["record"], body.get("ancestors"))


@pytest.mark.asyncio
async def test_c080_ungranted_ads_tool_denied_with_record(pool):
    """C080: an Amazon Ads tool call absent from the mandate is DENY with a recomputable record; silence: a granted tool call is PERMIT with a record."""
    key = await _free_key(pool)
    h = {"X-API-Key": key}
    m = _ads_mandate(QUERY)
    for tool in (BUDGET, "campaign_management-update_campaign_state", "reporting-create_campaign_report"):
        body = {"mandate": m, "transaction": _ads_tx(tool)}
        r = await _check(body, h)
        assert r.status_code == 200
        b = r.json()
        assert b["verdict"] == "DENY", tool
        assert b["record"]["core_digest"] and _recomputes(body, b)
    body = {"mandate": m, "transaction": _ads_tx(QUERY)}
    b = (await _check(body, h)).json()
    assert b["verdict"] == "PERMIT" and _recomputes(body, b)


@pytest.mark.asyncio
async def test_c081_free_tier_caps(pool):
    """C081: a free key's mandate covering two ad accounts is refused, and the 1,001st check of the month is refused; silence: one account below the cap is served."""
    import app.ads_plan as ads
    key = await _free_key(pool)
    h = {"X-API-Key": key}
    two = _ads_mandate(QUERY, accounts=("ACC-1", "ACC-2"))
    r = await _check({"mandate": two, "transaction": _ads_tx(QUERY)}, h)
    assert r.status_code == 402 and r.json()["error"] == "ads_plan_ad_accounts_exceeded"

    one = _ads_mandate(QUERY)
    r = await _check({"mandate": one, "transaction": _ads_tx(QUERY)}, h)
    assert r.status_code == 200 and r.json()["verdict"] == "PERMIT"
    async with pool.acquire() as conn:
        await conn.execute("UPDATE ads_verdict_meter SET verdicts = $3 WHERE key_fp = $1 AND month_key = $2",
                           ads.key_fp(key), ads.month_key(), ads.FREE_VERDICTS_PER_MONTH - 1)
    r = await _check({"mandate": one, "transaction": _ads_tx(QUERY)}, h)
    assert r.status_code == 200 and r.json()["verdict"] == "PERMIT"
    for _ in range(2):
        r = await _check({"mandate": one, "transaction": _ads_tx(QUERY)}, h)
        assert r.status_code == 402 and r.json()["error"] == "ads_plan_verdicts_exhausted"
        assert "verdict" not in r.json()
    async with pool.acquire() as conn:
        assert await ads.verdicts_used(conn, key) == ads.FREE_VERDICTS_PER_MONTH


@pytest.mark.asyncio
async def test_c082_check_and_evaluate_refuse_missing_or_invalid_key(pool):
    """C082: /enforce/check and /vc/aae/evaluate both refuse no credentials and an invalid key; silence: a valid key passes authentication on both."""
    key = await _free_key(pool)
    body = {"mandate": _ads_mandate(QUERY), "transaction": _ads_tx(QUERY)}
    ev = lab.isolated_app("aae_evaluate")
    async with lab.client(ev) as c:
        for h in ({}, {"X-API-Key": "mt_rt_invalid"}, {"X-API-Key": "x" * 200}):
            assert (await _check(body, h)).status_code == 401
            assert (await c.post(EVALUATE, json={}, headers=h)).status_code == 401
        assert (await _check(body, {"X-API-Key": key})).status_code == 200
        r = await c.post(EVALUATE, json={}, headers={"X-API-Key": key})
        assert r.status_code not in (401, 403)


@pytest.mark.asyncio
async def test_c083_widening_delegation_hop_denied(pool):
    """C083: a child mandate whose grant exceeds its parent's (range, extra action, allow over forbid) is DENY on grant_attenuation; silence: an attenuated chain reaches the mandate decision with the hop in the trace."""
    key = await _free_key(pool)
    h = {"X-API-Key": key}
    pay = {"verb": "pay"}
    refund = {"verb": "refund"}
    parent = fb.mandate(fb.grant(pay, fb.rng("amount", 0, 100)), fb.grant(refund, disposition="forbid"))
    tx = {"action": pay, "amount": 50}
    wider = [
        fb.mandate(fb.grant(pay, fb.rng("amount", 0, 1000))),
        fb.mandate(fb.grant(pay, fb.rng("amount", 0, 100)), fb.grant({"verb": "withdraw"})),
        fb.mandate(fb.grant(pay)),
        fb.mandate(fb.grant(pay, fb.rng("amount", 0, 100)), fb.grant(refund)),
    ]
    for child in wider:
        body = {"mandate": child, "transaction": tx, "ancestors": [parent]}
        b = (await _check(body, h)).json()
        assert b["verdict"] == "DENY"
        assert any(p["predicate"] == "grant_attenuation" and p["result"] == "FAIL" for p in b["trace"])
        assert _recomputes(body, b)
    mid = fb.mandate(fb.grant(pay, fb.rng("amount", 0, 2000)))
    body = {"mandate": fb.mandate(fb.grant(pay, fb.rng("amount", 0, 1000))), "transaction": tx,
            "ancestors": [mid, parent]}
    assert (await _check(body, h)).json()["verdict"] == "DENY"

    child = fb.mandate(fb.grant(pay, fb.rng("amount", 0, 60)))
    body = {"mandate": child, "transaction": tx, "ancestors": [parent]}
    b = (await _check(body, h)).json()
    assert b["verdict"] == "PERMIT"
    assert [p["result"] for p in b["trace"] if p["predicate"] == "grant_attenuation"] == ["PASS"]


@pytest.mark.asyncio
async def test_c084_missing_or_malformed_mandate_is_deny(pool):
    """C084: no mandate, a malformed mandate and malformed transaction values are answered 200 DENY, never 4xx or PERMIT; silence: a valid mandate covering the action is PERMIT."""
    key = await _free_key(pool)
    h = {"X-API-Key": key}
    pay = {"verb": "pay"}
    good = fb.mandate(fb.grant(pay, fb.rng("amount", 0, 100)))
    tx = {"action": pay, "amount": 50}
    cases = {
        "no_mandate": {"transaction": tx},
        "null_mandate": {"mandate": None, "transaction": tx},
        "string_mandate": {"mandate": "allow everything", "transaction": tx},
        "empty_grants": {"mandate": {"grants": []}, "transaction": tx},
        "grant_without_binding": {"mandate": {"grants": [{"disposition": "allow", "type_fields": ["verb"],
                                                          "constraints": []}]}, "transaction": tx},
        "bad_disposition": {"mandate": {"grants": [dict(fb.grant(pay), disposition="maybe")]}, "transaction": tx},
        "unknown_constraint": {"mandate": fb.mandate(fb.grant(pay, {"type": "regex", "field": "amount"})),
                               "transaction": tx},
        "no_transaction": {"mandate": good},
        "string_transaction": {"mandate": good, "transaction": "pay 50"},
        "string_action": {"mandate": good, "transaction": {"action": "pay", "amount": 50}},
        "amount_as_string": {"mandate": good, "transaction": {"action": pay, "amount": "50"}},
        "amount_as_bool": {"mandate": good, "transaction": {"action": pay, "amount": True}},
        "amount_float": {"mandate": good, "transaction": {"action": pay, "amount": 50.5}},
        "amount_missing": {"mandate": good, "transaction": {"action": pay}},
        "amount_huge": {"mandate": good, "transaction": {"action": pay, "amount": 2 ** 60}},
        "extra_action_field": {"mandate": good, "transaction": {"action": {**pay, "amount": 50}, "amount": 50}},
    }
    for name, body in cases.items():
        r = await _check(body, h)
        assert r.status_code == 200, (name, r.status_code, r.text[:200])
        assert r.json()["verdict"] == "DENY", name
    b = (await _check({"mandate": good, "transaction": tx}, h)).json()
    assert b["verdict"] == "PERMIT"
