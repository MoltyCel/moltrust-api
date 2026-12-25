"""Opening the link of a confirmation mail confirms nothing (ops FIX-MAILLINK-KLICK-1225).

Some mail servers open every link of a mail to check it. As long as the GET
confirmed the address, a stranger could name somebody else's address, wait for
that check and start the trial of the address and of its company domain.

The routes run for real against the test database; the mail and Stripe are caught.
"""
import re
import uuid
from types import SimpleNamespace

import pytest
import stripe

import app.main as m
from app import subscriptions as subs

URL = "/billing/confirm-email"
BROWSER = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}


@pytest.fixture(autouse=True)
def _world(monkeypatch):
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)
    monkeypatch.setenv("STRIPE_PRICE_BASE_MONTHLY", "price_test_base")

    def made(kind):
        return lambda **kw: SimpleNamespace(id=f"{kind}_{uuid.uuid4().hex}",
                                            url="https://checkout.stripe.com/c/pay/test")

    monkeypatch.setattr(stripe.Customer, "create", staticmethod(made("cus")))
    monkeypatch.setattr(stripe.checkout.Session, "create", staticmethod(made("cs_test")))


@pytest.fixture
def mails(monkeypatch):
    sent = []

    async def deliver(to, subject, text):
        sent.append({"to": to, "subject": subject, "text": text})
        return True

    monkeypatch.setattr(subs, "deliver_mail", deliver)
    return sent


@pytest.fixture
def address():
    """A fresh company domain per test, so no test sees the trial of another."""
    return f"name@tc-{uuid.uuid4().hex[:12]}.example"


async def _checkout(client, key):
    return await client.post("/billing/checkout", headers={"X-API-Key": key}, json={"tier": "base"})


async def _account_with_link(client, mails, address):
    """(API key, token of the link that went to the address)."""
    r = await client.post("/auth/signup", json={"email": address})
    assert r.status_code == 200, r.text
    key = r.json()["api_key"]
    r = await _checkout(client, key)
    assert r.status_code == 202, r.text
    return key, re.search(r"confirm-email\?token=([A-Za-z0-9_\-]+)", mails[-1]["text"]).group(1)


async def _confirmed_at(token):
    async with m.db_pool.acquire() as conn:
        return await conn.fetchval(
            "SELECT confirmed_at FROM billing_email_confirmations WHERE token_hash = $1",
            subs._token_hash(token))


@pytest.mark.parametrize("method", ["GET", "HEAD"])
@pytest.mark.parametrize("headers", [BROWSER, {"Accept": "*/*"}, {"Accept": "application/json"}])
async def test_opening_the_link_confirms_nothing(async_client, mails, address, method, headers):
    key, token = await _account_with_link(async_client, mails, address)
    for _ in range(3):
        await async_client.request(method, URL, params={"token": token}, headers=headers)
    assert await _confirmed_at(token) is None
    r = await _checkout(async_client, key)
    assert r.status_code == 202, r.text


async def test_a_scanned_link_leaves_the_trial_to_the_holder(async_client, mails, address):
    stranger, scanned = await _account_with_link(async_client, mails, address)
    await async_client.get(URL, params={"token": scanned}, headers=BROWSER)
    r = await _checkout(async_client, stranger)
    assert r.status_code == 202, r.text

    holder, token = await _account_with_link(async_client, mails, address)
    r = await async_client.post(URL, params={"token": token}, headers=BROWSER)
    assert r.status_code == 200, r.text
    r = await _checkout(async_client, holder)
    assert r.status_code == 200 and r.json()["trial_days"] == 28, r.text


async def test_a_person_gets_a_page_and_its_button_confirms(async_client, mails, address):
    _key, token = await _account_with_link(async_client, mails, address)
    page = await async_client.get(URL, params={"token": token}, headers=BROWSER)
    assert page.status_code == 200
    assert page.headers["content-type"] == "text/html; charset=utf-8"
    assert page.headers["cache-control"] == "no-store"
    # Without an action the form goes to the address it was opened at, token included.
    assert re.findall(r"<form[^>]*>", page.text) == ['<form method="post">']
    assert page.text.count("<button") == 1
    # Nothing on the page sends the form by itself, and nothing on it comes from the caller.
    assert "<script" not in page.text and token not in page.text
    policy = page.headers["content-security-policy"]
    assert "default-src 'none'" in policy and "script-src" not in policy

    done = await async_client.post(URL, params={"token": token}, headers={
        **BROWSER, "Content-Type": "application/x-www-form-urlencoded"})
    assert done.status_code == 200 and done.headers["content-type"].startswith("text/html")
    assert "<form" not in done.text
    assert await _confirmed_at(token) is not None
    # Opened again, the page says so and has no button left.
    again = await async_client.get(URL, params={"token": token}, headers=BROWSER)
    assert again.status_code == 200 and again.text == done.text


async def test_an_agent_without_a_browser_posts_to_the_same_address(async_client, mails, address):
    key, token = await _account_with_link(async_client, mails, address)
    assert "POST" in mails[-1]["text"].split(token, 1)[1]  # the mail names the way
    r = await async_client.get(URL, params={"token": token})
    assert r.status_code == 200 and r.json()["confirmed"] is False and "POST" in r.json()["next"]
    r = await async_client.post(URL, params={"token": token})
    assert r.status_code == 200 and r.json()["confirmed"] is True, r.text
    first = await _confirmed_at(token)
    r = await async_client.get(URL, params={"token": token})
    assert r.json()["confirmed"] is True
    # A second POST keeps the first time.
    r = await async_client.post(URL, params={"token": token})
    assert r.status_code == 200 and await _confirmed_at(token) == first
    r = await _checkout(async_client, key)
    assert r.status_code == 200 and r.json()["trial_days"] == 28, r.text


@pytest.mark.parametrize("method", ["GET", "POST"])
async def test_a_bad_or_old_link_is_refused(async_client, mails, address, method):
    for token, status in (("", 400), ("x" * 129, 400), ("nope", 404)):
        r = await async_client.request(method, URL, params={"token": token}, headers=BROWSER)
        assert r.status_code == status, (token, r.text)
    _key, token = await _account_with_link(async_client, mails, address)
    async with m.db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE billing_email_confirmations SET sent_at = now() - interval '49 hours' "
            "WHERE token_hash = $1", subs._token_hash(token))
    r = await async_client.request(method, URL, params={"token": token}, headers=BROWSER)
    assert r.status_code == 404
    assert await _confirmed_at(token) is None
