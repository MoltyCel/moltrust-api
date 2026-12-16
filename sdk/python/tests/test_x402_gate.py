"""Receiver-side gate for x402 payments (`moltrust_enforce.x402_gate`).

Covers the cases (a)-(e) through the shared vectors, the derivation rule, the absence of
any network call in the check path, and the agent-to-hook flow end to end.
"""
from __future__ import annotations

import copy
import json
import pathlib
import socket
import subprocess
import sys
from types import SimpleNamespace

import pytest

import x402_vector_source as src
from moltrust_enforce import EnforceClient, enforce_check
from moltrust_enforce.x402_gate import (
    ANY_RESOURCE,
    LEGACY_RECEIPT_VERSION, OUTCOME_ALLOW, OUTCOME_DENY, OUTCOME_STEP_UP, RECEIPT_VERSION,
    Abort, ReceiptError, build_receipt, build_x402_headers, check_payment,
    decode_payment_header, mandate_digest, request_url, require_moltrust_verdict, trust_mandates,
    x402_transaction,
)

VECTORS = pathlib.Path(__file__).resolve().parent / "x402-vectors.json"


def _load():
    return json.loads(VECTORS.read_text(encoding="utf-8"))["vectors"]


@pytest.fixture
def no_network(monkeypatch):
    """Any attempt to open a connection or resolve a name fails the test."""
    def refuse(*a, **k):
        raise AssertionError("network call in the check path")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    yield


# --------------------------------------------------------------------------- vectors

def test_vector_file_matches_its_source():
    assert VECTORS.read_text(encoding="utf-8") == src.dump(src.build()), \
        "x402-vectors.json is stale: run python tests/x402_vector_source.py"


def test_vectors_cover_every_case():
    cases = {v["case"] for v in _load()}
    assert {"a", "b", "c", "d", "e"} <= cases
    b = {v["id"] for v in _load() if v["case"] == "b"}
    assert b == {"b-other-amount", "b-other-payee", "b-other-asset", "b-other-network",
                 "b-other-nonce", "b-other-payer", "b-other-resource", "b-other-valid-after",
                 "b-other-valid-before"}
    assert [v["id"] for v in _load() if v["expect"] == "pass"] == [
        "e-bound-allow", "e-bound-allow-resource-validity"]
    assert {v["outcome"] for v in _load()} == {"allow", "deny", "step_up"}


def test_every_bound_field_has_a_vector():
    """Each field of the derived transaction outside the action has a b-vector that moves
    only that field; the action fields are covered by asset and network."""
    tx = x402_transaction(src.payment())
    moved = {"amount": "b-other-amount", "to": "b-other-payee", "nonce": "b-other-nonce",
             "from": "b-other-payer",
             "resource": "b-other-resource", "valid_after": "b-other-valid-after",
             "valid_before": "b-other-valid-before"}
    ids = {v["id"] for v in _load()}
    for field in set(tx) - {"action"}:
        assert moved[field] in ids, field


@pytest.mark.parametrize("v", _load(), ids=lambda v: v["id"])
def test_vector(v, no_network):
    accept = trust_mandates(*v["accepted_mandate_digests"])
    d = check_payment(v["payment_payload"], v["requirements"], accept_mandate=accept)
    assert d.allowed is (v["expect"] == "pass"), d
    assert d.reason == v["reason"], d
    assert d.outcome == v["outcome"], d


@pytest.mark.parametrize("v", _load(), ids=lambda v: v["id"])
def test_vector_through_hook(v, no_network):
    hook = require_moltrust_verdict(accept_mandate=trust_mandates(*v["accepted_mandate_digests"]),
                                    expected_resource=ANY_RESOURCE)
    ctx = SimpleNamespace(payment_payload=v["payment_payload"], requirements=v["requirements"])
    out = hook(ctx)
    if v["expect"] == "pass":
        assert out is None
    else:
        assert out is not None and out.reason.startswith(f"moltrust:{v['reason']}")


# --------------------------------------------------------------------------- derivation

def test_transaction_comes_from_the_payment_not_the_receipt():
    pay = src.payment()
    tx = x402_transaction(pay)
    assert tx == {
        "action": {"verb": "x402.pay", "scheme": "exact", "network": src.NETWORK,
                   "asset": src.USDC},
        "from": src.PAYER, "to": src.PAY_TO, "amount": 10000, "nonce": src.NONCE,
        "resource": src.RESOURCE, "valid_after": 0, "valid_before": 4102444800,
    }
    # A transaction smuggled next to the receipt changes nothing.
    receipt = src.receipt_for(src.mandate(), pay)
    receipt["transaction"] = {"action": {}, "to": src.OTHER, "amount": 1}
    d = check_payment(src.with_receipt(pay, receipt), src.requirements(),
                      accept_mandate=trust_mandates(mandate_digest(src.mandate())))
    assert d.allowed and d.transaction == tx


