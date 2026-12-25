"""The judge of c-openapi-guard-current: red on an old copy, silent on a current one."""
import copy
import pathlib

import pytest
import yaml

from app import openapi_guard
from scripts import check_openapi_guard_current as check
from tests.test_openapi_guard import BASE, GUARD_SPEC

ROOT = pathlib.Path(__file__).resolve().parent.parent
PATH = "/api/molcheck/check"
NOW = 1_800_000_000


def run(served, spec, capsys, minutes=300):
    code = check.main(reader={"/openapi.json": served, "/guard/openapi.json": spec}.__getitem__,
                      start=lambda: NOW - minutes * 60, now=lambda: NOW)
    return code, capsys.readouterr().out.splitlines()


@pytest.fixture
def served():
    return openapi_guard.merge_guard_paths(BASE, GUARD_SPEC)


@pytest.fixture
def spec():
    return copy.deepcopy(GUARD_SPEC)


def test_a_current_copy_is_silent(served, spec, capsys):
    assert run(served, spec, capsys) == (0, ["0"])


def test_an_old_price_is_red(served, spec, capsys):
    spec["paths"][PATH]["post"]["x-moltrust-pricing"]["amount"] = "0.03"
    assert run(served, spec, capsys) == (1, [f"/guard{PATH}: differs", "1"])


def test_an_old_schema_is_red(served, spec, capsys):
    spec["components"]["schemas"]["Trace"]["description"] = "new"
    assert run(served, spec, capsys) == (1, ["components/schemas/GuardTrace: differs", "1"])


def test_a_new_and_a_dropped_route_are_red(served, spec, capsys):
    spec["paths"]["/api/new"] = spec["paths"].pop(PATH)
    assert run(served, spec, capsys) == (1, [
        "/guard/api/new: not in /openapi.json",
        f"/guard{PATH}: no longer a paid route of MoltGuard", "2"])


def test_a_document_without_the_guard_routes_is_red(spec, capsys):
    code, out = run(BASE, spec, capsys)
    assert code == 1 and f"/guard{PATH}: not in /openapi.json" in out


@pytest.mark.parametrize("minutes, code", [(59, 0), (61, 1)])
def test_the_api_has_an_hour_after_a_start_of_moltguard(served, spec, capsys, minutes, code):
    spec["paths"][PATH]["post"]["summary"] = "new"
    got, out = run(served, spec, capsys, minutes)
    assert (got, out[-1]) == (code, str(code))
    assert out[0] == f"/guard{PATH}: differs"
    assert any(line.startswith("HINWEIS") for line in out) is (code == 0)


def test_an_example_that_moved_on_is_no_difference(served, spec, capsys):
    spec["paths"][PATH]["post"]["parameters"] = [{"name": "id", "in": "query", "example": "1"}]
    served = openapi_guard.merge_guard_paths(BASE, spec)
    spec["paths"][PATH]["post"]["parameters"][0]["example"] = "2"
    assert run(served, spec, capsys) == (0, ["0"])


@pytest.mark.parametrize("served_doc, spec_doc", [
    ([], GUARD_SPEC), ({}, GUARD_SPEC), (BASE, {"paths": {}}), (BASE, [])])
def test_a_document_of_another_shape_is_unreadable(served_doc, spec_doc, capsys):
    code, out = run(served_doc, spec_doc, capsys)
    assert code == 2 and len(out) == 1 and out[0].startswith("UNREADABLE: ")


def test_an_unknown_start_time_is_unreadable(served, spec, capsys):
    spec["paths"][PATH]["post"]["summary"] = "new"

    def unknown():
        raise check.Unreadable("moltguard.service names no start time")

    assert check.main(reader={"/openapi.json": served, "/guard/openapi.json": spec}.__getitem__,
                      start=unknown, now=lambda: NOW) == 2
    assert capsys.readouterr().out.startswith("UNREADABLE: ")


@pytest.mark.parametrize("text, want", [("@1800000000\n", 1_800_000_000), ("\n", None), ("n/a\n", None)])
def test_the_start_time_as_systemctl_prints_it(monkeypatch, text, want):
    monkeypatch.setattr(check.subprocess, "run",
                        lambda *a, **k: check.subprocess.CompletedProcess(a, 0, stdout=text, stderr=""))
    if want is None:
        with pytest.raises(check.Unreadable):
            check.started()
    else:
        assert check.started() == want


def test_the_invariant_runs_this_check():
    inv = yaml.safe_load((ROOT / "docs/invariants/c-openapi-guard-current.yaml").read_text())
    assert "scripts/check_openapi_guard_current.py" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "eq", "wert": 0}
