"""Test accounts for catalog reviewers (ops ARCADE-KATALOG-1223), app/reviewer_access.py.

The routes run for real against the test database; only the mail is caught. Each
limit listed in the module has a test that reaches it, and one that shows the
normal case next to it passes.
"""
import json
import pathlib
import re
import uuid

import pytest
import yaml

import app.main as m
from app import reviewer_access as ra
from app import subscriptions

ROOT = pathlib.Path(__file__).resolve().parent.parent
ASK, CLAIM = "/auth/reviewer-access", "/auth/reviewer-access/claim"


@pytest.fixture
def domain(monkeypatch):
    """A fresh listed domain per test, so no test sees the rows of another."""
    d = f"tc-{uuid.uuid4().hex[:12]}.example"
    monkeypatch.setattr(ra, "listed_domains", lambda: frozenset({d}))
    monkeypatch.setattr(ra._limiter, "enabled", False)
    monkeypatch.setattr(m.limiter, "enabled", False)
    return d


@pytest.fixture
def mails(monkeypatch):
    sent = []

    async def deliver(to, subject, text):
        sent.append((to, subject, text))
        return True

    monkeypatch.setattr(subscriptions, "deliver_mail", deliver)
    return sent


def _code(text: str) -> str:
    return re.search(r'"code": "([0-9a-f]{64})"', text).group(1)


async def _account(client, mails, address):
    r = await client.post(ASK, json={"email": address})
    assert r.status_code == 202, r.text
    code = _code(mails[-1][2])
    assert code not in r.text
    c = await client.post(CLAIM, json={"code": code})
    assert c.status_code == 200, c.text
    return code, c.json()


async def test_a_listed_reviewer_gets_an_account_through_the_mailbox(async_client, domain, mails):
    code, body = await _account(async_client, mails, f"a@{domain}")
    assert [t for t, _, _ in mails] == [f"a@{domain}"]
    assert re.fullmatch(r"mt_[0-9a-f]{32}", body["api_key"])
    me = await async_client.get("/agent/me", headers={"X-API-Key": body["api_key"]})
    assert me.status_code == 200, me.text
    assert body["did"] in me.text
    async with m.db_pool.acquire() as conn:
        assert await conn.fetchval("SELECT balance FROM credit_balances WHERE did = $1",
                                   body["did"]) == ra.CREDITS
        # platform test: app/anchor_guard.py keeps the productive signer away.
        assert await conn.fetchval("SELECT platform FROM agents WHERE did = $1",
                                   body["did"]) == "test"
        row = await conn.fetchrow("SELECT * FROM reviewer_access WHERE did = $1", body["did"])
        days = await conn.fetchval("SELECT extract(day FROM key_expires_at - claimed_at) "
                                   "FROM reviewer_access WHERE did = $1", body["did"])
    assert days == ra.KEY_DAYS
    assert code not in str(dict(row)) and body["api_key"] not in str(dict(row))


async def test_the_claim_names_the_fields_it_ignored(async_client, domain, mails):
    """The route creates an agent, so it answers like the register routes (ops
    FIX-REGISTER-FELDER-1224): names only, and no new key for a known call."""
    _, plain = await _account(async_client, mails, f"a@{domain}")
    assert "ignored_fields" not in plain
    asked = await async_client.post(ASK, json={"email": f"b@{domain}"})
    assert asked.status_code == 202, asked.text
    r = await async_client.post(CLAIM, json={
        "code": _code(mails[-1][2]), "chain_mode": "none", "private_key": "value-that-stays-out"})
    assert r.status_code == 200, r.text
    assert r.json().get("ignored_fields") == ["chain_mode", "private_key"]
    assert "value-that-stays-out" not in r.text
    assert set(r.json()) - {"ignored_fields"} == set(plain)


async def test_a_code_works_once(async_client, domain, mails):
    code, _ = await _account(async_client, mails, f"a@{domain}")
    again = await async_client.post(CLAIM, json={"code": code})
    assert again.status_code == 404
    assert "api_key" not in again.json()


async def test_an_expired_code_is_refused(async_client, domain, mails):
    await async_client.post(ASK, json={"email": f"a@{domain}"})
    async with m.db_pool.acquire() as conn:
        await conn.execute("UPDATE reviewer_access SET code_expires_at = now() - interval '1 second' "
                           "WHERE email_domain = $1", domain)
    r = await async_client.post(CLAIM, json={"code": _code(mails[-1][2])})
    assert r.status_code == 404