def test_legacy_derivation_leaves_out_resource_and_validity():
    tx = x402_transaction(src.payment(), version=LEGACY_RECEIPT_VERSION)
    assert set(tx) == {"action", "from", "to", "amount", "nonce"}
    with pytest.raises(ReceiptError):
        x402_transaction(src.payment(), version="moltrust-x402/v0")


def test_legacy_v1_receipt_only_on_request():
    m, pay = src.mandate(), src.payment()
    legacy = src.with_receipt(pay, src.receipt_for(m, pay, LEGACY_RECEIPT_VERSION))
    accept = trust_mandates(mandate_digest(m))
    d = check_payment(legacy, src.requirements(), accept_mandate=accept)
    assert not d.allowed and d.reason == "receipt_invalid" and "binds neither" in d.detail
    d = check_payment(legacy, src.requirements(), accept_mandate=accept,
                      accept_legacy_v1=True)
    assert d.allowed and d.outcome == OUTCOME_ALLOW and "resource" not in d.transaction
    # A truthy non-bool does not switch it on.
    d = check_payment(legacy, src.requirements(), accept_mandate=accept,
                      accept_legacy_v1="yes")
    assert not d.allowed
    hook = require_moltrust_verdict(accept_mandate=accept, expected_resource=src.RESOURCE,
                                    accept_legacy_v1=True)
    assert hook(SimpleNamespace(payment_payload=legacy, requirements=src.requirements())) is None
    # With the flag a v2 receipt still passes, and a v1 receipt moved to another
    # resource still passes: that is the gap v1 leaves open.
    v2 = src.with_receipt(pay, src.receipt_for(m, pay))
    assert check_payment(v2, src.requirements(), accept_mandate=accept,
                         accept_legacy_v1=True).allowed
    moved = copy.deepcopy(legacy)
    moved["resource"]["url"] = src.RESOURCE_2
    assert check_payment(moved, src.requirements(), accept_mandate=accept,
                         accept_legacy_v1=True).allowed


def test_v2_receipt_does_not_pass_as_v1():
    """A v2 record recomputed under the v1 rule gives another digest."""
    m, pay = src.mandate(), src.payment()
    r = src.receipt_for(m, pay)
    r["version"] = LEGACY_RECEIPT_VERSION
    d = check_payment(src.with_receipt(pay, r), src.requirements(),
                      accept_mandate=trust_mandates(mandate_digest(m)), accept_legacy_v1=True)
    assert not d.allowed and d.reason == "receipt_not_bound"


def test_expected_resource():
    m, pay = src.mandate(), src.payment()
    paid = src.with_receipt(pay, src.receipt_for(m, pay))
    accept = trust_mandates(mandate_digest(m))
    assert check_payment(paid, src.requirements(), accept_mandate=accept,
                         expected_resource=src.RESOURCE).allowed
    d = check_payment(paid, src.requirements(), accept_mandate=accept,
                      expected_resource=src.RESOURCE_2)
    assert not d.allowed and d.reason == "payment_unreadable" and "resource" in d.detail
    # No normalization: a trailing slash is another resource.
    d = check_payment(paid, src.requirements(), accept_mandate=accept,
                      expected_resource=src.RESOURCE + "/")
    assert not d.allowed


@pytest.mark.parametrize("url", ["", 7, None, "x" * 2049])
def test_resource_url_shape(url):
    pay = src.payment()
    pay["resource"]["url"] = url
    with pytest.raises(ReceiptError):
        x402_transaction(pay)


def test_step_up_is_its_own_outcome():
    m, pay = src.mandate("hold"), src.payment()
    d = check_payment(src.with_receipt(pay, src.receipt_for(m, pay)), src.requirements(),
                      accept_mandate=trust_mandates(mandate_digest(m)))
    assert not d.allowed
    assert (d.reason, d.outcome, d.verdict) == ("step_up_required", OUTCOME_STEP_UP, "PENDING")
    assert "/enforce/ratify" in d.detail and d.core_digest
    hook = require_moltrust_verdict(accept_mandate=trust_mandates(mandate_digest(m)),
                                    expected_resource=src.RESOURCE)
    out = hook(SimpleNamespace(payment_payload=src.with_receipt(pay, src.receipt_for(m, pay)),
                               requirements=src.requirements()))
    assert out.reason.startswith("moltrust:step_up_required: ")


