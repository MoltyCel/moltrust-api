"""Both probes for scripts/check_ancestor_revocation.py: silent on this repository,
and a finding for each way the check can go missing."""
from pathlib import Path

import pytest

from app import egress
from app.enforcement import evaluator
from scripts import check_ancestor_revocation as check

REPO = Path(__file__).resolve().parent.parent
MAIN = (REPO / "app" / "main.py").read_text(encoding="utf-8")
EVALUATOR = (REPO / "app" / "enforcement" / "evaluator.py").read_text(encoding="utf-8")


def test_silent_on_this_repository():
    assert check.wiring(MAIN, EVALUATOR) == []
    before = egress.afetch
    assert check.behaviour() == []
    assert egress.afetch is before


def _without(source, old, new):
    assert source.count(old) == 1, old
    return source.replace(old, new)


@pytest.mark.parametrize("old,new,finding", [
    ("denial = ancestor_denial(await eval_ancestor_revocation(v[\"ancestors\"]))",
     "denial = None", "no refusal"),
    ("        if denial:\n            return JSONResponse(status_code=422,",
     "        if denial:\n            logger.info(\"denied\")\n        if False:\n"
     "            return JSONResponse(status_code=422,", "no refusal"),
    ("                ancestors=v[\"ancestors\"],\n", "", "not given the ancestors"),
    ("async def aae_submit(", "async def aae_submit_v2(", "handler not found"),
])
def test_a_submit_that_lost_the_check_is_reported(old, new, finding):
    out = check.wiring(_without(MAIN, old, new), EVALUATOR)
    assert len(out) == 1 and finding in out[0], out


def test_an_evaluation_that_lost_the_check_is_reported():
    source = _without(EVALUATOR, "evaluations.extend(await _eval_stored_ancestors(\n"
                                 "                            mandate, mandate_ref, conn, now))",
                      "pass")
    out = check.wiring(MAIN, source)
    assert len(out) == 1 and "stored ancestors" in out[0], out


def test_a_lookup_that_lets_everything_pass_is_reported(monkeypatch):
    async def passes(ancestors):
        return []
    monkeypatch.setattr(evaluator, "eval_ancestor_revocation", passes)
    out = check.behaviour()
    assert [line.split(":")[0] for line in out] == [
        "parent revoked", "status endpoint answers 503", "answer about another AAE",
        "parent not revoked"]


def test_an_evaluation_that_does_not_ask_about_the_issuers_is_reported(monkeypatch):
    async def nobody(_conn, _dids):
        return {}
    monkeypatch.setattr(evaluator, "revoked_among", nobody)
    out = check.behaviour()
    assert [line.split(":")[0] for line in out] == [check.ISSUER_REVOKED]
