"""The judge of c-stripe-key-per-call: silent on the current code, red on each loss."""
import importlib.util
import pathlib

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_stripe_key", _ROOT / "scripts" / "check_stripe_key_per_call.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


def test_silence_the_current_tree_passes(capsys):
    problems, written, calls = check.check_tree(_ROOT)
    assert problems == []
    assert written == 1
    assert calls >= 8  # customer, tax id, item, invoice, finalize
    assert check.main() == 0
    assert capsys.readouterr().out.splitlines()[-1] == "STRIPE KEY SET ONCE"


@pytest.mark.parametrize("write", [
    "import stripe\n    stripe.api_key = key",
    "import stripe as s\n    s.api_key = key",
    "stripe.api_key: str = key",
    "old, stripe.api_key = stripe.api_key, key",
    "billing.stripe.api_key = key",
    "setattr(stripe, 'api_key', key)",
])
@pytest.mark.parametrize("rel", ["app/reseller_invoice.py", "app/x.py", "app/billing.py"])
def test_a_write_in_a_function_is_found(rel, write):
    problems, written, _ = check.check_source(rel, f"def f(stripe, billing, key):\n    {write}\n")
    assert written == 0
    assert len(problems) == 1 and "sets stripe.api_key" in problems[0]


def test_a_write_at_module_level_is_allowed_in_billing_only():
    src = "import stripe\nstripe.api_key = 'x'\n"
    assert check.check_source("app/billing.py", src) == ([], 1, 0)
    assert len(check.check_source("app/subscriptions.py", src)[0]) == 1


def test_an_invoice_call_without_its_key_is_found():
    src = "def f(stripe, key):\n    stripe.Invoice.create(customer='c')\n    stripe.tax.Settings.retrieve(api_key=key)\n"
    problems, _, calls = check.check_source("app/reseller_invoice.py", src)
    assert calls == 2
    assert problems == ["app/reseller_invoice.py:2: Stripe call without api_key="]


def test_silence_reads_other_objects_and_other_modules():
    src = ('"""stripe.api_key = key is not used here."""\n'
           "import stripe\n"
           "def f(self, key):\n"
           "    self.api_key = key\n"
           "    if stripe.api_key == key:\n"
           "        return stripe.Price.list(limit=1)\n")
    assert check.check_source("app/subscriptions.py", src) == ([], 0, 0)


def test_a_tree_without_the_two_places_is_not_a_pass(tmp_path, monkeypatch, capsys):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "x.py").write_text("import stripe\n", encoding="utf-8")
    monkeypatch.setattr(check, "ROOT", tmp_path)
    assert check.main() == 2
    assert "UNREADABLE" in capsys.readouterr().out
