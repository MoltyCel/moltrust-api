"""Both probes for scripts/check_aae_valid_from_and_form.py: silent on this repository,
and a finding for each way the check can go missing."""
from pathlib import Path

import pytest

from app.enforcement import acceptance_gate, evaluator
from scripts import check_aae_valid_from_and_form as check

REPO = Path(__file__).resolve().parent.parent
MAIN = (REPO / "app" / "main.py").read_text(encoding="utf-8")
EVALUATOR = (REPO / "app" / "enforcement" / "evaluator.py").read_text(encoding="utf-8")


def _cases(findings):
    return [line.split(":")[0].split(", ", 1)[1] for line in findings]


def test_silent_on_this_repository():
    assert check.wiring(MAIN, EVALUATOR) == []
    before = acceptance_gate.require_current_key, acceptance_gate.verify_subject_binding
    assert check.behaviour() == []
    assert (acceptance_gate.require_current_key,
            acceptance_gate.verify_subject_binding) == before


def _without(source, old, new):
    assert source.count(old) == 1, old
    return source.replace(old, new)


@pytest.mark.parametrize("old,new,finding", [
    ("early = valid_from_denial(v[\"valid_from\"], v[\"ancestors\"])", "early = None",
     "no refusal"),
    ("        if early:\n            return JSONResponse(",
     "        if early:\n            logger.info(\"early\")\n        if False:\n"
     "            return JSONResponse(", "no refusal"),
    ("async def aae_submit(", "async def aae_submit_v2(", "not found"),
])
def test_a_submit_that_lost_the_check_is_reported(old, new, finding):
    out = check.wiring(_without(MAIN, old, new), EVALUATOR)
    assert len(out) == 1 and finding in out[0], out


@pytest.mark.parametrize("old,new,callee", [
    ("vw = _eval_validity_window(validity, now)", "vw = {\"verdict\": ALLOW}",
     "_eval_validity_window"),
    ("vw = _eval_stored_valid_from(env[\"raw_canonical\"], now) or vw", "pass",
     "_eval_stored_valid_from"),
    ("return _eval_ancestor_valid_from(ancestors, now) + (", "return [] + (",
     "_eval_ancestor_valid_from"),
])
def test_an_evaluation_that_lost_the_check_is_reported(old, new, callee):
    out = check.wiring(MAIN, _without(EVALUATOR, old, new))
    assert len(out) == 1 and callee in out[0], out


def test_a_comparison_that_lets_everything_pass_is_reported(monkeypatch):
    monkeypatch.setattr(evaluator, "_before_valid_from", lambda _valid_from, _now: False)
    assert _cases(check.behaviour()) == [
        "presented AAE before its validFrom", "parent before its validFrom",
        "stored AAE before its validFrom", "recorded parent before its validFrom"]


def test_a_gate_that_does_not_read_the_member_types_is_reported(monkeypatch):
    monkeypatch.setattr(acceptance_gate, "_require_member_types", lambda _aae: None)
    # The other forms end in an exception inside the walk, which the gate also refuses.
    assert _cases(check.behaviour()) == ["validity is a string", "delegation is a string"]


def test_a_gate_that_does_not_ask_for_the_bounds_is_reported(monkeypatch):
    monkeypatch.setattr(acceptance_gate, "_require_bounds", lambda _vc: None)
    assert _cases(check.behaviour()) == [
        "no not_after", "no not_before", "not_after is null", "not_after is no timestamp"]


def test_an_evaluation_that_skips_a_missing_bound_is_reported(monkeypatch):
    monkeypatch.setattr(evaluator, "_eval_validity_window", lambda _validity, _now: None)
    assert _cases(check.behaviour()) == [
        "stored AAE without not_after", "stored AAE without not_before",
        "stored AAE without a window"]


def test_an_exception_the_gate_does_not_catch_is_reported(monkeypatch):
    async def walk(*_args, **_kw):
        raise RuntimeError
    monkeypatch.setattr(acceptance_gate, "verify_delegation_chain", walk)
    out = check.behaviour()
    assert "submit, no validFrom: unhandled RuntimeError, expected None" in out
