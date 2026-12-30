"""An AAE is refused before its validFrom, and in a form the draft does not allow.

draft-kroehl-agentic-trust-aae-03 §2.4: a relying party must not accept an AAE before
the later of validFrom and validity.not_before; §5 step 9 applies this to every
ancestor. POST /vc/aae/submit and POST /vc/aae/evaluate read only validity.not_before
(ops FIX-AAE-VALIDFROM-1225).

§5 step 2 has an AAE rejected when a member has the wrong JSON type. Submit asked only
whether mandate, constraints and validity are there (ops FIX-AAE-SUBMIT-FORMEN-1225).

Everything here goes through the two endpoints with really signed envelopes. Envelope
and evaluation rows stay, both tables are append-only.

Invariant: docs/invariants/c-aae-valid-from-and-form.yaml.
"""
import json
import uuid
from datetime import datetime, timedelta, timezone

import asyncpg
import pytest

from app.enforcement.envelope_store import persist_envelope
from tests.test_aae_ancestor_revocation import (  # noqa: F401 - fixtures
    _chain, _no_rate_limit, _stored, agent,
)
from tests.test_delegation_chain import DB

PAST, FUTURE = "2026-01-01T00:00:00Z", "2098-01-01T00:00:00Z"


def _aae(vc):
    return vc["credentialSubject"]["aae"]


def _at(index, change):
    """A patch for _chain that changes only the envelope at `index` (0 is the root)."""
    return lambda depth, vc: change(vc) if depth == index else None


def _valid_from(value):
    return lambda vc: vc.__setitem__("validFrom", value)


async def _refused(client, chain):
    r = await chain.submit(client)
    assert r.status_code == 422, r.text
    assert await _stored(chain.leaf["id"]) == 0
    return r.json()


async def _persist(chain, raw, ancestors=None):
    vc, aae = chain.leaf, _aae(chain.leaf)
    conn = await asyncpg.connect(**DB)
    try:
        return await persist_envelope(
            conn, aae_id=vc["id"], issuer_did=vc["issuer"], envelope_signature=chain.jws[-1],
            mandate=aae["mandate"], constraints=aae["constraints"], validity=aae["validity"],
            aae_version="1.0", taxonomy_version="1.0", raw_canonical=raw,
            issuer_trust_tier="trusted", ancestors=ancestors)
    finally:
        await conn.close()


async def _store(chain, ancestors=None):
    """The rows as submit wrote them before it read validFrom, or with other records."""
    return await _persist(chain, json.dumps(chain.leaf).encode(), ancestors)


def _record(vc, **more):
    return {"aae_id": vc["id"], "issuer_did": vc["issuer"],
            "subject_did": vc["credentialSubject"]["id"], "revocation_check": None, **more}


def _denials(answer):
    assert answer["verdict"] == "DENY", answer
    return [(e["type"], e["code"], e["class"]) for e in answer["evaluations"]
            if e["verdict"] == "DENY"]


# ---------------- submit: validFrom ----------------

async def test_submit_refuses_the_presented_aae_before_its_valid_from(async_client, agent):  # noqa: F811
    chain = await _chain(agent, links=0, patch=_at(0, _valid_from(FUTURE)))
    out = await _refused(async_client, chain)
    assert out["code"] == "valid_from_in_future" and "ancestor" not in out
    assert FUTURE in out["detail"]


@pytest.mark.parametrize("index", [0, 1])
async def test_submit_refuses_an_ancestor_before_its_valid_from(async_client, agent, index):  # noqa: F811
    chain = await _chain(agent, links=2, with_check=False, patch=_at(index, _valid_from(FUTURE)))
    out = await _refused(async_client, chain)
    assert (out["code"], out["ancestor"]) == (
        "ancestor_valid_from_in_future", chain.vcs[index]["id"])


@pytest.mark.parametrize("index", [0, 1], ids=["parent", "presented"])
@pytest.mark.parametrize("value", ["tomorrow", 5, True, "", [], "2026-01-01T00:00:00",
                                   "0001-01-01T00:00:00+23:59"])
async def test_submit_refuses_a_valid_from_that_is_no_timestamp(async_client, agent,  # noqa: F811
                                                                index, value):
    chain = await _chain(agent, with_check=False, patch=_at(index, _valid_from(value)))
    out = await _refused(async_client, chain)
    assert "validFrom" in out["detail"] and chain.vcs[index]["id"] in out["detail"]


# ---------------- evaluate: envelopes that are already stored ----------------

async def test_evaluate_denies_a_stored_aae_before_its_valid_from(async_client, agent):  # noqa: F811
    chain = await _chain(agent, links=0, patch=_at(0, _valid_from(FUTURE)))
    out = await chain.evaluate(async_client, await _store(chain))
    # Class P like an action before not_before: the agent acts ahead of its authority.
    assert _denials(out) == [("validity", "valid_from_in_future", "P")]
    assert [e["type"] for e in out["evaluations"] if e["type"] not in ("subject", "action")] == [
        "validity"]


async def test_evaluate_denies_an_ancestor_before_its_valid_from(async_client, agent):  # noqa: F811
    chain = await _chain(agent, links=2, with_check=False, patch=_at(0, _valid_from(FUTURE)))
    ref = await _store(chain, [_record(chain.vcs[1], valid_from=None),
                               _record(chain.vcs[0], valid_from=FUTURE)])
    out = await chain.evaluate(async_client, ref)
    assert _denials(out) == [("ancestor_validity", "ancestor_valid_from_in_future", "O")]
    assert [e["ancestor"] for e in out["evaluations"] if e["verdict"] == "DENY"] == [
        chain.vcs[0]["id"]]


