"""K4-08 / K4-09: a sports commit is validated before it can take an anchor slot.

POST /sports/fantasy/lineups/commit and POST /sports/predictions/commit hash the
payload, anchor the hash on Base (one slot of the shared daily anchor budget)
and only then store it as jsonb. A NaN or an Infinity in the payload was
accepted by the model, so the request failed at the insert, after the anchor,
and every retry could take another slot. Since ops KLASSEN-SWEEP-1219 the
model refuses such a value with 422 and the handler, the anchor and the signer
are never reached.

DB-free: the pool is a stand-in, the anchor, the credential issuer and the
inserts are recorders. Nothing here signs or reaches a node.
"""
import contextlib
import datetime
import json

import pytest
from fastapi.testclient import TestClient

import app.main as m

DID = "did:moltrust:" + "4b4b" * 4
CALLS = []


class Conn:
    async def fetchval(self, sql, *args):
        return None

    async def fetchrow(self, sql, *args):
        return None

    async def fetch(self, sql, *args):
        return []

    async def execute(self, sql, *args):
        return "OK"

    @contextlib.asynccontextmanager
    async def transaction(self):
        yield


class Pool:
    @contextlib.asynccontextmanager
    async def acquire(self):
        yield Conn()


def _future():
    dt = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=3)
    return dt.isoformat().replace("+00:00", "Z")


@pytest.fixture
def client(monkeypatch, status_position):
    CALLS.clear()

    async def resolve(conn, key):
        return DID

    async def no_refusal(conn, actor, parties=None):
        return None

    async def exists(conn, did):
        return True

    async def anchor_for_agents(conn, dids, payload, timestamp):
        CALLS.append("anchor_for_agents")
        return None, "recorded"

    async def anchor_to_base(*a, **k):
        CALLS.append("anchor_to_base")
        return None

    async def claim_slot(*a, **k):
        CALLS.append("_claim_anchor_slot")
        return False, None

    def issue_credential(did, data, **kw):
        CALLS.append("issue_fantasy_lineup_credential")
        return {"stub": True}

    async def insert_lineup(*a, **k):
        CALLS.append("insert_lineup")
        return {"id": 1}

    async def insert_prediction(*a, **k):
        CALLS.append("insert_prediction")
        return {"created_at": datetime.datetime.now(datetime.timezone.utc)}

    monkeypatch.setattr(m, "db_pool", Pool())
    monkeypatch.setattr(m.limiter, "enabled", False)
    monkeypatch.setattr(m, "resolve_did_from_api_key", resolve)
    monkeypatch.setattr(m._revocation_guard, "refusal", no_refusal)
    monkeypatch.setattr(m, "_sp_agent_exists", exists)
    monkeypatch.setattr(m, "anchor_for_agents", anchor_for_agents)
    monkeypatch.setattr(m, "anchor_to_base", anchor_to_base)
    monkeypatch.setattr(m, "_claim_anchor_slot", claim_slot)
    monkeypatch.setattr(m, "issue_fantasy_lineup_credential", issue_credential)
    monkeypatch.setattr(m, "insert_lineup", insert_lineup)
    monkeypatch.setattr(m, "insert_prediction", insert_prediction)
    m.app.dependency_overrides[m.verify_api_key] = lambda: "mt_test_key"
    try:
        yield TestClient(m.app, raise_server_exceptions=False)
    finally:
        m.app.dependency_overrides.pop(m.verify_api_key, None)


def _post(client, path, payload):
    # json.dumps writes NaN / Infinity as the bare tokens a hostile client sends;
    # httpx's own json= refuses to encode them.
    return client.post(path, content=json.dumps(payload),
                       headers={"content-type": "application/json"})


def _lineup(**over):
    body = {"agent_did": DID, "contest_id": "k4-contest", "platform": "custom",
            "sport": "soccer", "contest_start_iso": _future(),
            "lineup": {"players": ["a", "b"], "captain_weight": 1.5}}
    body.update(over)
    return body


def _prediction(**over):
    body = {"agent_did": DID, "event_id": "test-evt-kfour-nonfinite",
            "prediction": {"winner": "home", "confidence": 0.7},
            "event_start": _future()}
    body.update(over)
    return body


NOT_REACHED = {"anchor_for_agents", "anchor_to_base", "_claim_anchor_slot",
               "issue_fantasy_lineup_credential", "insert_lineup", "insert_prediction"}


# --- the stand-ins reach the anchor on a valid payload (else the tests below prove nothing)

def test_a_valid_lineup_reaches_the_anchor_once(client):
    r = _post(client, "/sports/fantasy/lineups/commit", _lineup())
    assert r.status_code == 201, r.text
    assert CALLS.count("anchor_for_agents") == 1, CALLS


def test_a_valid_prediction_reaches_the_anchor_once(client):
    r = _post(client, "/sports/predictions/commit", _prediction())
    assert r.status_code == 200, r.text
    assert CALLS.count("anchor_for_agents") == 1, CALLS


# --- K4-08 ---------------------------------------------------------------------------

@pytest.mark.parametrize("over", [
    {"lineup": {"players": ["a"], "w": float("nan")}},
    {"lineup": {"players": ["a"], "w": float("inf")}},
    {"lineup": {"nested": [{"w": float("-inf")}]}},
    {"projected_score": float("nan")},
    {"projected_score": "nan"},
    {"projected_score": float("inf")},
    {"entry_fee_usd": float("inf")},
    {"confidence": float("nan")},
], ids=["lineup-nan", "lineup-inf", "lineup-nested-neg-inf", "projected-nan",
        "projected-nan-string", "projected-inf", "entry-fee-inf", "confidence-nan"])
def test_a_non_finite_lineup_value_is_422_and_takes_no_slot(client, over):
    r = _post(client, "/sports/fantasy/lineups/commit", _lineup(**over))
    assert r.status_code == 422, r.text
    assert not NOT_REACHED & set(CALLS), f"reached before validation: {CALLS}"


# --- K4-09 ---------------------------------------------------------------------------

@pytest.mark.parametrize("prediction", [
    {"winner": "home", "confidence": float("nan")},
    {"winner": "home", "score": [1, float("inf")]},
    {"deep": {"x": float("-inf")}},
], ids=["nan", "inf-in-list", "nested-neg-inf"])
def test_a_non_finite_prediction_is_422_and_takes_no_slot(client, prediction):
    r = _post(client, "/sports/predictions/commit", _prediction(prediction=prediction))
    assert r.status_code == 422, r.text
    assert not NOT_REACHED & set(CALLS), f"reached before validation: {CALLS}"


def test_the_422_body_is_valid_json(client):
    """The refusal echoes the input; a NaN in it must not turn the 422 into a 500."""
    r = _post(client, "/sports/fantasy/lineups/commit", _lineup(projected_score=float("nan")))
    assert r.status_code == 422, r.text

    def refuse(token):
        raise AssertionError(f"422 body carries the non-JSON token {token}")

    json.loads(r.text, parse_constant=refuse)


# --- helpers in app/finite_model.py ----------------------------------------------------

def test_require_finite_json():
    from app.finite_model import require_finite_json
    ok = {"a": [1, 2.5, {"b": None, "c": "nan"}]}
    assert require_finite_json(ok) is ok
    for bad in ({"a": float("nan")}, [float("inf")], {"a": {"b": [float("-inf")]}}):
        with pytest.raises(ValueError):
            require_finite_json(bad)


def test_json_safe():
    from app.finite_model import json_safe
    assert json_safe({"a": [float("nan"), float("inf"), float("-inf"), 1.5, "x"]}) == \
        {"a": ["nan", "inf", "-inf", 1.5, "x"]}
