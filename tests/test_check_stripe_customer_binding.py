"""The judge of c-stripe-customer-bound-to-account: silent on the current code, red on each loss."""
import importlib.util
import pathlib

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_customer_binding", _ROOT / "scripts" / "check_stripe_customer_binding.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


def test_silence_the_current_tree_passes(capsys):
    problems, created = check.check_tree(_ROOT)
    assert problems == []
    assert created >= 4  # three checkout paths and the reseller invoice
    assert check.main() == 0
    assert capsys.readouterr().out.splitlines()[-1] == "STRIPE CUSTOMERS BOUND TO THEIR ACCOUNT"


@pytest.mark.parametrize("call", [
    "stripe.Customer.list(email=mail, limit=1)",
    "stripe.Customer.search(query=q)",
    "client.customers.list({'email': mail})",
    "client.v1.customers.search({'query': q})",
])
@pytest.mark.parametrize("rel", ["app/x.py", "scripts/x.py"])
def test_a_lookup_is_found(rel, call):
    problems, _ = check.check_source(rel, f"def f(mail, q):\n    return {call}\n")
    assert len(problems) == 1 and problems[0].startswith(f"{rel}:2: looks a Stripe customer up")


def test_a_creation_without_a_binding_is_found():
    src = "async def f(conn, ref):\n    c = stripe.Customer.create(email=None)\n    return c.id\n"
    problems, created = check.check_source("app/x.py", src)
    assert created == 1 and "without bind_stripe_customer" in problems[0]
    bound = src.replace("    return", "    await accounts.bind_stripe_customer(conn, ref, c.id)\n    return")
    assert check.check_source("app/x.py", bound) == ([], 1)


def test_silence_other_calls_and_prose_are_not_a_lookup():
    src = ('"""Customer.list is not used here."""\n'
           "def f(stripe, cid):\n"
           "    stripe.Customer.retrieve(cid)\n"
           "    stripe.Customer.list_tax_ids(cid, limit=20)\n"
           "    return stripe.Price.list(limit=1)\n")
    assert check.check_source("app/x.py", src) == ([], 0)


def test_a_tree_without_any_creation_is_not_a_pass(tmp_path, monkeypatch, capsys):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "x.py").write_text("customer = 1\n", encoding="utf-8")
    monkeypatch.setattr(check, "ROOT", tmp_path)
    assert check.main() == 2
    assert "UNREADABLE" in capsys.readouterr().out
