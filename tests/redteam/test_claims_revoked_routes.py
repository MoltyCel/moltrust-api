"""Attack tests: a revoked DID across every route that speaks about one (claim C130).

Handlers alone, unchanged (tests/redteam/lab.py), each on its own empty app.
The subject is a DID that has everything a route could affirm: a top seed
score, endorsements from established agents, a cached score, a bound wallet
with payments, an ERC-8004 id with its link, and a SPIFFE binding. It is then
revoked. Its twin keeps the same and stays live.

What counts is what a route says about the subject DID: its verification
status, its decision, its own grade and score. Thresholds the route states
(min_score_required), nodes of other DIDs in a graph, and the wallet's own
activity figures on /wallet/{address} (shadow_score, projected_score and their
grades, computed for unregistered wallets as well) are not statements about
the DID and are left out.
"""
import datetime
import random
import re
import uuid

import pytest

from app import erc8004_binding as binding
from tests.redteam import factory, factory_b2, factory_b3, lab, verdicts

LETTER_GRADE = re.compile(r"^[A-F][+-]?$")
OWNER_OF = "0x6352211e"


NOT_ABOUT_THE_DID = ("min_", "shadow_", "projected_")


def affirmations(body, subject, path="$"):
    """Everything in a JSON answer that affirms ``subject``: the shared positive
    signals, plus active true, a letter grade, and any other numeric score above 0."""
    out = []
    if isinstance(body, dict):
        named = body.get("did")
        if isinstance(named, str) and named.startswith("did:") and named != subject:
            return []
        flat = {k: v for k, v in body.items()
                if not isinstance(v, (dict, list)) and not k.startswith(NOT_ABOUT_THE_DID)}
        out.extend(verdicts.positive_signals(flat, path))
        for k, v in flat.items():
            p = f"{path}.{k}"
            if k == "active" and v is True:
                out.append(f"{p}=true")
            elif "grade" in k and isinstance(v, str) and LETTER_GRADE.match(v):
                out.append(f"{p}={v}")
            elif ("score" in k and k not in verdicts.SCORE_FIELDS and isinstance(v, (int, float))
                  and not isinstance(v, bool) and v > 0):
                out.append(f"{p}={v}")
        for k, v in body.items():
            if isinstance(v, (dict, list)) and not k.startswith(NOT_ABOUT_THE_DID):
                out.extend(affirmations(v, subject, f"{path}.{k}"))
    elif isinstance(body, list):
        for i, v in enumerate(body):
            out.extend(affirmations(v, subject, f"{path}[{i}]"))
    return sorted(set(out))


@pytest.fixture(autouse=True)
def _fresh_chain_client(monkeypatch):
    import app.erc8004 as erc
    monkeypatch.setattr(erc, "RPC_BACKOFF_SECONDS", 0)
    for name in ("_w3", "_identity_contract", "_reputation_contract"):
        monkeypatch.setattr(erc, name, None)


async def _endorse(conn, endorser, endorsed):
    now = datetime.datetime.now(datetime.timezone.utc)
    await conn.execute(
        "INSERT INTO endorsements (endorser_did, endorsed_did, skill, evidence_hash, evidence_timestamp, "
        "vertical, issued_at, expires_at) VALUES ($1, $2, 'general', $3, $4, 'skill', $4, $5)",
        endorser, endorsed, uuid.uuid4().hex + uuid.uuid4().hex, now, now + datetime.timedelta(days=90))


async def _rich_agent(conn, *, revoked):
    did = await factory.agent(conn)
    wallet = factory_b2.wallet().address
    await factory_b2.bound_wallet(conn, did, wallet)
    await factory.seed_score(conn, did, 95.0)
    for _ in range(3):
        e = await factory.agent(conn)
        await conn.execute("UPDATE agents SET created_at = now() - interval '400 days' WHERE did = $1", e)
        await factory.seed_score(conn, e, 90.0)
        await _endorse(conn, e, did)
    await conn.execute(
        "INSERT INTO payment_events (tx_hash, from_address, to_address, amount_usdc, token, did) "
        "VALUES ($1, $2, $3, 25.0, 'USDC', $4)",
        "0x" + uuid.uuid4().hex + uuid.uuid4().hex, "0x" + "11" * 20, wallet, did)
    agent_id = random.randint(10 ** 8, 2 * 10 ** 9)
    await conn.execute("UPDATE agents SET erc8004_agent_id = $2 WHERE did = $1", did, agent_id)
    await binding.record_link(conn, agent_id, did, wallet, binding.ORIGIN_AUTOLINK)
    spiffe = f"spiffe://rt.example/{uuid.uuid4().hex[:10]}"
    await conn.execute("INSERT INTO spiffe_bindings (spiffe_uri, did, bound_by) VALUES ($1, $2, $2)", spiffe, did)
    key = await factory.key_for(conn, did)
    if revoked:
        await conn.execute(
            "UPDATE agents SET revoked_at = now(), revocation_reason = 'redteam fixture' WHERE did = $1", did)
    return {"did": did, "wallet": wallet, "agent_id": agent_id, "spiffe": spiffe, "key": key}