def test_every_other_abort_is_deny():
    for v in _load():
        if v["expect"] == "abort" and v["reason"] != "step_up_required":
            assert v["outcome"] == OUTCOME_DENY, v["id"]
    d = check_payment(None, accept_mandate=lambda *_: True)
    assert d.outcome == OUTCOME_DENY


def test_receipt_version_is_v2():
    assert RECEIPT_VERSION == "moltrust-x402/v2"
    m, pay = src.mandate(), src.payment()
    receipt = build_receipt(m, pay, _server_response(m, x402_transaction(pay)))
    assert receipt["version"] == RECEIPT_VERSION


def test_addresses_and_nonce_are_lowercased():
    pay = src.payment()
    pay["payload"]["authorization"]["to"] = src.PAY_TO.upper().replace("0X", "0x")
    pay["accepted"]["payTo"] = pay["payload"]["authorization"]["to"]
    pay["payload"]["authorization"]["nonce"] = src.NONCE.upper().replace("0X", "0x")
    tx = x402_transaction(pay)
    assert tx["to"] == src.PAY_TO and tx["nonce"] == src.NONCE


@pytest.mark.parametrize("bad", [None, "x", 7, [], {"x402Version": 2}])
def test_unreadable_payload_aborts(bad):
    d = check_payment(bad, accept_mandate=lambda *_: True)
    assert not d.allowed and d.reason == "payment_unreadable"


def test_accept_mandate_raising_aborts():
    def boom(*_):
        raise RuntimeError("store down")
    pay = src.with_receipt(src.payment(), src.receipt_for(src.mandate(), src.payment()))
    d = check_payment(pay, accept_mandate=boom)
    assert not d.allowed and d.reason == "check_failed"


def test_accept_mandate_truthy_non_bool_is_not_acceptance():
    pay = src.with_receipt(src.payment(), src.receipt_for(src.mandate(), src.payment()))
    d = check_payment(pay, accept_mandate=lambda *_: "yes")
    assert not d.allowed and d.reason == "mandate_not_accepted"


def test_hook_requires_accept_mandate():
    with pytest.raises(TypeError):
        require_moltrust_verdict(accept_mandate=None, expected_resource=ANY_RESOURCE)
    with pytest.raises(ValueError):
        trust_mandates("not-a-digest")


# ------------------------------------------------- hook: binding to the served resource
# Origin: external report of 16.12.2026 (ops X402-RESOURCE-HOOK-1216). The changelog of
# 0.10.0 named expected_resource on require_moltrust_verdict; the hook had no such
# parameter and never compared resource.url, so a payment made out for one resource
# passed on another one at the same price.

def _ctx(payment, url=None):
    ctx = SimpleNamespace(payment_payload=payment, requirements=src.requirements())
    if url is not None:
        adapter = SimpleNamespace(get_url=lambda: url)
        ctx.transport_context = SimpleNamespace(request=SimpleNamespace(adapter=adapter))
    return ctx


def _bound():
    m, pay = src.mandate(), src.payment()
    return trust_mandates(mandate_digest(m)), src.with_receipt(pay, src.receipt_for(m, pay))


@pytest.mark.parametrize("missing", [{}, {"expected_resource": None},
                                     {"expected_resource": ""}, {"expected_resource": 7}])
def test_hook_without_expected_resource_is_not_built(missing):
    accept, _ = _bound()
    with pytest.raises(TypeError, match="expected_resource"):
        require_moltrust_verdict(accept_mandate=accept, **missing)


@pytest.mark.parametrize("expected", [src.RESOURCE, request_url, lambda ctx: src.RESOURCE])
def test_hook_refuses_a_relabelled_payment(expected):
    """Payment for RESOURCE, served RESOURCE_2: abort. Served RESOURCE: pass."""
    accept, paid = _bound()
    served_2 = request_url if expected is request_url else (
        src.RESOURCE_2 if isinstance(expected, str) else (lambda ctx: src.RESOURCE_2))
    seen = []
    hook = require_moltrust_verdict(accept_mandate=accept, expected_resource=served_2,
                                    on_decision=seen.append)
    out = hook(_ctx(paid, src.RESOURCE_2))
    assert out is not None and out.reason.startswith("moltrust:payment_unreadable")
    assert "resource.url differs" in out.reason
    assert not seen[0].allowed


