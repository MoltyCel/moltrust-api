"""/wallet/{address} sends a wallet without a DID to a registration that exists
(ops VORSCHLAG-7990734355). Until 23.12.2026 it named https://moltrust.ch/register,
which answers 404."""
import uuid
from urllib.parse import urlsplit

import pytest


@pytest.fixture
async def paying_wallet(app_with_lifespan):
    """A wallet with one payment and no agent."""
    from app.main import db_pool
    address = "0x" + uuid.uuid4().hex + uuid.uuid4().hex[:8]
    tx = "0x" + uuid.uuid4().hex * 2
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO payment_events (tx_hash, from_address, to_address, amount_usdc, token) "
            "VALUES ($1, $2, $3, 1, 'USDC')", tx, address, "0x" + "0" * 40)
    yield address
    async with db_pool.acquire() as conn:
        await conn.execute("DELETE FROM payment_events WHERE tx_hash = $1", tx)


async def test_wallet_without_a_did_gets_a_registration_that_exists(async_client, paying_wallet):
    body = (await async_client.get(f"/wallet/{paying_wallet}")).json()
    assert body["found"] is True and body["registered"] is False
    url = urlsplit(body["register_url"])
    assert f"{url.scheme}://{url.netloc}" == "https://api.moltrust.ch"
    r = await async_client.post(url.path, json={})
    assert r.status_code == 422, "the route exists and asks for its fields"
