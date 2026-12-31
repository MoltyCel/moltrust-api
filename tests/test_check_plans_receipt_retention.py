"""The judge of c-plans-no-receipt-retention: red on a retention field or sentence, silent
on the answer the app gives, and never green when it has read no plan."""
import asyncio
import importlib.util
import json
import pathlib

import httpx
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_plans_receipt_retention", ROOT / "scripts" / "check_plans_receipt_retention.py")
c = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(c)


def doc(**pro):
    return {"plans": {"base": {"price": 19}}, "verifier": {"plans": {"verifier_pro": pro}}}


@pytest.mark.parametrize("pro", [
    {"receipt_retention_months": 12},
    {"evidence_retention": "12 months"},
    {"note": "Receipts kept 12 months"},
    {"note": "Every receipt is stored for 2 years."},
    {"note": "12-month archive of your receipts"},
    {"note": "Includes a 12-month archive, longer periods by separate agreement"},
    {"receipt_retention": "12 months, included; more by separate agreement"},
])
def test_a_promise_is_reported(pro):
    assert len(c.check(doc(**pro))) == 1


@pytest.mark.parametrize("pro", [
    {"retention_months": 0},
    {"retention_months": None},
    {"note": "You store the receipts; MolTrust keeps no copy"},
    {"note": "Receipts are not kept for 12 months"},
    {"note": "10,000 receipts per calendar month"},
])
def test_no_promise_is_silent(pro):
    assert c.check(doc(**pro)) == []


@pytest.mark.parametrize("pro", [
    {"note": "A 12-month archive of your own receipts is offered by separate agreement."},
    {"note": "Receipts are archived for 12 months by separate agreement"},
    {"receipt_retention": "by separate agreement"},
])
def test_an_offer_by_separate_agreement_is_silent(pro):
    assert c.check(doc(**pro)) == []


def test_the_answer_of_the_app_is_silent():
    from app.billing import list_plans
    assert c.check(json.loads(json.dumps(asyncio.run(list_plans())))) == []


def _served(monkeypatch, status, body):
    monkeypatch.setattr(httpx, "get", lambda url, timeout: httpx.Response(
        status, json=body, request=httpx.Request("GET", url)))
    return c.main(["--live", "https://api.example"])


@pytest.mark.parametrize("status, body, code, last", [
    (200, {"plans": {}, "verifier": {"plans": {"x": {}}}}, 2, "UNREADABLE"),
    (200, {"plans": {"base": {}}}, 2, "UNREADABLE"),
    (503, {}, 2, "UNREADABLE"),
    (200, doc(price=399), 0, "PLANS PROMISE NO RETENTION"),
    (200, doc(receipt_retention_months=12), 1, "1"),
])
def test_exit_and_last_line(monkeypatch, capsys, status, body, code, last):
    assert _served(monkeypatch, status, body) == code
    assert capsys.readouterr().out.splitlines()[-1].startswith(last)
