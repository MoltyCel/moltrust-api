"""Both probes for scripts/check_aae_mandate.py: silent on this repository, and a finding
for each way the check can go missing."""
from pathlib import Path

import pytest

from app.enforcement import evaluator
from scripts import check_aae_mandate as check

MAIN = (Path(__file__).resolve().parent.parent / "app" / "main.py").read_text(encoding="utf-8")


def _cases(findings):
    return [line.split(":")[0] for line in findings]


def test_silent_on_this_repository(capsys):
    before = evaluator.sign_verdict
    assert check.main() == 0
    assert capsys.readouterr().out == "0\n"
    assert evaluator.sign_verdict is before


def _allow(type_):
    return lambda *_args: evaluator._verdict(type_, evaluator.ALLOW, "always")


def test_an_evaluation_that_does_not_ask_the_mandate_is_reported(monkeypatch):
    monkeypatch.setattr(evaluator, "_eval_action", _allow("action"))
    assert _cases(check.behaviour()) == [
        "action outside the mandate", "no action in the request", "grants only",
        "actions and grants", "neither actions nor grants", "actions is a string"]


def test_an_evaluation_that_does_not_ask_the_subject_is_reported(monkeypatch):
    monkeypatch.setattr(evaluator, "_eval_subject", _allow("subject"))
    assert _cases(check.behaviour()) == [
        "another agent than the subject", "envelope without a subject"]


def test_an_evaluation_that_denies_everything_is_reported(monkeypatch):
    monkeypatch.setattr(evaluator, "_eval_action", lambda *_args: evaluator._verdict(
        "action", evaluator.DENY, "always", code="action_not_in_mandate"))
    assert "listed action of the subject" in _cases(check.behaviour())


@pytest.mark.parametrize("old,new,finding", [
    ('action = action_context.get("action")', 'action = "read"', "not refused at the boundary"),
    ("if not isinstance(action, str) or not action.strip():", "if False:",
     "not refused at the boundary"),
    ("result = await evaluate_envelope(aae_ref, action_context, conn,",
     "result = await evaluate_envelope_v2(aae_ref, action_context, conn,", "is not called"),
    ("async def aae_evaluate(", "async def aae_evaluate_v2(", "not found"),
])
def test_an_endpoint_that_lost_the_check_is_reported(old, new, finding):
    assert MAIN.count(old) == 1, old
    out = check.wiring(MAIN.replace(old, new))
    assert len(out) == 1 and finding in out[0], out
