"""What a buyer reads after subscribing on AWS Marketplace has to be true.

The offer there is free. Paid plans are bought on moltrust.ch, and the contact
in the listing is hello@moltrust.ch. Until 31.12.2026 the welcome page said
"billing runs through AWS" and every page named support@moltrust.ch
(ops AWS-BEGRUESSUNG-1231). Every page of the route is asked over HTTP here.
"""
import re

import pytest
from botocore.exceptions import ClientError

import app.aws_marketplace as awsmp

_ACCT = "111122224444"
_CONTACT = "hello@moltrust.ch"
_BILLING = re.compile(r"\b(?:bill(?:s|ed|ing)?|invoic\w*|charg\w*)\b", re.I)


async def _cleanup():
    import app.main as m
    async with m.db_pool.acquire() as conn:
        await conn.execute(
            "DELETE FROM aws_marketplace_subscribers WHERE customer_aws_account_id = $1", _ACCT)


async def _page(client, monkeypatch, case):
    """Return the answer of the route in the named state."""
    data = {"x-amzn-marketplace-token": "tok"}

    def resolve(token):
        if case == "invalid token":
            raise ClientError(
                {"Error": {"Code": "InvalidTokenException", "Message": "x"}}, "ResolveCustomer")
        if case == "not configured":
            raise RuntimeError("no credentials")
        if case == "no account id":
            return {"ProductCode": awsmp.PRODUCT_CODE}
        return {"CustomerAWSAccountId": _ACCT, "ProductCode": awsmp.PRODUCT_CODE}

    monkeypatch.setattr(awsmp, "_resolve_customer", resolve)
    if case == "ended":
        async def ended(*_args):
            return awsmp.STATUS_CANCELLED
        monkeypatch.setattr(awsmp, "_persist_subscriber", ended)
    if case == "no token":
        data = {}
    return await client.post("/aws/fulfillment", data=data)


CASES = {
    "welcome": 200,
    "no account id": 200,
    "ended": 200,
    "invalid token": 400,
    "no token": 422,
    "not configured": 503,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES)
async def test_no_page_says_that_aws_bills(async_client, monkeypatch, case):
    r = await _page(async_client, monkeypatch, case)
    await _cleanup()
    assert r.status_code == CASES[case]
    assert r.headers["content-type"].startswith("text/html")
    assert not _BILLING.search(r.text), _BILLING.search(r.text)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES)
async def test_every_page_names_the_contact_of_the_listing(async_client, monkeypatch, case):
    r = await _page(async_client, monkeypatch, case)
    await _cleanup()
    assert set(re.findall(r"[\w.+-]+@moltrust\.ch", r.text)) == {_CONTACT}


@pytest.mark.asyncio
async def test_welcome_leads_to_key_quickstart_mcp_and_plans(async_client, monkeypatch):
    r = await _page(async_client, monkeypatch, "welcome")
    await _cleanup()
    links = re.findall(r'href="([^"]+)"', r.text)
    assert f"https://moltrust.ch/developers.html?aws_ref={_ACCT}#quickstart" in links
    assert "https://moltrust.ch/pricing.html" in links
    assert "https://api.moltrust.ch/docs" in links
    # The endpoint answers a browser's GET with 405, so it is text to copy.
    assert "<code>https://api.moltrust.ch/mcp</code>" in r.text
    assert "https://api.moltrust.ch/mcp" not in links


def test_the_billing_pattern_finds_the_old_sentence_and_leaves_the_new_one():
    assert _BILLING.search("connect your agents &mdash; billing runs through AWS.")
    assert not _BILLING.search("This subscription is free. Paid plans are sold on moltrust.ch.")


def test_the_guard_passes_the_pages_and_catches_the_old_text():
    from scripts import check_aws_welcome as check
    pages = awsmp.all_pages()
    assert [p for name, html in pages.items() for p in check.judge(name, html)] == []
    assert "https://moltrust.ch/pricing.html" in check.links(pages)
    old = "billing runs through AWS. Support: support@moltrust.ch"
    assert len(check.judge("welcome", old)) == 2
    assert check.judge("welcome", "no contact at all") != []
