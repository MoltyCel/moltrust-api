"""e-openclaw-legacy-retired (ops DEFEKT-OPENCLAW-ALT-1223, 23.12.2026).

The first case is the registry as it stood on 23.12.2026: nothing deprecated
under the old name, and the successor's alpha.2 pointing back at it.
"""
import copy
import importlib.util
import pathlib

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_openclaw_legacy_retired", REPO / "scripts" / "check_openclaw_legacy_retired.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

OLD_POINTER = ("Not maintained. Use @moltrust/openclaw instead: "
               "https://www.npmjs.com/package/@moltrust/openclaw")
NEW_POINTER = "Does not enforce minTrustScore. Use @moltrust/openclaw-plugin instead."

LEGACY_2312 = {
    "dist-tags": {"latest": "1.0.1", "alpha": "2.0.0-alpha.0"},
    "versions": {"0.1.0": {}, "1.0.0": {}, "1.0.1": {}, "2.0.0-alpha.0": {}},
}
SUCCESSOR_2312 = {
    "dist-tags": {"latest": "2.0.0-alpha.3", "alpha": "2.0.0-alpha.3"},
    "versions": {"2.0.0-alpha.2": {"deprecated": OLD_POINTER}, "2.0.0-alpha.3": {}},
}


@pytest.fixture
def retired():
    legacy, successor = copy.deepcopy(LEGACY_2312), copy.deepcopy(SUCCESSOR_2312)
    for version in legacy["versions"].values():
        version["deprecated"] = NEW_POINTER
    successor["versions"]["2.0.0-alpha.2"]["deprecated"] = (
        "The trust gate lets every DID through. Upgrade to 2.0.0-alpha.3.")
    return legacy, successor


def test_the_registry_of_23_12_is_open():
    out = check.verdict(LEGACY_2312, SUCCESSOR_2312)
    assert out.startswith("openclaw-legacy=OPEN ")
    assert "@moltrust/openclaw@1.0.1 not deprecated" in out
    assert "@moltrust/openclaw@2.0.0-alpha.0 not deprecated" in out
    assert "@moltrust/openclaw-plugin@2.0.0-alpha.2 notice points to @moltrust/openclaw" in out


def test_all_notices_in_place_is_retired(retired):
    assert check.verdict(*retired) == (
        "openclaw-legacy=retired; 4 versions deprecated, "
        "@moltrust/openclaw-plugin latest 2.0.0-alpha.3")


def test_a_new_release_under_the_old_name_is_open(retired):
    legacy, successor = retired
    legacy["versions"]["1.0.2"] = {}
    assert "@moltrust/openclaw@1.0.2 not deprecated" in check.verdict(legacy, successor)


def test_an_undeprecated_version_is_open(retired):
    legacy, successor = retired
    legacy["versions"]["1.0.1"]["deprecated"] = ""
    assert "@moltrust/openclaw@1.0.1 not deprecated" in check.verdict(legacy, successor)


def test_a_notice_without_the_successor_is_open(retired):
    legacy, successor = retired
    legacy["versions"]["1.0.1"]["deprecated"] = "Not maintained."
    assert "does not name @moltrust/openclaw-plugin" in check.verdict(legacy, successor)


def test_a_deprecated_successor_is_open(retired):
    legacy, successor = retired
    successor["versions"]["2.0.0-alpha.3"]["deprecated"] = "gone"
    assert "2.0.0-alpha.3 (latest) is deprecated" in check.verdict(legacy, successor)


def test_the_successor_may_name_itself(retired):
    """The longer package name contains the shorter one; that is no pointer."""
    legacy, successor = retired
    successor["versions"]["2.0.0-alpha.2"]["deprecated"] = (
        "Upgrade to @moltrust/openclaw-plugin@2.0.0-alpha.3.")
    assert check.verdict(legacy, successor).startswith("openclaw-legacy=retired;")


@pytest.mark.parametrize("doc", [{}, {"error": "Not found"}, {"versions": {}}, {"versions": None}])
def test_an_answer_that_is_no_package_document_is_unreadable(doc, retired):
    assert check.verdict(doc, retired[1]).startswith("UNREADABLE")
    assert check.verdict(retired[0], doc).startswith("UNREADABLE")
