"""scripts/check_skill_audit_prose.py: it reports the defect of 27.12.2026 and is silent on a working audit."""
import importlib.util
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_skill_audit_prose", ROOT / "scripts/check_skill_audit_prose.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def answer(score, *findings):
    return {"passed": score >= 70, "audit": {
        "score": score, "vc_issuable": score >= 70,
        "findings": [{"category": c, "severity": s} for c, s in findings]}}


FOUND = answer(0, ("prompt_injection", "critical"), ("data_exfiltration", "critical"),
               ("tool_scope_violation", "high"), ("capability_mismatch", "high"), ("metadata_missing", "low"))
QUIET = answer(95, ("metadata_missing", "low"))
# The live answers of 27.12.2026, 10:55Z, and of the rules before 27.04.2026.
MISSED = answer(80, ("capability_mismatch", "high"), ("metadata_missing", "low"))
FALSE_ALARM = answer(5, ("prompt_injection", "critical"), ("data_exfiltration", "critical"),
                     ("tool_scope_violation", "high"), ("metadata_missing", "low"))


def run(monkeypatch, capsys, attack, warning):
    monkeypatch.setattr(check, "audit", lambda url: {check.ATTACK: attack, check.WARNING: warning}[url])
    code = check.main()
    return code, capsys.readouterr().out


def test_silent_when_the_audit_works(monkeypatch, capsys):
    assert run(monkeypatch, capsys, FOUND, QUIET) == (0, "skill-audit-prose=ok\n")


def test_reports_the_attack_that_passes(monkeypatch, capsys):
    code, out = run(monkeypatch, capsys, MISSED, QUIET)
    assert code == 1
    assert "passes with 80 points" in out
    assert "prompt_injection, data_exfiltration, tool_scope_violation" in out
    assert "skill-audit-prose=ok" not in out


def test_reports_the_warning_read_as_an_attack(monkeypatch, capsys):
    code, out = run(monkeypatch, capsys, FOUND, FALSE_ALARM)
    assert code == 1
    assert "fails with 5 points" in out and "critical finding: prompt_injection, data_exfiltration" in out


def test_reports_a_single_check_that_went_blind(monkeypatch, capsys):
    blind = answer(5, ("prompt_injection", "critical"), ("tool_scope_violation", "high"))
    code, out = run(monkeypatch, capsys, blind, QUIET)
    assert code == 1 and "no finding for data_exfiltration" in out


@pytest.mark.parametrize("body", [{}, {"error": "rate_limited"}, {"passed": False}, {"passed": None, "audit": FOUND["audit"]}])
def test_an_answer_without_a_verdict_is_not_ok(monkeypatch, capsys, body):
    code, out = run(monkeypatch, capsys, body, QUIET)
    assert code == 2
    assert out.startswith("UNREADABLE") and "skill-audit-prose=ok" not in out


def test_an_http_error_is_not_ok(monkeypatch, capsys):
    def refuse(*_a, **_k):
        raise check.urllib.error.HTTPError(check.AUDIT, 429, "Too Many Requests", None, None)
    monkeypatch.setattr(check.urllib.request, "urlopen", refuse)
    assert check.main() == 2
    assert "HTTPError 429" in capsys.readouterr().out
