"""The judge of c-filter-tests-draw-fixed-values: red on a test that draws base64url afresh
and wants it back from the response filter, silent on a fixed seed, on hex and on a test
that never asks the filter."""
import importlib.util
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_filter_test_draws", ROOT / "scripts" / "check_filter_test_draws.py")
c = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(c)


def test_the_current_tree_passes():
    assert c.check_tree(ROOT) == []


@pytest.mark.parametrize("code", [
    # As it stood in tests/test_register_challenge_survives_scrub.py.
    "def test_x():\n    raw = hmac.new(k, b, sha256).digest()\n"
    "    old = base64.urlsafe_b64encode(raw).decode()\n"
    "    assert scrub_secrets({'c': old}) == {'c': old}\n",
    "def test_x():\n    t = secrets.token_urlsafe(32)\n    assert main.scrub_secrets(t) == t\n",
    "def _b(r):\n    return urlsafe_b64encode(r)\n"
    "def test_x():\n    t = _b(os.urandom(32))\n    assert scrub_secrets(t) == t\n",
    "def test_x(through_filter):\n    t = secrets.token_urlsafe(9)\n"
    "    assert through_filter(t) == t\n",
    # A seed that is no constant is no fixed seed.
    "def test_x():\n    rng = random.Random(None)\n    t = urlsafe_b64encode(rng.randbytes(32))\n"
    "    assert scrub_secrets(t) == t\n",
    "def test_x():\n    rng = random.Random()\n    t = urlsafe_b64encode(rng.randbytes(32))\n"
    "    assert scrub_secrets(t) == t\n",
])
def test_a_fresh_draw_is_found(code):
    assert c.find("tests/test_new.py", code) == ["tests/test_new.py::test_x"]


@pytest.mark.parametrize("code", [
    "def test_x():\n    rng = random.Random(1209)\n    t = urlsafe_b64encode(rng.randbytes(32))\n"
    "    assert scrub_secrets(t) == t\n",
    "def test_x():\n    t = secrets.token_hex(32)\n    assert scrub_secrets(t) == t\n",
    "def test_x():\n    t = secrets.token_urlsafe(32)\n    assert len(t) == 43\n",
    "def test_x():\n    # scrub_secrets(secrets.token_urlsafe(32))\n    assert 'token_urlsafe()'\n",
])
def test_a_fixed_value_is_silent(code):
    assert c.find("tests/test_new.py", code) == []


def test_an_unlisted_place_and_an_entry_without_a_place_are_problems():
    assert len(c.compare(["tests/a.py::t"], {})) == 1
    assert len(c.compare([], {"tests/a.py::t": "gone"})) == 1
    assert c.compare(["tests/a.py::t"], {"tests/a.py::t": "why"}) == []


def test_an_empty_tree_is_no_pass(tmp_path):
    with pytest.raises(OSError):
        c.check_tree(tmp_path)


def test_invariant_runs_this_script():
    text = (ROOT / "docs" / "invariants" / "c-filter-tests-draw-fixed-values.yaml").read_text(
        encoding="utf-8")
    assert "scripts/check_filter_test_draws.py" in text
    assert 'wert: "FILTER TESTS DRAW FIXED VALUES"' in text