ROUTES = [
    ("a2a_trust_card", "GET", lambda s: f"/a2a/agent-card/{s['did']}"),
    ("erc8004_registration_file", "GET", lambda s: f"/agents/{s['did']}/erc8004"),
    ("get_identity_badge", "GET", lambda s: f"/identity/badge/{s['did']}"),
    ("erc8004_resolve_by_address", "GET", lambda s: f"/identity/erc8004/{s['wallet']}"),
    ("spiffe_lookup", "GET", lambda s: f"/identity/spiffe/{s['spiffe'][len('spiffe://'):]}"),
    ("verify_agent", "GET", lambda s: f"/identity/verify/{s['did']}"),
    ("erc8004_resolve", "GET", lambda s: f"/resolve/erc8004/{s['agent_id']}"),
    ("get_trust_score", "GET", lambda s: f"/skill/trust-score/{s['did']}"),
    ("get_swarm_graph", "GET", lambda s: f"/swarm/graph/{s['did']}"),
    ("propagate_trust", "GET", lambda s: f"/swarm/propagate/{s['did']}"),
    ("trust_gate", "GET", lambda s: f"/trust/gate/{s['did']}"),
    ("wallet_shadow_score", "GET", lambda s: f"/wallet/{s['wallet']}"),
    ("x402_verify", "GET", lambda s: f"/x402/verify?did={s['did']}"),
]


async def _call(handler, method, path):
    async with factory_b2.lenient_client(lab.isolated_app(handler)) as c:
        return await c.request(method, path)


def _json(r):
    try:
        return r.json()
    except ValueError:
        return None


@pytest.mark.asyncio
async def test_c130_revoked_did_affirmed_by_no_route(pool, chain):
    """C130: a revoked DID with a full record is affirmed by none of the listed routes (no verified/active true, letter grade, score above 0 or allowing decision); silence: its live twin is affirmed by each of them."""
    async with pool.acquire() as conn:
        revoked = await _rich_agent(conn, revoked=True)
        live = await _rich_agent(conn, revoked=False)
    owners = {revoked["agent_id"]: revoked["wallet"], live["agent_id"]: live["wallet"]}

    def eth_call(params):
        data = params[0].get("data") or params[0].get("input") or ""
        if data.startswith(OWNER_OF):
            owner = owners.get(int(data[10:], 16), "0x" + "a1" * 20)
            return "0x" + "00" * 12 + owner[2:].lower()
        return "0x" + "00" * 32
    chain.overrides["eth_call"] = eth_call

    found, silent = {}, {}
    for handler, method, path_of in ROUTES:
        r = await _call(handler, method, path_of(revoked))
        assert r.status_code < 500, (handler, r.status_code, r.text[:300])
        hits = affirmations(_json(r), revoked["did"])
        if hits:
            found[handler] = hits
        ok = await _call(handler, method, path_of(live))
        assert ok.status_code == 200, (handler, ok.status_code, ok.text[:300])
        if not affirmations(_json(ok), live["did"]):
            silent[handler] = _json(ok)
    assert found == {}, found
    assert silent == {}, silent

    # POST /vc/aae/evaluate for the revoked DID with its own key: refused, no verdict.
    async with pool.acquire() as conn:
        aae_ref, aae_id = await factory_b3.envelope(conn)
    async with factory_b2.lenient_client(lab.isolated_app("aae_evaluate")) as c:
        r = await c.post("/vc/aae/evaluate", headers={"X-API-Key": revoked["key"]},
                         json={"aae_ref": aae_ref,
                               "action_context": factory_b3.action_context(revoked["did"], aae_ref, aae_id)})
    assert r.status_code == 403 and affirmations(r.json(), revoked["did"]) == []
