"""The judge of c-no-random-base64-in-responses: silent on the current code, red on a new
base64 value, and its register holds against the exemptions in app/main.py."""
import base64
import importlib.util
import json
import pathlib
import secrets
from types import SimpleNamespace

import pytest

import app.main as main

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_base64", _ROOT / "scripts" / "check_base64_outputs.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

DECLARED = json.loads((_ROOT / check.CONFIG).read_text(encoding="utf-8"))["places"]
# The files of the register; test_the_current_tree_passes reads all of app/.
SOURCES = {rel: (_ROOT / rel).read_text(encoding="utf-8")
           for rel in sorted({place.split("::")[0] for place in DECLARED})}


def test_the_current_tree_passes():
    assert check.check_tree(_ROOT) == []


@pytest.mark.parametrize("code, count", [
    ("import base64\ndef f(k):\n    return {'key': base64.b64encode(k).decode()}\n", 1),
    ("from base64 import urlsafe_b64encode as e\ndef f(k):\n    x = e(k)\n    return x\n", 1),
    ("import secrets\ndef f():\n    t = secrets.token_urlsafe(32)\n    return {'t': t}\n", 1),
    ("from app.registry_keys import _b64url_encode\ndef f(k):\n"
     "    return {'a': _b64url_encode(k), 'b': _b64url_encode(k)}\n", 2),
    ("from app.foreign_proof import common\ndef f(k):\n"
     "    return {'a': common.b64url_encode(k)}\n", 1),
    ("from .registry_keys import _b64url_encode as enc\nclass C:\n    def f(self, k):\n"
     "        return [enc(k)]\n", 1),
    ("import base64\nKEY = base64.b64encode(b'x')\n", 1),
])
def test_a_new_place_is_found(code, count):
    places = check.find({**SOURCES, "app/new.py": code})
    new = {k: v for k, v in places.items() if k.startswith("app/new.py")}
    assert sum(new.values()) == count
    problems = check.compare(places, DECLARED)
    assert len(problems) == 1 and "app/new.py" in problems[0]


@pytest.mark.parametrize("code", [
    "import base64\ndef f(s):\n    return base64.urlsafe_b64decode(s)\n",
    "import secrets\ndef f():\n    return {'t': secrets.token_hex(32)}\n",
    "def f(k):\n    # base64.b64encode(k)\n    return 'b64encode(k)'\n",
    # A wrapper is not a place; its callers are.
    "import base64\ndef enc(k):\n    return base64.b64encode(k).decode()\n",
])
def test_decoding_hex_and_text_are_silent(code):
    assert check.compare(check.find({**SOURCES, "app/new.py": code}), DECLARED) == []


def test_a_second_value_in_a_listed_function_is_found():
    rel = "app/enforcement/envelope_proof.py"
    old = 'entry["public_key"] = base64.b64encode(key).decode("ascii")'
    assert old in SOURCES[rel]
    src = SOURCES[rel].replace(old, old + '\n    entry["k2"] = base64.b64encode(key).decode()')
    problems = check.compare(check.find({**SOURCES, rel: src}), DECLARED)
    assert problems == [f"{rel}::_one: 2 base64 values, 1 listed"]


def test_an_entry_without_a_place_is_found():
    extra = {**DECLARED, "app/gone.py::f": {"count": 1, "reach": "none", "why": "x"}}
    assert len(check.compare(check.find(SOURCES), extra)) == 1


def test_an_entry_has_to_say_where_the_value_goes():
    place = "app/enforcement/envelope_proof.py::_one"
    for broken in ({"count": 1}, {"count": 1, "reach": "somewhere", "why": "x"},
                   {"count": 1, "reach": "none", "why": ""}):
        assert len(check.compare(check.find(SOURCES), {**DECLARED, place: broken})) == 1


@pytest.mark.parametrize("place", sorted(DECLARED))
def test_the_exemption_an_entry_names_exists(place):
    """The register is worth something only if the filter agrees with it."""
    kind, _, name = DECLARED[place]["reach"].partition(":")
    raw = [secrets.token_bytes(n) for n in (32, 64) for _ in range(1000)]
    if kind == "field":
        assert name in main._KNOWN_PUBLIC_CREDENTIAL_FIELDS
        assert all(main.scrub_secrets({name: v}) == {name: v}
                   for v in (base64.urlsafe_b64encode(r).decode() for r in raw))
    elif kind == "public_key":
        assert all(main.scrub_secrets({"public_key": v}) == {"public_key": v}
                   for v in (base64.b64encode(r).decode() for r in raw if len(r) == 32))
    elif kind == "envelope":
        assert name in main._PUBLIC_ENVELOPE_TYPES
    elif kind == "verbatim":
        assert name in main._VERBATIM_PATHS
    else:
        assert kind == "none"


def test_a_published_key_that_goes_through_the_filter_is_found():
    """Without its path in _VERBATIM_PATHS the registry key depends on a lucky draw."""
    path, place = "/.well-known/registry-key.json", "app/registry_keys.py::get_public_jwk"
    src = (_ROOT / "app" / "main.py").read_text(encoding="utf-8")
    assert check.check_verbatim(DECLARED, check.verbatim_paths(src)) == []
    assert src.count(f'    "{path}",\n') == 1
    # A path that is only commented out does not count.
    without = src.replace(f'    "{path}",\n', f'    # "{path}",\n')
    problems = check.check_verbatim(DECLARED, check.verbatim_paths(without))
    assert len(problems) == 1 and problems[0].startswith(f"{place}: {path} ")


def test_a_reach_that_relies_on_the_key_in_use_is_refused():
    place = "app/registry_keys.py::get_public_jwk"
    entry = {**DECLARED[place], "reach": "live:/.well-known/registry-key.json"}
    problems = check.compare(check.find(SOURCES), {**DECLARED, place: entry})
    assert problems == [f"{place}: reach or why is missing"]


def test_a_main_without_the_set_is_no_pass():
    with pytest.raises(ValueError):
        check.verbatim_paths("_OTHER = frozenset({'/x'})\n")


def _answers(text="{}", status=200):
    return lambda url: SimpleNamespace(status_code=status, text=text)


def test_a_published_key_with_a_hole_is_found():
    assert check.check_live("https://api.example", _answers()) == []
    problems = check.check_live("https://api.example", _answers('{"x": "Ab-[REDACTED]-c"}'))
    assert len(problems) == len(check.PUBLISHED)


def test_an_answer_that_is_not_a_document_is_no_pass():
    with pytest.raises(OSError):
        check.check_live("https://api.example", _answers(status=503))