@pytest.mark.parametrize("address", ["a@other.example", "a@sub.{d}", "a@x{d}", "a@{d}.evil.example"])
async def test_an_unlisted_domain_gets_no_mail(async_client, domain, mails, address):
    r = await async_client.post(ASK, json={"email": address.format(d=domain)})
    assert r.status_code == 403
    assert r.json()["error"] == "domain_not_listed"
    assert "register-usage" in r.json()["free_key"]
    assert mails == []


@pytest.mark.parametrize("address", [
    "a@evil.example,b@{d}", "a@evil.example\nBcc: b@{d}", "a b@{d}", "<a@{d}>", "\u00e4@{d}", "@{d}"])
async def test_an_address_that_is_not_one_plain_address_is_refused(async_client, domain, mails, address):
    r = await async_client.post(ASK, json={"email": address.format(d=domain)})
    assert r.status_code == 422
    assert mails == []


async def test_one_mail_per_address_and_five_per_domain(async_client, domain, mails):
    first = await async_client.post(ASK, json={"email": f"a@{domain}"})
    assert first.status_code == 202
    assert (await async_client.post(ASK, json={"email": f"a@{domain}"})).status_code == 429
    for i in range(ra.MAILS_PER_DOMAIN - 1):
        assert (await async_client.post(ASK, json={"email": f"b{i}@{domain}"})).status_code == 202
    assert (await async_client.post(ASK, json={"email": f"c@{domain}"})).status_code == 429
    assert len(mails) == ra.MAILS_PER_DOMAIN


def _from(ip: str) -> dict:
    """Headers of a call that reached the API through its proxy from `ip`."""
    return {"X-Real-IP": ip}


async def test_five_requests_of_a_stranger_do_not_lock_out_the_team(async_client, domain, mails):
    """ops FIX-REVIEWER-SPERRE-1225: five calls with made-up addresses used up the
    mails of the whole domain for a day, and its reviewers got 429 and no code."""
    for i in range(5):
        await async_client.post(ASK, json={"email": f"nobody{i}@{domain}"}, headers=_from("203.0.113.7"))
    team = f"reviewer@{domain}"
    r = await async_client.post(ASK, json={"email": team}, headers=_from("198.51.100.7"))
    assert r.status_code == 202, r.text
    assert mails[-1][0] == team
    account = await async_client.post(CLAIM, json={"code": _code(mails[-1][2])})
    assert account.status_code == 200, account.text


async def test_a_refusal_names_the_mailbox_that_helps(async_client, domain, mails):
    await async_client.post(ASK, json={"email": f"a@{domain}"})
    again = await async_client.post(ASK, json={"email": f"a@{domain}"})
    assert again.status_code == 429
    assert "info@moltrust.ch" in again.json()["detail"]


async def test_three_accounts_per_domain_also_when_the_codes_are_older(async_client, domain, mails):
    for i in range(ra.ACCOUNTS_PER_DOMAIN + 1):
        assert (await async_client.post(ASK, json={"email": f"a{i}@{domain}"})).status_code == 202
    codes = [_code(t) for _, _, t in mails]
    for code in codes[:ra.ACCOUNTS_PER_DOMAIN]:
        assert (await async_client.post(CLAIM, json={"code": code})).status_code == 200
    late = await async_client.post(CLAIM, json={"code": codes[-1]})
    assert late.status_code == 429
    assert "api_key" not in late.json()
    assert (await async_client.post(ASK, json={"email": f"z@{domain}"})).status_code == 429


async def test_a_mail_that_was_not_sent_does_not_use_up_the_day(async_client, domain, monkeypatch, mails):
    async def fails(*a):
        return False

    delivers = subscriptions.deliver_mail
    monkeypatch.setattr(subscriptions, "deliver_mail", fails)
    assert (await async_client.post(ASK, json={"email": f"a@{domain}"})).status_code == 503
    monkeypatch.setattr(subscriptions, "deliver_mail", delivers)
    assert (await async_client.post(ASK, json={"email": f"a@{domain}"})).status_code == 202


