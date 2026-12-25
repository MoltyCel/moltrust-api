"""POST /identity/erc8004/register stores `description` (ops FIX-ERC8004-BESCHREIBUNG-1224).

Reproduced 25.12.2026: the route accepted a description of up to 1024
characters, wrote it nowhere and answered 200 without a word about it.
`ignored_fields` stayed silent as well, because the model knows the field.
/identity/register writes the same field to agent_profile.declared_description.

No database: the stand-in pool of tests/test_register_referral.py, with
store_declared recorded instead of executed.
"""
import uuid

import pytest

import app.main as m
from app import agent_profile, erc8004
from tests.test_register_referral import env  # noqa: F401  (fixture)

NAME_FIELD = {"register": "display_name", "erc8004/register": "name"}


@pytest.fixture
def stored(env, monkeypatch):  # noqa: F811
    calls = {}

    async def store(conn, did, **fields):
        calls[did] = fields

    async def archive(*a, **k):
        return None

    monkeypatch.setattr(agent_profile, "store_declared", store)
    monkeypatch.setattr(m._vc_archive, "archive", archive)
    monkeypatch.setattr(erc8004, "register_onchain_agent",
                        lambda did: {"agent_id": None, "tx_hash": None, "status": "recorded"})
    return calls


@pytest.mark.parametrize("route", sorted(NAME_FIELD))
def test_the_description_is_stored(env, stored, route):  # noqa: F811
    r = env[-1].post(f"/identity/{route}", json={
        NAME_FIELD[route]: f"d-{uuid.uuid4().hex[:6]}", "platform": "base",
        "description": "Checks invoices"})
    assert r.status_code == 200, r.text
    assert "ignored_fields" not in r.json()
    did = r.json().get("did") or r.json()["moltrust_did"]
    assert stored.get(did, {}).get("description") == "Checks invoices"


def test_no_description_is_stored_as_none(env, stored):  # noqa: F811
    r = env[-1].post("/identity/erc8004/register", json={
        "name": f"d-{uuid.uuid4().hex[:6]}", "platform": "base"})
    assert r.status_code == 200, r.text
    assert stored[r.json()["moltrust_did"]] == {"description": None}


def test_a_nul_character_is_refused_before_anything_is_written(env, stored):  # noqa: F811
    r = env[-1].post("/identity/erc8004/register", json={
        "name": f"d-{uuid.uuid4().hex[:6]}", "platform": "base",
        "description": "Checks\x00invoices"})
    assert r.status_code == 422, r.text
    assert "NUL" in r.text
    assert stored == {}


def test_openapi_says_what_becomes_of_both_fields():
    props = m.ERC8004RegisterRequest.model_json_schema()["properties"]
    assert "Stored" in props["description"]["description"]
    assert "not stored" in props["wallet_address"]["description"]
