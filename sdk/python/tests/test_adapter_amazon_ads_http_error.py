"""A call the server refused with an HTTP error is forbidden for that reason.

Until 25.12.2026 `decide` compared the client's local DENY with the local recompute. On a
call the mandate permits, the plan limit (402) came out as "server verdict DENY does not
recompute (local PERMIT)", which reads like a wrong verdict (ops FIX-ADS-GRUND-1223).
"""
import httpx
import pytest

from moltrust_enforce.adapters.amazon_ads import ALLOW, FORBID, Forbidden
from moltrust_enforce.client import Verdict

from test_adapter_amazon_ads import BUDGET, CTX, Recorder, budget_args, guard

# The body app/ads_plan.py `gate` answers with, shortened to the fields that matter here.
PLAN_LIMIT = {
    "error": "ads_plan_ad_accounts_exceeded",
    "message": "The mandate covers 2 ad accounts; the free plan allows 1. Upgrade or raise "
               "the quantity (one Pro seat per ad account).",
    "plan": "free",
}


def answering(status, body):
    return httpx.MockTransport(lambda _request: httpx.Response(status, json=body))


def test_plan_limit_402_is_named_as_the_reason():
    out = guard(transport=answering(402, PLAN_LIMIT)).decide(BUDGET, budget_args(150.0), CTX)
    assert out.disposition == FORBID
    assert "HTTP 402" in out.reason and "the free plan allows 1" in out.reason
    assert "does not recompute" not in out.reason


def test_unavailable_503_is_named_as_the_reason():
    out = guard(transport=answering(503, {"detail": "database unavailable"})).decide(
        BUDGET, budget_args(150.0), CTX)
    assert out.disposition == FORBID
    assert "HTTP 503" in out.reason and "database unavailable" in out.reason
    assert "does not recompute" not in out.reason


def test_transport_failure_is_named_as_the_reason():
    def down(_request):
        raise httpx.ConnectError("connection refused")
    out = guard(transport=httpx.MockTransport(down)).decide(BUDGET, budget_args(150.0), CTX)
    assert out.disposition == FORBID
    assert "transport failure" in out.reason and "does not recompute" not in out.reason


@pytest.mark.parametrize("status", [402, 503])
def test_http_error_never_runs_the_call(status):
    rec = Recorder()
    with pytest.raises(Forbidden):
        guard(transport=answering(status, PLAN_LIMIT)).call(BUDGET, budget_args(150.0), rec, CTX)
    assert rec.calls == []


def test_a_verdict_without_a_server_answer_never_allows():
    class LocalPermit:
        def check(self, _mandate, _transaction):
            return Verdict(verdict="PERMIT", reason="made up", from_server=False)
    g = guard()
    g.client = LocalPermit()
    assert g.decide(BUDGET, budget_args(150.0), CTX).disposition == FORBID


def test_a_server_permit_still_allows():
    assert guard().decide(BUDGET, budget_args(150.0), CTX).disposition == ALLOW
