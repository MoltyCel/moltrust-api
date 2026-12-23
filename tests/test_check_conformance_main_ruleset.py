"""c-conformance-main-ruleset: trigger and silence (ops DEFEKT-CONF-MAINSCHUTZ-1223)."""
import copy
import pathlib

import httpx
import pytest
import yaml

from scripts import check_conformance_main_ruleset as c

ROOT = pathlib.Path(__file__).resolve().parent.parent
REPO = "did-moltrust-conformance"
CHECKS = ["vectors against the live services", "reserved names"]


def rules(ruleset_id=1):
    """The answer of GET /repos/{owner}/{repo}/rules/branches/main with the ruleset in place."""
    src = {"ruleset_source_type": "Repository", "ruleset_id": ruleset_id}
    return [
        {"type": "deletion", **src},
        {"type": "non_fast_forward", **src},
        {"type": "pull_request", "parameters": {"required_approving_review_count": 0}, **src},
        {"type": "required_status_checks", **src,
         "parameters": {"required_status_checks": [{"context": n} for n in CHECKS]}},
    ]


def run(answer, bypass=None):
    bypass = bypass or {}
    return c.befunde(lambda repo: copy.deepcopy(answer), lambda repo, i: bypass.get(i, "never"))


def test_trigger_no_rule_at_all():
    b = run([])
    assert len(b) == 1 and b[0].startswith(REPO)
    for part in ("deletion", "non_fast_forward", "pull_request", *CHECKS):
        assert part in b[0]


@pytest.mark.parametrize("kind", ["deletion", "non_fast_forward", "pull_request"])
def test_trigger_one_rule_missing(kind):
    b = run([r for r in rules() if r["type"] != kind])
    assert len(b) == 1 and kind in b[0]
    assert CHECKS[0] not in b[0]


@pytest.mark.parametrize("name", CHECKS)
def test_trigger_one_check_not_required(name):
    answer = rules()
    checks = answer[3]["parameters"]["required_status_checks"]
    answer[3]["parameters"]["required_status_checks"] = [k for k in checks if k["context"] != name]
    b = run(answer)
    assert len(b) == 1 and name in b[0]


@pytest.mark.parametrize("mode", ["always", "pull_requests_only", "exempt"])
def test_trigger_a_ruleset_that_can_be_bypassed_does_not_count(mode):
    b = run(rules(7), {7: mode})
    assert len(b) == 1 and "pull_request" in b[0] and "7" in b[0] and mode in b[0]


def test_silence_ruleset_in_place():
    assert run(rules()) == []


def test_silence_more_rules_and_checks_than_required():
    answer = rules() + [{"type": "required_signatures", "ruleset_id": 1}]
    answer[3]["parameters"]["required_status_checks"].append({"context": "another"})
    assert run(answer) == []


def test_silence_rules_spread_over_two_rulesets():
    assert run(rules(1)[:2] + rules(2)[2:]) == []


def test_silence_a_second_ruleset_with_bypass_does_not_weaken_the_first():
    assert run(rules(1) + rules(2), {2: "always"}) == []


def test_required_checks_exist_as_the_job_names_github_reports():
    assert c.REQUIRED == {REPO: set(CHECKS)}


def test_no_token_is_unreadable(monkeypatch, capsys):
    monkeypatch.setattr(c.gh, "token", lambda: "")
    assert c.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")


@pytest.mark.parametrize("answer", [
    httpx.Response(403, json={"message": "no"}),
    httpx.Response(200, json={"message": "not a list"}),
    httpx.Response(200, json=[{"type": "deletion", "ruleset_id": 1}] * 100),
])
def test_a_failed_or_cut_off_read_is_unreadable(monkeypatch, capsys, answer):
    monkeypatch.setattr(c.gh, "token", lambda: "x")
    monkeypatch.setattr(httpx, "get", lambda *a, **k: answer)
    assert c.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")


def test_a_ruleset_that_does_not_say_who_may_bypass_is_unreadable(monkeypatch, capsys):
    monkeypatch.setattr(c.gh, "token", lambda: "x")
    monkeypatch.setattr(httpx, "get", lambda url, **k: httpx.Response(
        200, json=rules() if "/rules/branches/" in url else {"id": 1}))
    assert c.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")


def test_main_prints_the_count_last(monkeypatch, capsys):
    monkeypatch.setattr(c.gh, "token", lambda: "x")
    seen = []

    def get(url, **k):
        seen.append(url)
        return httpx.Response(200, json=[])
    monkeypatch.setattr(httpx, "get", get)
    assert c.main() == 0
    out = capsys.readouterr().out.splitlines()
    assert out[-1] == "1" and out[0].startswith(REPO)
    assert seen == ["https://api.github.com/repos/MoltyCel/did-moltrust-conformance/rules/branches/main"]


def test_the_invariant_runs_the_guard():
    inv = yaml.safe_load((ROOT / "docs/invariants/c-conformance-main-ruleset.yaml").read_text())
    assert "scripts/check_conformance_main_ruleset.py" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "eq", "wert": 0}
    assert inv["tempo"] == "daily"
