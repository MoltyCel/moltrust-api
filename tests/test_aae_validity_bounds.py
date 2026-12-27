"""An AAE without validity.not_before or validity.not_after is refused.

draft-kroehl-agentic-trust-aae-03 §2.4 has both members REQUIRED. POST /vc/aae/submit
stored an AAE without them unless it was delegated, and POST /vc/aae/evaluate skipped the
bound that was missing: an authorization without not_after never ended
(ops FIX-AAE-VALIDITY-END-1227).

Everything here goes through the two endpoints with really signed envelopes. Envelope
and evaluation rows stay, both tables are append-only.

Invariant: docs/invariants/c-aae-valid-from-and-form.yaml.
"""
import pytest

from tests.test_aae_ancestor_revocation import (  # noqa: F401 - fixtures
    _chain, _no_rate_limit, agent,
)
from tests.test_aae_valid_from import _aae, _at, _denials, _refused, _store

START, END = "2026-01-01T00:00:00Z", "2098-01-01T00:00:00Z"
OPEN = {
    "no-end": {"not_before": START},
    "end-null": {"not_before": START, "not_after": None},
    "no-start": {"not_after": END},
    "start-null": {"not_before": None, "not_after": END},
    "empty": {},
    "single-use-only": {"single_use": True},
}


def _validity(value):
    return lambda vc: _aae(vc).__setitem__("validity", dict(value))


# ---------------- submit ----------------

@pytest.mark.parametrize("form", OPEN)
async def test_submit_refuses_an_aae_without_both_bounds(async_client, agent, form):  # noqa: F811
    chain = await _chain(agent, links=0, patch=_at(0, _validity(OPEN[form])))
    out = await _refused(async_client, chain)
    missing = "not_before" if OPEN[form].get("not_before") is None else "not_after"
    assert f"validity.{missing}" in out["detail"] and chain.leaf["id"] in out["detail"]


@pytest.mark.parametrize("name", ["not_before", "not_after"])
@pytest.mark.parametrize("value", ["never", 5, True, "", [], "2098-01-01T00:00:00",
                                   "9999-12-31T23:59:59-23:59"])
async def test_submit_refuses_a_bound_that_is_no_timestamp(async_client, agent, name, value):  # noqa: F811
    chain = await _chain(agent, links=0, patch=_at(
        0, _validity({"not_before": START, "not_after": END, name: value})))
    out = await _refused(async_client, chain)
    assert f"validity.{name}" in out["detail"]


@pytest.mark.parametrize("index", [0, 1], ids=["parent", "presented"])
@pytest.mark.parametrize("form", ["no-end", "no-start"])
async def test_submit_refuses_an_open_window_in_a_chain(async_client, agent, form, index):  # noqa: F811
    """Held before too: the walk compares the windows of parent and child."""
    chain = await _chain(agent, with_check=False, patch=_at(index, _validity(OPEN[form])))
    out = await _refused(async_client, chain)
    assert "validity" in out["detail"]


# ---------------- evaluate: envelopes that are already stored ----------------

@pytest.mark.parametrize("form", OPEN)
async def test_evaluate_denies_a_stored_aae_without_both_bounds(async_client, agent, form):  # noqa: F811
    chain = await _chain(agent, links=0, patch=_at(0, _validity(OPEN[form])))
    out = await chain.evaluate(async_client, await _store(chain))
    # Class O: the issuer left the bound out, the agent did not cause it.
    assert _denials(out) == [("validity", "validity_bound_missing", "O")]
    assert "new id" in out["reason"]
    for name in ("not_before", "not_after"):
        assert (name in out["reason"]) is (OPEN[form].get(name) is None)


async def test_evaluate_denies_a_stored_aae_that_ended_without_a_start(async_client, agent):  # noqa: F811
    chain = await _chain(agent, links=0, patch=_at(0, _validity({"not_after": START})))
    out = await chain.evaluate(async_client, await _store(chain))
    assert _denials(out) == [("validity", "validity_bound_missing", "O")]


# ---------------- silence probes ----------------

@pytest.mark.parametrize("end", [END, "2098-01-01T01:00:00.5+01:00", "9999-12-31T23:59:59Z"])
async def test_a_complete_window_is_stored_and_allowed(async_client, agent, end):  # noqa: F811
    chain = await _chain(agent, links=0, patch=_at(
        0, _validity({"not_before": START, "not_after": end})))
    r = await chain.submit(async_client)
    assert r.status_code == 200, r.text
    out = await chain.evaluate(async_client, r.json()["aae_ref"])
    assert out["verdict"] == "ALLOW", out


async def test_an_expired_window_is_stored_and_denied_as_before(async_client, agent):  # noqa: F811
    """Unchanged: submit asks for the bounds, evaluate compares them with the clock."""
    chain = await _chain(agent, links=0, patch=_at(
        0, _validity({"not_before": START, "not_after": "2026-01-02T00:00:00Z"})))
    r = await chain.submit(async_client)
    assert r.status_code == 200, r.text
    out = await chain.evaluate(async_client, r.json()["aae_ref"])
    assert _denials(out) == [("validity", None, "P")]
    assert "expired" in out["reason"]
