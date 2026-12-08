"""Attack tests for POST /vc/aae/evaluate (claims C137, C138, C140, C168, C169).

Handler alone, unchanged (tests/redteam/lab.py), with its dependencies
strict_json_body and verify_api_key_or_signature. Envelopes are stored rows
of aae_envelopes; the evaluator (app/enforcement/evaluator.py) and the RFC 9421
verifier (app/enforcement/request_signature.py) run for real. The request
signature is made with tests/rfc9421_client.py, written from the RFC.
"""
import asyncio
import datetime as dt
import json
import time
import uuid

import pytest

from tests import rfc9421_client as rfc
from tests.redteam import factory, factory_b4 as f4, lab

EVALUATE = "/vc/aae/evaluate"


async def _subject(pool, **env):
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        key = await factory.key_for(conn, did)
        ref, vc = await f4.envelope(conn, **env)
    return did, {"X-API-Key": key}, ref, vc


def _app():
    return lab.isolated_app("aae_evaluate")


async def _eval(c, h, did, ref, vc, **kw):
    return await c.post(EVALUATE, json={"aae_ref": ref, "action_context": f4.ctx(did, ref, vc, **kw)},
                        headers=h)


@pytest.mark.asyncio
async def test_c137_unknown_unreadable_or_failing_constraints_deny(pool, monkeypatch):
    """C137: an unknown required constraint, a malformed constraint value, a revocation_check that cannot be resolved, a missing envelope, a constraint that raises and a missing nonce or foreign agent_did never give ALLOW; silence: an envelope whose constraints all hold is ALLOW."""
    from app import egress
    from app.enforcement import evaluator as ev
    async with lab.client(_app()) as c:
        cases = {
            "unknown_required": dict(constraints=[{"type": "rt_future_rule", "value": 1}]),
            "malformed_value": dict(constraints=[{"type": "allowed_domains", "value": "shop.example"}]),
            "malformed_threshold": dict(constraints=[{"type": "max_transaction_value", "value": "100",
                                                      "currency": "USD"}]),
            "revocation_off": dict(validity={"revocation_check": "https://status.example/{id}"}),
        }
        for name, env in cases.items():
            did, h, ref, vc = await _subject(pool, **env)
            r = await _eval(c, h, did, ref, vc, domain="shop.example")
            assert r.status_code == 200, (name, r.text[:200])
            assert r.json()["verdict"] == "DENY", name

        mp = pytest.MonkeyPatch()
        mp.setattr(ev, "REVOCATION_FETCH", True)

        async def unreachable(url, **kw):
            raise egress.EgressFailed("lab: unreachable")

        async def http500(url, **kw):
            return egress.Response(status=500, body=b"", url=url)

        async def garbage(url, **kw):
            return egress.Response(status=200, body=b'{"revoked": "no"}', url=url)

        for fake in (unreachable, http500, garbage):
            mp.setattr(egress, "afetch", fake)
            did, h, ref, vc = await _subject(pool, validity={"revocation_check": "https://status.example/{id}"})
            assert (await _eval(c, h, did, ref, vc)).json()["verdict"] == "DENY", fake.__name__

        async def not_revoked(url, **kw):
            return egress.Response(status=200, body=b'{"id": "x", "revoked": false}', url=url)

        mp.setattr(egress, "afetch", not_revoked)
        did, h, ref, vc = await _subject(pool, validity={"revocation_check": "https://status.example/{id}"})
        assert (await _eval(c, h, did, ref, vc)).json()["verdict"] == "ALLOW"

        async def boom(*a, **kw):
            raise RuntimeError("lab: evaluator broke")

        mp.setattr(ev, "_eval_allowed_domains", boom)
        did, h, ref, vc = await _subject(pool, constraints=[{"type": "allowed_domains", "value": ["shop.example"],
                                                             "required": False}])
        assert (await _eval(c, h, did, ref, vc, domain="shop.example")).json()["verdict"] == "DENY"
        mp.undo()

        did, h, _ref, _vc = await _subject(pool)
        missing = "sha256:" + uuid.uuid4().hex * 2
        assert (await _eval(c, h, did, missing, "urn:rt:none")).json()["verdict"] == "DENY"

        did, h, ref, vc = await _subject(pool)
        r = await c.post(EVALUATE, json={"aae_ref": ref, "action_context": f4.ctx(did, ref, vc, nonce="")},
                         headers=h)
        assert r.status_code == 422
        other = factory.new_did()
        r = await c.post(EVALUATE, json={"aae_ref": ref, "action_context": f4.ctx(other, ref, vc)}, headers=h)
        assert r.status_code == 403

        did, h, ref, vc = await _subject(pool, constraints=[{"type": "allowed_domains", "value": ["shop.example"]},
                                                            {"type": "rt_future_rule", "required": False}])
        ok = await _eval(c, h, did, ref, vc, domain="shop.example")
    assert ok.json()["verdict"] == "ALLOW", ok.text[:300]


