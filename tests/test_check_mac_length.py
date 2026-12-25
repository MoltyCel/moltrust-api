"""The judge of c-mac-at-least-128-bits: silent on the current tree, red on a MAC cut
below 128 bits however it is reached, and silent on what is no MAC (ops
FIX-NONCE-MAC-1223). No database, no network."""
from types import SimpleNamespace

import pytest

from scripts import check_mac_length as check


def problems(code: str, **more: str) -> list[str]:
    _made, cuts = check.find({"app/new.py": code, **{f"app/{k}.py": v for k, v in more.items()}})
    return check.judge(cuts, exempt={})


def test_the_current_tree_passes():
    made, cuts = check.find(check.read_tree(check.ROOT))
    assert made >= 8
    assert check.judge(cuts) == []
    # Both nonces are among the shortened ones, so the check does see them.
    seen = {place: bits for place, _line, bits in cuts}
    assert seen["app/main.py::_nonce_mac"] == 128
    assert seen["app/spiffe_proof.py::_mac"] == 128


def test_the_code_from_before_the_fix_is_found():
    assert problems(
        "import hmac as _hmac\n"
        "def _generate_nonce(did, ts):\n"
        "    import hashlib as _hl\n"
        "    sig = _hmac.new(KEY, did, _hl.sha256).hexdigest()[:16]\n"
        "    return f'{ts}:{sig}'\n"
    ) == ["app/new.py::_generate_nonce (line 4): a MAC is cut to 64 bits, 128 are the minimum"]


UNREADABLE = "a width that cannot be read here"


@pytest.mark.parametrize("body, left", [
    ("return hmac.new(K, m, 'sha256').hexdigest()[:31]", "124 bits"),
    ("return hmac.new(K, m, 'sha256').digest()[:15]", "120 bits"),
    ("return hmac.digest(K, m, 'sha256')[:8]", "64 bits"),
    ("return hmac.new(K, m, 'sha256').digest()[:8].hex()", "64 bits"),
    ("return hmac.new(K, m, 'sha256').digest().hex()[8:24]", "64 bits"),
    ("return base64.urlsafe_b64encode(hmac.new(K, m, 'sha256').digest()).decode()[:20]", "120 bits"),
    ("h = hmac.new(K, digestmod='sha256')\n    h.update(m)\n    x = h.hexdigest()\n    return x[:16]", "64 bits"),
    ("return hmac.new(K, m, 'sha256').hexdigest()[:N]", UNREADABLE),
    ("return hmac.new(K, m, 'sha256').hexdigest()[-16:]", UNREADABLE),
])
def test_a_short_mac_is_found(body, left):
    found = problems(f"import base64, hmac\ndef f(m):\n    {body}\n")
    assert len(found) == 1 and f"cut to {left}," in found[0]


def test_a_cut_behind_a_function_in_another_file_is_found():
    found = problems("from app.tags import tag as t\ndef f(m):\n    return t(m)[:16]\n",
                     tags="import hmac\ndef tag(m):\n    raw = hmac.new(K, m, 'sha256')\n"
                          "    return raw.hexdigest()\n")
    assert len(found) == 1 and "app/new.py::f (line 3)" in found[0]


@pytest.mark.parametrize("code", [
    "import hmac\ndef f(m):\n    return hmac.new(K, m, 'sha256').hexdigest()\n",
    "import hmac\ndef f(m):\n    return hmac.new(K, m, 'sha256').hexdigest()[:32]\n",
    "import hmac\ndef f(m):\n    return hmac.new(K, m, 'sha256').digest()[:16]\n",
    "import hashlib, hmac\ndef f(m):\n    return hashlib.sha256(m).hexdigest()[:12]\n",
    "import hmac\ndef f(a, b):\n    return hmac.compare_digest(a[:4], b[:4])\n",
])
def test_long_macs_plain_hashes_and_comparisons_are_silent(code):
    assert problems(code) == []


def test_an_exemption_without_a_cut_is_found():
    assert check.judge([], exempt={"app/gone.py::f": "x"}) == [
        "app/gone.py::f: exempt here, and no MAC is cut there any more"]


@pytest.mark.parametrize("nonce, count", [
    ("1798068000:" + "a" * 32, 0), ("1798068000:" + "a" * 16, 1),
    ("1798068000:[REDACTED]", 1), (None, 1)])
def test_the_live_nonce_is_measured(nonce, count):
    answer = SimpleNamespace(status_code=200, json=lambda: {"nonce": nonce})
    assert len(check.check_live("https://x", lambda url: answer)) == count


def test_an_api_that_does_not_answer_is_unreadable_and_not_green():
    with pytest.raises(OSError):
        check.check_live("https://x", lambda url: SimpleNamespace(status_code=503))


def test_a_tree_without_an_hmac_is_unreadable_and_not_green(monkeypatch, capsys):
    monkeypatch.setattr(check, "read_tree", lambda root: {"app/a.py": "x = 1\n"})
    assert check.main([]) == 2
    assert "128 BITS" not in capsys.readouterr().out