async def test_the_key_ends_and_a_running_one_stays(async_client, domain, mails):
    _, ended = await _account(async_client, mails, f"a@{domain}")
    _, running = await _account(async_client, mails, f"b@{domain}")
    async with m.db_pool.acquire() as conn:
        await conn.execute("UPDATE reviewer_access SET key_expires_at = now() - interval '1 second' "
                           "WHERE did = $1", ended["did"])
    await ra.sweep_once(m.db_pool, m.API_KEY_DIGESTS)

    async def status(key):
        return (await async_client.get("/agent/me", headers={"X-API-Key": key})).status_code

    assert await status(ended["api_key"]) == 403
    assert await status(running["api_key"]) == 200
    # A restart reads the table: the ended key stays out.
    m.API_KEY_DIGESTS.clear()
    await m.load_api_keys()
    assert await status(ended["api_key"]) == 403
    assert await status(running["api_key"]) == 200


async def test_another_process_drops_a_key_the_first_one_ended(async_client, domain, mails):
    _, body = await _account(async_client, mails, f"a@{domain}")
    other = set(m.API_KEY_DIGESTS)
    async with m.db_pool.acquire() as conn:
        await conn.execute("UPDATE reviewer_access SET key_expires_at = now() - interval '1 second' "
                           "WHERE did = $1", body["did"])
    await ra.sweep_once(m.db_pool, m.API_KEY_DIGESTS)
    await ra.sweep_once(m.db_pool, other)
    assert ra.stored_form(body["api_key"]) not in other


async def test_the_credits_stay_with_the_account(async_client, domain, mails, credit_test_agent):
    _, body = await _account(async_client, mails, f"a@{domain}")
    other, other_key = await credit_test_agent(10)
    out = await async_client.post("/credits/transfer", headers={"X-API-Key": body["api_key"]},
                                  json={"from_did": body["did"], "to_did": other, "amount": 1})
    assert out.status_code == 402
    assert "reviewer" in out.json()["detail"]
    # An ordinary account transfers as before.
    ok = await async_client.post("/credits/transfer", headers={"X-API-Key": other_key},
                                 json={"from_did": other, "to_did": body["did"], "amount": 1})
    assert ok.status_code == 200, ok.text


@pytest.mark.parametrize("review_first", [True, False])
async def test_a_test_account_and_an_own_signup_do_not_block_each_other(
        async_client, domain, mails, review_first):
    address = f"a@{domain}"

    async def signup():
        r = await async_client.post("/auth/signup", json={"email": address})
        assert r.json()["status"] == "created", r.text

    if review_first:
        await _account(async_client, mails, address)
        await signup()
    else:
        await signup()
        await _account(async_client, mails, address)


async def test_a_missing_table_does_not_end_the_transaction_of_a_transfer(async_client):
    async with m.db_pool.acquire() as conn:
        tx = conn.transaction()
        await tx.start()
        try:
            await conn.execute("DROP TABLE reviewer_access")
            assert await ra.is_reviewer_did(conn, "did:moltrust:aaaaaaaaaaaaaaaa") is False
            assert await conn.fetchval("SELECT 1") == 1
        finally:
            await tx.rollback()


async def test_the_invariant_is_silent_and_sees_a_key_past_its_end(async_client, domain, mails):
    inv = yaml.safe_load((ROOT / "docs/invariants/c-reviewer-access-limits.yaml").read_text())
    _, body = await _account(async_client, mails, f"a@{domain}")
    async with m.db_pool.acquire() as conn:
        quiet = await conn.fetchval(inv["abfrage"]["wert"])
        assert inv["erwartung"]["wert"] in quiet, quiet
        await conn.execute("UPDATE reviewer_access SET key_expires_at = now() - interval '2 hours' "
                           "WHERE did = $1", body["did"])
        late = await conn.fetchval(inv["abfrage"]["wert"])
        assert "late=1" in late and inv["erwartung"]["wert"] not in late
        await conn.execute("UPDATE api_keys SET active = false WHERE owner_did = $1", body["did"])


def test_the_list_holds_plain_domains_and_no_public_mail_provider():
    data = json.loads(ra.DOMAINS_FILE.read_text())
    domains = [d["domain"] for d in data["domains"]]
    assert domains and len(domains) == len(set(domains))
    for d in domains:
        assert re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", d), d
    assert not set(domains) & m.PUBLIC_EMAIL_PROVIDERS


def test_the_invariant_uses_the_limit_of_the_code():
    inv = (ROOT / "docs/invariants/c-reviewer-access-limits.yaml").read_text()
    assert f"HAVING count(*) > {ra.ACCOUNTS_PER_DOMAIN})" in inv
