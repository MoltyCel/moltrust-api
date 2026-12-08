"""The red-team fixtures as a pytest plugin (ops REDTEAM-1).

Loaded by tests/redteam/conftest.py for the suite, and by
``scripts/redteam/lab.sh test`` with ``-p tests.redteam.plugin`` for any test
file, so that a finding written outside tests/redteam (the weekly session
writes to redteam-out/) runs sealed as well: egress refused, chain stubbed,
the stand-in environment of tests/conftest.py in place.
"""
import tests.conftest  # noqa: F401  stand-in secrets, sandbox DB, write guard

import pytest
import pytest_asyncio

from tests.redteam import lab as _lab


@pytest.fixture(scope="session", autouse=True)
def _startup_schema():
    """Tables the app creates at startup, built once per session (see lab.ensure_startup_schema)."""
    import asyncio
    failed = asyncio.run(_lab.ensure_startup_schema())
    for f in failed:
        print(f"lab: startup schema step failed: {f}")
    yield failed


@pytest.fixture(autouse=True)
def _sealed():
    with _lab.no_egress(), _lab.chain_stub() as stub:
        yield stub


@pytest.fixture
def chain(_sealed):
    """The chain stub of this test: .calls, .sent(), .fail, .overrides."""
    return _sealed


@pytest_asyncio.fixture
async def pool(monkeypatch):
    """A pool against the CI database, set as app.main.db_pool for this test.

    One per test: pytest-asyncio gives every test its own event loop, and an
    asyncpg pool belongs to the loop that made it.
    """
    import app.main as main
    p = await _lab.new_pool()
    monkeypatch.setattr(main, "db_pool", p)
    try:
        yield p
    finally:
        await p.close()


@pytest.fixture
def lab():
    return _lab
