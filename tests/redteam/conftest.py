"""Fixtures for the red-team suite (ops REDTEAM-1).

Every test under tests/redteam runs with the egress guard on and the chain
stubbed, whether it asks for them or not. A red-team test that can reach the
production API or a real RPC node is the one thing this suite must never be.
"""
import pytest
import pytest_asyncio

from tests.redteam import lab as _lab


@pytest.fixture(autouse=True)
def _sealed():
    with _lab.no_egress(), _lab.chain_stub() as stub:
        yield stub


@pytest.fixture
def chain(_sealed):
    """The chain stub of this test: .calls, .sent(), .fail, .overrides."""
    return _sealed


@pytest_asyncio.fixture
async def pool():
    """app.main's pool against the CI database."""
    return await _lab.start_pool()


@pytest.fixture
def lab():
    return _lab
