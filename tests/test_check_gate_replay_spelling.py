"""The guard behind c-gate-replay-one-key (ops DEFEKT-SEEN-1222).

It has to be quiet on the gates in this checkout and loud on a gate that asks
the replay store about the header text.
"""
import json
import pathlib
import sys

from scripts import check_gate_replay_spelling as check

ROOT = pathlib.Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / check.VECTORS).read_text(encoding="utf-8"))
RESPELLED = {v["name"] for v in FIXTURE["replay_vectors"]
             if v["first"] != v["second"] and v["expected"]["second"] == "proof_replayed"}


def test_both_packages_in_this_checkout_hold(capsys):
    code = check.main(["check", str(ROOT)])
    out = capsys.readouterr().out
    n = 2 * len(FIXTURE["replay_vectors"])
    assert out.splitlines()[-1] == f"geschlossen {n} von {n}", out
    assert code == 0


def test_both_packages_carry_the_same_vectors():
    other = ROOT / "sdk" / "python" / "tests" / "parity-vectors.json"
    assert other.read_bytes() == (ROOT / check.VECTORS).read_bytes()


def test_a_gate_that_asks_about_the_text_is_reported(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / check.PYTHON_SRC))
    from moltrust_enforce.gate import require_moltrust

    def asks_about_the_text(*, seen, **kw):
        inner = require_moltrust(**kw)

        def gate(method, path, headers, now=None):
            d = inner(method, path, headers, now=now)
            if d.allowed and not seen(headers["x-moltrust-proof"]):
                return type(d)(False, "proof_replayed", did=d.did)
            return d
        return gate

    reported = check.broken(FIXTURE, check.run_python(FIXTURE, asks_about_the_text))
    assert len(RESPELLED) >= 6
    assert {line.rsplit(": ", 1)[0] for line in reported} == RESPELLED


def test_a_checkout_without_vectors_is_not_green(tmp_path, capsys):
    assert check.main(["check", str(tmp_path)]) == 1
    assert capsys.readouterr().out.startswith("UNREADABLE")
    assert str(tmp_path) not in sys.path