@pytest.mark.parametrize("expected", [src.RESOURCE, request_url, lambda ctx: src.RESOURCE])
def test_hook_passes_the_matching_payment(expected):
    """Silence probe: the payment for the served resource goes through unchanged."""
    accept, paid = _bound()
    hook = require_moltrust_verdict(accept_mandate=accept, expected_resource=expected)
    assert hook(_ctx(paid, src.RESOURCE)) is None


def test_hook_trailing_slash_is_another_resource():
    accept, paid = _bound()
    hook = require_moltrust_verdict(accept_mandate=accept, expected_resource=request_url)
    assert hook(_ctx(paid, src.RESOURCE + "/")) is not None


@pytest.mark.parametrize("broken", [lambda ctx: None, lambda ctx: "", lambda ctx: 1 / 0])
def test_hook_aborts_when_expected_resource_gives_no_url(broken):
    accept, paid = _bound()
    hook = require_moltrust_verdict(accept_mandate=accept, expected_resource=broken)
    out = hook(_ctx(paid, src.RESOURCE))
    assert out is not None and out.reason.startswith("moltrust:check_failed: expected_resource")


def test_request_url_without_http_request_aborts():
    accept, paid = _bound()
    hook = require_moltrust_verdict(accept_mandate=accept, expected_resource=request_url)
    out = hook(_ctx(paid))
    assert out.reason.startswith("moltrust:check_failed: expected_resource: hook context")


def test_any_resource_leaves_the_comparison_out():
    """For a facilitator: no served resource, every other check stays."""
    accept, paid = _bound()
    hook = require_moltrust_verdict(accept_mandate=accept, expected_resource=ANY_RESOURCE)
    assert hook(_ctx(paid, src.RESOURCE_2)) is None
    assert repr(ANY_RESOURCE) == "ANY_RESOURCE"


def test_hook_survives_a_broken_context_and_logger():
    seen = []
    hook = require_moltrust_verdict(accept_mandate=lambda *_: True,
                                    expected_resource=ANY_RESOURCE,
                                    on_decision=lambda d: (seen.append(d), 1 / 0))
    out = hook(object())
    assert out is not None and out.reason.startswith("moltrust:payment_unreadable")
    assert seen and not seen[0].allowed


def test_pydantic_like_model_is_read_by_alias():
    pay = src.with_receipt(src.payment(), src.receipt_for(src.mandate(), src.payment()))

    class Model:
        def model_dump(self, by_alias=False, exclude_none=False):
            assert by_alias
            return copy.deepcopy(pay)

    d = check_payment(Model(), accept_mandate=trust_mandates(mandate_digest(src.mandate())))
    assert d.allowed


# --------------------------------------------------------------------------- offline

