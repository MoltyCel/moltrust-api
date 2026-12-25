"""A signup with somebody else's mail address takes nothing from its holder
(ops FIX-SIGNUP-MAIL-1224).

POST /auth/signup does not ask whether the caller reads mail at the address. So
the address may not decide who gets a key, and it gets no mail about an account
its holder never opened, except the link that asks for the confirmation.

The routes run for real against the test database; only the mail is caught.
"""
import re
import uuid

import pytest

import app.main as m
from app import evidence_quota as eq
from app import subscriptions as subs
from app.api_key_store import stored_form

ROUTE = "POST /guard/api/molcheck/check"
QUOTA = 5  # the notice is due at 4


@pytest.fixture(autouse=True)
def _limits(monkeypatch):
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)
    monkeypatch.setitem(eq.QUOTA, eq.FREE_PLAN, QUOTA)
    monkeypatch.setenv("STRIPE_PRICE_BASE_MONTHLY", "price_test_base")


@pytest.fixture
def mails(monkeypatch):
    sent = []

    async def deliver(to, subject, text):
        sent.append({"to": to, "subject": subject, "text": text})
        return True

    monkeypatch.setattr(subs, "deliver_mail", deliver)
    monkeypatch.setattr(eq, "deliver_mail", deliver)
    return sent


@pytest.fixture
def domain():
    """A fresh mail domain per test, so no test sees the rows of another."""
    return f"tc-{uuid.uuid4().hex[:12]}.example"


async def _signup(client, address):
    r = await client.post("/auth/signup", json={"email": address})
    assert r.status_code == 200, r.text
    return r.json()


async def _key(client, address) -> str:
    body = await _signup(client, address)
    assert body["status"] == "created" and body["api_key"].startswith("mt_"), body
    return body["api_key"]


async def _use(client, key, receipts=1):
    for _ in range(receipts):
        r = await client.post("/evidence/charge", headers={"X-API-Key": key},
                              json={"route": ROUTE, "op": uuid.uuid4().hex * 2})
        assert r.status_code == 200, r.text


def _token(mail) -> str:
    return re.search(r"confirm-email\?token=([A-Za-z0-9_\-]+)", mail["text"]).group(1)


def _is_link(mail) -> bool:
    return "/billing/confirm-email?token=" in mail["text"]


# ── the address blocks nobody ────────────────────────────────────────────────

@pytest.mark.parametrize("stranger,holder", [
    ("name@{d}", "name@{d}"),
    ("name+x@{d}", "name@{d}"),
    ("name@{d}", "name+work@{d}"),
    ("NAME@{d}", "name@{d}"),
    ("na.me{u}+x@gmail.com", "name{u}@gmail.com"),
])
async def test_the_holder_gets_a_key_after_a_stranger_used_the_address(
        async_client, domain, stranger, holder):
    names = {"d": domain, "u": uuid.uuid4().hex[:12]}
    foreign = await _signup(async_client, stranger.format(**names))
    own = await _signup(async_client, holder.format(**names))
    assert own["status"] == "created", own
    assert own["api_key"] != foreign["api_key"]
    # The holder's account is their own, and the key works.
    assert own["payer_ref"] and own["payer_ref"] != foreign["payer_ref"]
    await _use(async_client, own["api_key"])


async def test_many_foreign_signups_do_not_block_either(async_client, domain):
    for i in range(6):
        await _signup(async_client, f"name+{i}@{domain}")
        await _signup(async_client, f"name@{domain}")
    await _use(async_client, await _key(async_client, f"name@{domain}"))


async def test_a_foreign_key_from_before_the_change_does_not_block_and_keeps_working(
        async_client, domain):
    old = f"mt_{uuid.uuid4().hex}"
    async with m.db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO api_keys (key, email, email_normalized) VALUES ($1, $2, $2)",
            stored_form(old), f"name@{domain}")
    m.API_KEY_DIGESTS.add(stored_form(old))
    await _key(async_client, f"name@{domain}")
    r = await async_client.get("/evidence/usage", headers={"X-API-Key": old})
    assert r.status_code == 200, r.text