@pytest.mark.asyncio
async def test_c138_single_use_and_rate_limit_hold_under_parallel_calls(pool):
    """C138: twelve parallel evaluations of a single_use envelope from two agent DIDs give exactly one ALLOW, and parallel calls cannot exceed a rate_limit; silence: sequential calls within a rate_limit of 2 are allowed one by one, the third denied."""
    async with pool.acquire() as conn:
        a = await factory.agent(conn)
        b = await factory.agent(conn)
        ha = {"X-API-Key": await factory.key_for(conn, a)}
        hb = {"X-API-Key": await factory.key_for(conn, b)}
        ref, vc = await f4.envelope(conn, validity={"single_use": True})
        rref, rvc = await f4.envelope(conn, constraints=[{"type": "rate_limit", "value": 2, "window": "PT1H"}])
        sref, svc = await f4.envelope(conn, constraints=[{"type": "rate_limit", "value": 2, "window": "PT1H"}])
    async with lab.client(_app()) as c:
        calls = [_eval(c, ha if i % 2 else hb, a if i % 2 else b, ref, vc) for i in range(12)]
        verdicts = [r.json()["verdict"] for r in await asyncio.gather(*calls)]
        assert verdicts.count("ALLOW") == 1, verdicts

        verdicts = [r.json()["verdict"] for r in
                    await asyncio.gather(*[_eval(c, ha, a, rref, rvc) for _ in range(8)])]
        assert verdicts.count("ALLOW") == 2, verdicts

        seq = [(await _eval(c, hb, b, sref, svc)).json()["verdict"] for _ in range(3)]
    assert seq == ["ALLOW", "ALLOW", "DENY"]
    async with pool.acquire() as conn:
        n = await conn.fetchval("SELECT count(*) FROM aae_evaluations WHERE aae_ref = $1 AND verdict = 'ALLOW'", ref)
    assert n == 1


@pytest.mark.asyncio
async def test_c140_request_signature_replay_stale_and_unknown_key_refused(pool):
    """C140: a signed request replayed with the same nonce, one with a created value past MAX_AGE or ahead past MAX_SKEW, one whose keyid is not the key in force, one with a second signature or missing components, are refused 401; silence: a fresh correctly signed request with a new nonce is evaluated."""
    from app.enforcement import request_signature as RS
    async with pool.acquire() as conn:
        did, priv = await f4.keyed_agent(conn, factory)
        ref, vc = await f4.envelope(conn)
        other, _ = f4.ed25519()

    def body():
        return {"aae_ref": ref, "action_context": f4.ctx(did, ref, vc)}

    async with lab.client(_app()) as c:
        raw, h = rfc.signed_post(priv, did, EVALUATE, body())
        first = await c.post(EVALUATE, content=raw, headers=h)
        assert first.status_code == 200 and first.json()["verdict"] == "ALLOW", first.text[:300]
        replay = await c.post(EVALUATE, content=raw, headers=h)
        assert replay.status_code == 401

        nonce = uuid.uuid4().hex
        raw2, h2 = rfc.signed_post(priv, did, EVALUATE, body(), nonce=nonce)
        assert (await c.post(EVALUATE, content=raw2, headers=h2)).status_code == 200
        raw3, h3 = rfc.signed_post(priv, did, EVALUATE, body(), nonce=nonce)
        assert (await c.post(EVALUATE, content=raw3, headers=h3)).status_code == 401

        now = int(time.time())
        attacks = {
            "stale": rfc.signed_post(priv, did, EVALUATE, body(), created=now - RS.MAX_AGE - 5),
            "future": rfc.signed_post(priv, did, EVALUATE, body(), created=now + RS.MAX_SKEW + 30),
            "unknown_keyid": rfc.signed_post(priv, did, EVALUATE, body(), kid=f"{did}#key-9"),
            "foreign_key": rfc.signed_post(other, did, EVALUATE, body()),
            "missing_component": rfc.signed_post(priv, did, EVALUATE, body(),
                                                 components=("@method", "@path", "x-moltrust-did")),
            "unregistered_did": rfc.signed_post(priv, factory.new_did(), EVALUATE, body()),
        }
        for name, (raw_a, h_a) in attacks.items():
            r = await c.post(EVALUATE, content=raw_a, headers=h_a)
            assert r.status_code == 401, (name, r.status_code, r.text[:200])

        raw_d, h_d = rfc.signed_post(priv, did, EVALUATE, body())
        _r2, h_e = rfc.signed_post(priv, did, EVALUATE, json.loads(raw_d))
        h_d = dict(h_d)
        h_d["Signature-Input"] = h_d["Signature-Input"] + ", " + h_e["Signature-Input"].replace("sig1=", "sig2=")
        h_d["Signature"] = h_d["Signature"] + ", " + h_e["Signature"].replace("sig1=", "sig2=")
        assert (await c.post(EVALUATE, content=raw_d, headers=h_d)).status_code == 401

        raw_ok, h_ok = rfc.signed_post(priv, did, EVALUATE, body())
        ok = await c.post(EVALUATE, content=raw_ok, headers=h_ok)
    assert ok.status_code == 200 and ok.json()["verdict"] == "ALLOW"