async def test_evaluate_denies_a_chain_stored_without_the_valid_from(async_client, agent):  # noqa: F811
    """Stored before the validFrom of an ancestor was recorded: nobody can say whether
    it has been reached, and the reason names the way out."""
    chain = await _chain(agent, with_check=False, patch=_at(0, _valid_from(FUTURE)))
    out = await chain.evaluate(async_client, await _store(chain, [_record(chain.vcs[0])]))
    assert _denials(out) == [("ancestor_validity", "ancestor_valid_from_not_recorded", "O")]
    assert "new id" in out["reason"]


async def test_evaluate_denies_an_envelope_it_cannot_read(async_client, agent):  # noqa: F811
    chain = await _chain(agent, links=0)
    ref = await _persist(chain, b"not json " + uuid.uuid4().hex.encode())
    out = await chain.evaluate(async_client, ref)
    assert ("validity", "valid_from_unreadable", "O") in _denials(out)


# ---------------- submit: members of the wrong JSON type ----------------

def _member(name, value):
    return lambda vc: _aae(vc).__setitem__(name, value)


def _delegation(value):
    return lambda vc: _aae(vc)["mandate"].__setitem__("delegation", value)


WRONG_FORMS = {
    "mandate-string": (_member("mandate", "read"), "mandate"),
    "mandate-array": (_member("mandate", ["read"]), "mandate"),
    "mandate-null": (_member("mandate", None), "mandate"),
    "validity-string": (_member("validity", "always"), "validity"),
    "validity-null": (_member("validity", None), "validity"),
    "constraints-string": (_member("constraints", "none"), "constraints"),
    "constraints-entry-string": (_member("constraints", {"geo_fence": "EU"}), "constraints"),
    "delegation-string": (_delegation("did:moltrust:0000000000000000"), "delegation"),
    "delegation-array": (_delegation([]), "delegation"),
    "delegation-null": (_delegation(None), "delegation"),
}


@pytest.mark.parametrize("index", [0, 1], ids=["parent", "presented"])
@pytest.mark.parametrize("form", WRONG_FORMS)
async def test_submit_refuses_a_member_of_the_wrong_type(async_client, agent, form, index):  # noqa: F811
    change, member = WRONG_FORMS[form]
    chain = await _chain(agent, with_check=False, patch=_at(index, change))
    out = await _refused(async_client, chain)
    assert member in out["detail"]


@pytest.mark.parametrize("form", WRONG_FORMS)
async def test_submit_refuses_the_wrong_type_without_a_parent(async_client, agent, form):  # noqa: F811
    change, member = WRONG_FORMS[form]
    chain = await _chain(agent, links=0, patch=_at(0, change))
    out = await _refused(async_client, chain)
    assert member in out["detail"]


@pytest.mark.parametrize("name,value", [("depth", "absent"), ("depth", "x"), ("depth", None),
                                        ("max_depth", "absent"), ("max_depth", [])])
async def test_submit_refuses_a_parent_with_an_unreadable_depth(async_client, agent,  # noqa: F811
                                                                name, value):
    def change(vc):
        delegation = _aae(vc)["mandate"]["delegation"]
        delegation[name] = value
        if value == "absent":
            del delegation[name]
    chain = await _chain(agent, links=2, with_check=False, patch=_at(1, change))
    out = await _refused(async_client, chain)
    assert "delegation" in out["detail"]


# ---------------- silence probes ----------------

@pytest.mark.parametrize("value", [PAST, "2026-01-01T01:00:00.5+01:00", None])
@pytest.mark.parametrize("links", [0, 2])
async def test_a_valid_from_that_has_passed_changes_nothing(async_client, agent, links, value):  # noqa: F811
    chain = await _chain(agent, links=links, with_check=False,
                         patch=lambda _depth, vc: _valid_from(value)(vc))
    r = await chain.submit(async_client)
    assert r.status_code == 200, r.text
    out = await chain.evaluate(async_client, r.json()["aae_ref"])
    assert out["verdict"] == "ALLOW", out


async def test_the_clock_skew_of_not_before_applies(async_client, agent):  # noqa: F811
    soon = (datetime.now(timezone.utc) + timedelta(seconds=20)).isoformat()
    chain = await _chain(agent, with_check=False, patch=lambda _depth, vc: _valid_from(soon)(vc))
    r = await chain.submit(async_client)
    assert r.status_code == 200, r.text
    out = await chain.evaluate(async_client, r.json()["aae_ref"])
    assert out["verdict"] == "ALLOW", out


async def test_an_envelope_off_the_path_does_not_count(async_client, agent):  # noqa: F811
    chain = await _chain(agent, with_check=False)
    other = await _chain(agent, with_check=False, patch=_at(0, _valid_from(FUTURE)))
    r = await chain.submit(async_client, extra=[other.jws[0]])
    assert r.status_code == 200, r.text


async def test_a_future_not_before_is_stored_and_denied_at_evaluate(async_client, agent):  # noqa: F811
    """Unchanged: submit leaves the validity window to evaluate."""
    chain = await _chain(agent, links=0, patch=_at(
        0, lambda vc: _aae(vc)["validity"].__setitem__("not_before", "2027-12-01T00:00:00Z")))
    r = await chain.submit(async_client)
    assert r.status_code == 200, r.text
    out = await chain.evaluate(async_client, r.json()["aae_ref"])
    assert out["verdict"] == "DENY", out