def test_check_path_imports_no_http_client():
    code = ("import sys; import moltrust_enforce.x402_gate as g; "
            "print(','.join(m for m in ('httpx', 'requests', 'urllib3', 'ssl') "
            "if m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         check=True)
    assert out.stdout.strip() == ""


# --------------------------------------------------------------------------- agent side

def _server_response(mandate, transaction):
    """The JSON body POST /enforce/check returns, produced by the same core."""
    rec = enforce_check(mandate, transaction)
    return {"verdict": rec["verdict"], "reason": rec["reason"],
            "grant_index": rec["grant_index"], "trace": rec["trace"],
            "record": {"core": rec["core"], "core_digest": rec["core_digest"]}}


def test_end_to_end_agent_to_hook(no_network):
    mandate = src.mandate()
    pay = src.payment()
    # Agent: derive the transaction from its own payment, ask /enforce/check, build headers.
    response = _server_response(mandate, x402_transaction(pay))
    headers = build_x402_headers(mandate, pay, response)
    assert set(headers) == {"PAYMENT-SIGNATURE"}
    # Receiver: decode the header as the x402 server does, run the hook.
    hook = require_moltrust_verdict(accept_mandate=trust_mandates(mandate_digest(mandate)),
                                    expected_resource=src.RESOURCE)
    ctx = SimpleNamespace(payment_payload=decode_payment_header(headers["PAYMENT-SIGNATURE"]),
                          requirements=src.requirements())
    assert hook(ctx) is None
    # The same headers on a different payment: aborted.
    moved = decode_payment_header(headers["PAYMENT-SIGNATURE"])
    moved["accepted"]["payTo"] = moved["payload"]["authorization"]["to"] = src.OTHER
    out = hook(SimpleNamespace(payment_payload=moved,
                               requirements=src.requirements(pay_to=src.OTHER)))
    assert out.reason.startswith("moltrust:receipt_not_bound")


def test_end_to_end_with_client_verdict_object(no_network):
    import httpx

    mandate, pay = src.mandate(), src.payment()

    def handler(request):
        body = json.loads(request.content)
        return httpx.Response(200, json=_server_response(body["mandate"], body["transaction"]))

    client = EnforceClient("https://enforce.test", api_key="k", auto_register=False,
                           transport=httpx.MockTransport(handler))
    verdict = client.check(mandate, x402_transaction(pay))
    headers = build_x402_headers(mandate, pay, verdict)
    d = check_payment(decode_payment_header(headers["PAYMENT-SIGNATURE"]), src.requirements(),
                      accept_mandate=trust_mandates(mandate_digest(mandate)))
    assert d.allowed


@pytest.mark.parametrize("disp", ["hold", "forbid"])
def test_agent_helper_refuses_a_receipt_that_would_be_rejected(disp):
    m, pay = src.mandate(disp), src.payment()
    with pytest.raises(ReceiptError):
        build_receipt(m, pay, _server_response(m, x402_transaction(pay)))


def test_agent_helper_refuses_a_response_for_another_payment():
    m = src.mandate()
    other = _server_response(m, x402_transaction(src.payment(amount="20000")))
    with pytest.raises(ReceiptError):
        build_x402_headers(m, src.payment(), other)


def test_agent_helper_keeps_existing_extensions():
    m, pay = src.mandate(), src.payment()
    pay["extensions"] = {"bazaar": {"x": 1}}
    headers = build_x402_headers(m, pay, _server_response(m, x402_transaction(pay)))
    ext = decode_payment_header(headers["PAYMENT-SIGNATURE"])["extensions"]
    assert set(ext) == {"bazaar", "moltrust"}


def test_x402_sdk_abort_result_when_installed():
    schemas = pytest.importorskip("x402.schemas")
    hook = require_moltrust_verdict(accept_mandate=lambda *_: True,
                                    expected_resource=ANY_RESOURCE)
    assert isinstance(hook(SimpleNamespace(payment_payload={}, requirements=None)),
                      schemas.AbortResult)


def test_network_guard_bites(no_network):
    """Negative check for the fixture itself: a connection attempt fails the test."""
    with pytest.raises(AssertionError, match="network call"):
        socket.create_connection(("api.moltrust.ch", 443), timeout=1)
    with pytest.raises(AssertionError, match="network call"):
        socket.getaddrinfo("api.moltrust.ch", 443)


def test_real_x402_models_when_installed(no_network):
    payments = pytest.importorskip("x402.schemas")
    m, pay = src.mandate(), src.payment()
    headers = build_x402_headers(m, pay, _server_response(m, x402_transaction(pay)))
    model = payments.PaymentPayload.model_validate(
        decode_payment_header(headers["PAYMENT-SIGNATURE"]))
    reqs = payments.PaymentRequirements.model_validate(src.requirements())
    hook = require_moltrust_verdict(accept_mandate=trust_mandates(mandate_digest(m)),
                                    expected_resource=src.RESOURCE)
    assert hook(SimpleNamespace(payment_payload=model, requirements=reqs)) is None
    model.accepted.amount = "20000"
    model.payload["authorization"]["value"] = "20000"
    reqs.amount = "20000"
    out = hook(SimpleNamespace(payment_payload=model, requirements=reqs))
    assert isinstance(out, payments.AbortResult)
    assert out.reason.startswith("moltrust:receipt_not_bound")


def test_standalone_abort_without_x402(monkeypatch):
    monkeypatch.setitem(sys.modules, "x402", None)
    monkeypatch.setitem(sys.modules, "x402.schemas", None)
    hook = require_moltrust_verdict(accept_mandate=lambda *_: True,
                                    expected_resource=ANY_RESOURCE)
    out = hook(SimpleNamespace(payment_payload={}, requirements=None))
    assert type(out) is Abort and out.reason.startswith("moltrust:")


def test_readme_example_runs_green():
    script = pathlib.Path(__file__).resolve().parents[1] / "examples" / "x402_receiver_gate" \
        / "run_example.py"
    out = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "all expectations held" in out.stdout