# ── the address gets the link and nothing else ───────────────────────────────

@pytest.mark.parametrize("address", ["name@{d}", "name+x@{d}"])
async def test_an_unconfirmed_address_gets_one_link_and_no_notice(async_client, mails, domain, address):
    address = address.format(d=domain)
    key = await _key(async_client, address)
    assert mails == []                          # the signup itself sends nothing
    await _use(async_client, key, QUOTA - 2)
    assert mails == []                          # silent below the threshold
    await _use(async_client, key, 2)
    assert [x["to"] for x in mails] == [address]
    assert _is_link(mails[0])
    # Nothing about the stranger's account.
    whole = mails[0]["subject"] + mails[0]["text"]
    assert eq.upgrade_link(eq.FREE_PLAN) not in whole and "receipts used" not in whole
    # A refused receipt past the quota sends nothing more.
    r = await async_client.post("/evidence/charge", headers={"X-API-Key": key},
                                json={"route": ROUTE, "op": uuid.uuid4().hex * 2})
    assert r.status_code == 402
    assert len(mails) == 1


async def test_a_confirmed_address_gets_the_notice_once(async_client, mails, domain):
    address = f"name@{domain}"
    key = await _key(async_client, address)
    await _use(async_client, key, QUOTA - 1)
    assert len(mails) == 1 and _is_link(mails[0])
    r = await async_client.get("/billing/confirm-email", params={"token": _token(mails[0])})
    assert r.status_code == 200, r.text
    await _use(async_client, key)
    assert len(mails) == 2 and mails[1]["to"] == address
    assert eq.upgrade_link(eq.FREE_PLAN) in mails[1]["text"] and not _is_link(mails[1])
    # Opening the link again does not bring the notice a second time.
    await async_client.get("/billing/confirm-email", params={"token": _token(mails[0])})
    async with m.db_pool.acquire() as conn:
        assert await conn.fetchval(
            "SELECT count(*) FROM evidence_meter e JOIN api_keys k ON k.payer_ref = e.account_ref "
            "WHERE k.key = $1 AND e.warned_80_at IS NULL", stored_form(key)) == 0
    assert len(mails) == 2


async def test_an_address_confirmed_for_the_trial_gets_the_notice_at_once(async_client, mails, domain):
    key = await _key(async_client, f"name@{domain}")
    r = await async_client.post("/billing/checkout", headers={"X-API-Key": key}, json={"tier": "base"})
    assert r.status_code == 202, r.text
    await async_client.get("/billing/confirm-email", params={"token": _token(mails[0])})
    await _use(async_client, key, QUOTA - 1)
    assert len(mails) == 2
    assert eq.upgrade_link(eq.FREE_PLAN) in mails[1]["text"]


async def test_a_confirmation_counts_for_one_account_only(async_client, mails, domain):
    """The holder confirms their own account; a stranger's account with the same
    address still gets no notice through."""
    address = f"name@{domain}"
    own, foreign = await _key(async_client, address), await _key(async_client, address)
    await _use(async_client, own, QUOTA - 1)
    await async_client.get("/billing/confirm-email", params={"token": _token(mails[0])})
    await _use(async_client, foreign, QUOTA - 1)
    assert len(mails) == 2 and _is_link(mails[1])


async def test_many_accounts_cannot_flood_an_address_with_links(async_client, mails, domain):
    codes = []
    for _ in range(8):
        key = await _key(async_client, f"name@{domain}")
        r = await async_client.post("/billing/checkout", headers={"X-API-Key": key},
                                    json={"tier": "base"})
        codes.append(r.status_code)
    assert codes == [202] * 5 + [429] * 3
    assert len(mails) == 5
    # Silent next to it: another address from the same network gets its link.
    key = await _key(async_client, f"other@{domain}")
    r = await async_client.post("/billing/checkout", headers={"X-API-Key": key}, json={"tier": "base"})
    assert r.status_code == 202 and r.json()["mail_sent"] is True
