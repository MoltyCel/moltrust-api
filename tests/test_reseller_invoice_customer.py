"""A reseller invoice goes to the reseller's own Stripe customer (ops FIX-RESELLER-KUNDE-1223).

Until 23.12.2026 the invoice of a reseller without a bound customer went to the
first Stripe customer with the same mail address. Anyone with an API key can
create such a customer through POST /billing/checkout, and would then have seen
the invoice in the customer portal.

Runs the route handler against moltstack_sandbox (conftest default) and cleans
up its rows. Stripe is an in-memory stand-in; nothing leaves the process.
"""
import types
import uuid

import pytest
import pytest_asyncio
import stripe
from fastapi import HTTPException

import app.main as _m
from app import accounts, reseller_admin

LIVE = "sk_live_unit"
TEST = "sk_test_unit"


class FakeStripe:
    """Customers and invoices in memory; Customer.list filters by mail, newest first."""

    def __init__(self):
        self.customers = {}
        self.invoices = []
        self.items = []
        self.retrieve_error = None
        self.after_create = None

    def create(self, **kw):
        cid = f"cus_t{uuid.uuid4().hex[:16]}"
        self.customers[cid] = types.SimpleNamespace(id=cid, **kw)
        if self.after_create:
            self.after_create(cid)
        return self.customers[cid]

    def list(self, email=None, limit=10, **kw):
        found = [c for c in reversed(list(self.customers.values())) if getattr(c, "email", None) == email]
        return types.SimpleNamespace(data=found[:limit])

    def retrieve(self, cid, **kw):
        if self.retrieve_error:
            raise self.retrieve_error
        return self.customers[cid]

    def invoice(self, **kw):
        self.invoices.append(kw)
        return types.SimpleNamespace(id=f"in_{len(self.invoices)}", status="draft", total=0)


@pytest.fixture
def fake(monkeypatch):
    f = FakeStripe()
    monkeypatch.setattr(stripe.Customer, "create", f.create)
    monkeypatch.setattr(stripe.Customer, "list", f.list)
    monkeypatch.setattr(stripe.Customer, "retrieve", f.retrieve)
    monkeypatch.setattr(stripe.InvoiceItem, "create", lambda **kw: f.items.append(kw))
    monkeypatch.setattr(stripe.Invoice, "create", f.invoice)
    monkeypatch.setattr(stripe, "api_key", None)
    _use_key(monkeypatch, LIVE)
    return f


def _use_key(monkeypatch, key):
    monkeypatch.setenv("STRIPE_SECRET_KEY_TEST", key)
    monkeypatch.setenv("RESELLER_INVOICE_LIVE", "1" if key == LIVE else "0")


@pytest_asyncio.fixture
async def resellers(app_with_lifespan):
    made = []

    async def make(customer=None):
        ref = accounts.new_payer_ref()
        mail = f"{ref}@reseller.example"
        async with _m.db_pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO accounts (payer_ref, email, stripe_customer_id) VALUES ($1, $2, $3)",
                ref, mail, customer)
            await conn.execute(
                "INSERT INTO reseller_accounts (payer_ref, login, password_hash, display_name, "
                "wholesale_price_cents) VALUES ($1, $1, 'x', 'Reseller GmbH', 400)", ref)
        made.append(ref)
        return ref, mail

    yield make
    async with _m.db_pool.acquire() as conn:
        await conn.execute("DELETE FROM reseller_accounts WHERE payer_ref = ANY($1::text[])", made)
        await conn.execute("DELETE FROM accounts WHERE payer_ref = ANY($1::text[])", made)


async def _invoice(payer_ref):
    return await reseller_admin.admin_draft_invoice(
        payer_ref, reseller_admin.InvoiceBody(), actor="unit-test")


async def _bound(payer_ref):
    async with _m.db_pool.acquire() as conn:
        return await conn.fetchval("SELECT stripe_customer_id FROM accounts WHERE payer_ref = $1", payer_ref)


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [LIVE, TEST])
async def test_a_strangers_customer_with_the_same_mail_gets_no_invoice(resellers, fake, monkeypatch, key):
    _use_key(monkeypatch, key)
    ref, mail = await resellers()
    # What POST /billing/checkout does for any API key that sends this address.
    stranger = fake.create(email=mail, metadata={"payer_ref": "pyr_stranger"})
    result = await _invoice(ref)
    assert result["customer"] != stranger.id
    assert [i["customer"] for i in fake.invoices + fake.items] == [result["customer"]] * 2
    assert fake.customers[result["customer"]].metadata["payer_ref"] == ref


@pytest.mark.asyncio
async def test_a_new_customer_is_bound_and_used_again(resellers, fake):
    ref, _ = await resellers()
    first = (await _invoice(ref))["customer"]
    assert await _bound(ref) == first
    assert (await _invoice(ref))["customer"] == first
    assert len(fake.customers) == 1


@pytest.mark.asyncio
async def test_silence_the_bound_customer_is_used(resellers, fake):
    own = fake.create(email="other@reseller.example")
    ref, mail = await resellers(customer=own.id)
    fake.create(email=mail)
    assert (await _invoice(ref))["customer"] == own.id
    assert await _bound(ref) == own.id
    assert len(fake.customers) == 2


@pytest.mark.asyncio
async def test_a_deleted_bound_customer_stops_the_invoice(resellers, fake):
    own = fake.create(email="own@reseller.example", deleted=True)
    ref, _ = await resellers(customer=own.id)
    with pytest.raises(HTTPException) as e:
        await _invoice(ref)
    assert e.value.status_code == 409
    assert fake.invoices == [] and fake.items == [] and len(fake.customers) == 1
    assert await _bound(ref) == own.id


@pytest.mark.asyncio
async def test_an_unreadable_bound_customer_stops_the_invoice(resellers, fake):
    own = fake.create(email="own@reseller.example")
    ref, _ = await resellers(customer=own.id)
    fake.retrieve_error = stripe.APIConnectionError("down")
    with pytest.raises(stripe.APIConnectionError):
        await _invoice(ref)
    assert fake.invoices == [] and fake.items == [] and len(fake.customers) == 1


@pytest.mark.asyncio
async def test_a_customer_that_cannot_be_bound_gets_no_invoice(resellers, fake, monkeypatch):
    ref, _ = await resellers()

    async def lost_race(conn, payer_ref, customer_id):
        return accounts.BIND_ACCOUNT_HAS_OTHER

    monkeypatch.setattr(accounts, "bind_stripe_customer", lost_race)
    with pytest.raises(HTTPException) as e:
        await _invoice(ref)
    assert e.value.status_code == 409
    assert fake.invoices == [] and fake.items == []


@pytest.mark.asyncio
@pytest.mark.parametrize("bound", [None, "cus_live_only"])
async def test_a_test_key_neither_reads_nor_writes_the_binding(resellers, fake, monkeypatch, bound):
    # accounts.stripe_customer_id holds live customers. A test customer in it would
    # break the account's next checkout, and a test key cannot read a live customer.
    _use_key(monkeypatch, TEST)
    customer = f"{bound}_{uuid.uuid4().hex[:8]}" if bound else None
    ref, _ = await resellers(customer=customer)
    result = await _invoice(ref)
    assert result["customer"] in fake.customers
    assert await _bound(ref) == customer
