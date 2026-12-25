"""The guard routes in /openapi.json follow MoltGuard while the API keeps running.

ops DEFEKT-OPENAPI-GUARD-CACHE-1224: the copy of the MoltGuard spec was read at
startup and refreshed only by a request to /extendedAgentCard. Nothing here calls
that route, and nothing restarts.
"""
import asyncio
import copy

import pytest

from app import moltguard_discovery, openapi_guard
from tests.test_openapi_guard import BASE, GUARD_SPEC


def _priced(amount):
    spec = copy.deepcopy(GUARD_SPEC)
    spec["paths"]["/api/molcheck/check"]["post"]["x-moltrust-pricing"]["amount"] = amount
    return spec


def _served_price(app):
    op = app.openapi()["paths"]["/guard/api/molcheck/check"]["post"]
    return op["x-payment-info"]["price"]["amount"]


class _Clock:
    """time.time() and asyncio.sleep() on a clock the test moves."""

    def __init__(self, monkeypatch):
        self.now = 1_800_000_000.0
        self._yield = asyncio.sleep
        monkeypatch.setattr(moltguard_discovery.time, "time", lambda: self.now)
        monkeypatch.setattr(moltguard_discovery.asyncio, "sleep", self._sleep)

    async def _sleep(self, seconds):
        end = self.now + seconds
        while self.now < end:
            await self._yield(0)

    async def minutes(self, count):
        for _ in range(count):
            self.now += 60
            for _ in range(10):
                await self._yield(0)


class _App:
    def openapi(self):
        return BASE


@pytest.fixture
def guard(monkeypatch):
    """An app, its clock, and a MoltGuard whose spec (or failure) the test sets."""
    monkeypatch.setattr(moltguard_discovery, "_cache", None)
    monkeypatch.setattr(moltguard_discovery, "_cache_at", 0.0)
    monkeypatch.setattr(moltguard_discovery, "_background_refresh_in_progress", False)
    live = {"spec": _priced("0.01"), "reads": 0}

    async def fetch():
        live["reads"] += 1
        if isinstance(live["spec"], Exception):
            raise live["spec"]
        return live["spec"]

    monkeypatch.setattr(moltguard_discovery, "_fetch_spec", fetch)
    app = _App()
    openapi_guard.install(app)
    return app, _Clock(monkeypatch), live


def test_a_change_in_moltguard_is_served_within_the_hour(guard):
    """The first reader after the hour gets the new price; it does not have to ask twice."""
    app, clock, live = guard

    async def run():
        await moltguard_discovery.warm_cache_on_startup()
        assert _served_price(app) == "0.01"
        live["spec"] = _priced("0.03")
        await clock.minutes(60)
        return _served_price(app)

    assert asyncio.run(run()) == "0.03"


@pytest.mark.parametrize("failure", [None, RuntimeError("not caught by _fetch_spec")])
def test_a_failed_read_keeps_the_old_routes_and_is_repeated(guard, failure):
    app, clock, live = guard

    async def run():
        await moltguard_discovery.warm_cache_on_startup()
        live["spec"] = failure
        await clock.minutes(120)
        during = _served_price(app)
        live["spec"] = _priced("0.03")
        await clock.minutes(10)
        return during, _served_price(app)

    assert asyncio.run(run()) == ("0.01", "0.03")


def test_a_failed_read_at_startup_is_repeated(guard):
    app, clock, live = guard
    live["spec"] = None

    async def run():
        await moltguard_discovery.warm_cache_on_startup()
        live["spec"] = _priced("0.03")
        await clock.minutes(10)
        return moltguard_discovery._cache is live["spec"] and _served_price(app)

    assert asyncio.run(run()) == "0.03"


def test_moltguard_is_read_once_or_twice_an_hour(guard):
    _, clock, live = guard

    async def run():
        await moltguard_discovery.warm_cache_on_startup()
        await clock.minutes(24 * 60)

    asyncio.run(run())
    assert 24 <= live["reads"] <= 50


def test_every_regular_read_is_logged_where_the_journal_sees_it(guard, caplog):
    _, clock, live = guard

    async def run():
        await moltguard_discovery.warm_cache_on_startup()
        await clock.minutes(60)

    with caplog.at_level("INFO"):
        asyncio.run(run())
    lines = [r for r in caplog.records if "cache refreshed (regular)" in r.getMessage()]
    assert len(lines) == live["reads"] - 1 > 0
    assert all(r.name.startswith("moltrust.") for r in lines)


def test_a_new_spec_at_the_address_of_the_old_one_is_merged(monkeypatch):
    """The merged schema was kept by id(); a freed spec leaves its id to a later one."""
    app = _App()
    openapi_guard.install(app)
    monkeypatch.setattr(moltguard_discovery, "_cache", None)
    new = _priced("0.03")
    moltguard_discovery._cache = _priced("0.01")
    assert _served_price(app) == "0.01"
    address = id(moltguard_discovery._cache)
    moltguard_discovery._cache = None
    later = []
    for _ in range(500):
        later.append({**new})  # not dict(new): only the literal takes freed dicts first
        if id(later[-1]) == address:
            break
    moltguard_discovery._cache = later[-1]
    assert _served_price(app) == "0.03"