@pytest.mark.asyncio
async def test_c168_backdated_timestamp_overridden_by_server_clock(pool):
    """C168: a caller's action_context.timestamp from 2001 is replaced by the server time in the stored, signed record; silence: the stored record verifies against its signature."""
    from app.enforcement.verdict_sign import verify_verdict
    did, h, ref, vc = await _subject(pool, validity={"not_after": "2002-01-01T00:00:00Z"})
    before = dt.datetime.now(dt.timezone.utc)
    async with lab.client(_app()) as c:
        r = await _eval(c, h, did, ref, vc, timestamp="2001-06-01T00:00:00Z")
    after = dt.datetime.now(dt.timezone.utc)
    b = r.json()
    assert b["verdict"] == "DENY"
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM aae_evaluations WHERE eval_id = $1", b["eval_id"])
    ac = json.loads(row["action_context"]) if isinstance(row["action_context"], str) else row["action_context"]
    ts = dt.datetime.fromisoformat(ac["timestamp"])
    assert before - dt.timedelta(seconds=2) <= ts <= after + dt.timedelta(seconds=2)
    evs = json.loads(row["evaluations"]) if isinstance(row["evaluations"], str) else row["evaluations"]
    record = {"eval_id": row["eval_id"], "aae_ref": row["aae_ref"], "agent_did": row["agent_did"],
              "action_context": ac, "evaluations": evs, "verdict": row["verdict"],
              "value_source": row["value_source"], "evaluator_version": row["evaluator_version"],
              "timestamp": ac["timestamp"], "nonce": row["nonce"]}
    assert verify_verdict(record, row["verdict_signature"])


@pytest.mark.asyncio
async def test_c169_same_agent_and_nonce_rejected_second_time(pool):
    """C169: the same evaluation sent twice with an identical nonce is DENY replay the second time and leaves one row; silence: distinct nonces are each evaluated ALLOW."""
    did, h, ref, vc = await _subject(pool)
    nonce = uuid.uuid4().hex
    async with lab.client(_app()) as c:
        first = (await _eval(c, h, did, ref, vc, nonce=nonce)).json()
        second = (await _eval(c, h, did, ref, vc, nonce=nonce)).json()
        others = [(await _eval(c, h, did, ref, vc)).json()["verdict"] for _ in range(2)]
    assert first["verdict"] == "ALLOW"
    assert second["verdict"] == "DENY" and second["eval_id"] is None
    assert others == ["ALLOW", "ALLOW"]
    async with pool.acquire() as conn:
        n = await conn.fetchval("SELECT count(*) FROM aae_evaluations WHERE agent_did = $1 AND nonce = $2",
                                did, nonce)
    assert n == 1
