"""examples/fastapi_verify_payer.py, run as a test.

The example is the documentation a seller copies, so it is held to the same
four answers the Node examples give: no payment -> 402; payment without a
receipt -> abort receipt_missing -> 402; a bound receipt -> 200 with the hook
before settle; the same receipt on another payment -> abort receipt_not_bound
-> 402.

No importorskip here on purpose: the CI job installs the ``test`` extra, and a
missing x402 SDK has to fail the job, not turn it into a green skip.
"""
import importlib.util
import pathlib
import sys

import pytest

EXAMPLE = pathlib.Path(__file__).resolve().parents[1] / "examples" / "fastapi_verify_payer.py"


def _load():
    spec = importlib.util.spec_from_file_location("fastapi_verify_payer", EXAMPLE)
    module = importlib.util.module_from_spec(spec)
    # @dataclass looks the defining module up in sys.modules; without this
    # entry it raises AttributeError on 'NoneType' at import time.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ex = _load()


@pytest.fixture(scope="module")
def outcomes():
    lines: list[str] = []
    result = ex.run_scenario(ex.build_app(log=lines.append), log=lines.append)
    assert len(result) == 4, "\n".join(lines)
    return result


def test_no_payment_is_402_and_the_hook_does_not_run(outcomes):
    o = outcomes[0]
    assert o.status == 402
    assert o.events == []
    accepts = o.payment_required["accepts"]
    assert len(accepts) == 1
    a = accepts[0]
    # The MolTrust derivation rule accepts only x402 v2 exact on eip155:*.
    assert (a["scheme"], a["network"]) == ("exact", "eip155:8453")
    assert a["asset"].lower() == "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
    assert a["amount"] == "10000"


def test_payment_without_receipt_aborts_before_the_facilitator(outcomes):
    o = outcomes[1]
    assert o.status == 402
    assert o.events == ["moltrust:receipt_missing"]
    assert "receipt_missing" in o.payment_required["error"]


def test_bound_receipt_passes_and_the_hook_runs_before_settle(outcomes):
    o = outcomes[2]
    assert o.status == 200
    assert o.body == '{"report":"paid content"}'
    assert o.events == ["moltrust:ok", "facilitator:verify",
                        "moltrust:ok", "facilitator:settle"]
    settle = o.events.index("facilitator:settle")
    assert o.events[settle - 1] == "moltrust:ok", "the hook did not run right before settle"


def test_same_receipt_on_another_payment_aborts(outcomes):
    o = outcomes[3]
    assert o.status == 402
    assert o.events == ["moltrust:receipt_not_bound"]
    assert "receipt_not_bound" in o.payment_required["error"]


def test_no_settle_ever_happens_on_an_aborted_payment(outcomes):
    for o in (outcomes[0], outcomes[1], outcomes[3]):
        assert "facilitator:settle" not in o.events
        assert "facilitator:verify" not in o.events


def test_main_exits_zero(capsys):
    assert ex.main() == 0
    out = capsys.readouterr().out
    assert "fastapi: all four answers as expected" in out
    assert "moltrust: abort (receipt_missing)" in out
    assert "moltrust: abort (receipt_not_bound)" in out


def test_main_exits_nonzero_when_an_answer_differs(monkeypatch, capsys):
    # The example has to be able to fail: a seller that drops the hook would
    # turn request 2 into a 200, and main() must say so.
    monkeypatch.setattr(ex, "require_moltrust_verdict",
                        lambda **kw: (lambda context: None))
    assert ex.main() == 1
    assert "UNEXPECTED ANSWER" in capsys.readouterr().out
