"""GET /stats/usage answers at once while its figures are computed
(ops DEFEKT-STATS-USAGE-LATENZ-1223).

On 2026-12-23 the caller who came after the five minutes waited 41 to 48 seconds
for the new count. Here the count hangs until the test lets it go.
"""
import asyncio
import datetime as dt
import json
import time
from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app import public_usage as P
from app import stats_history

AT_ONCE = 1.0


def answer(requests: int) -> dict:
    return {
        "requests_30d": requests, "requests_total": requests, "since": "2026-09-14",
        "window_days": P.WINDOW_DAYS, "internal_filter_from": "2026-11-21",
        "counted_classes": list(P.COUNTED_CLASSES), "excluded": list(P.EXCLUDED),
        "generated_at": "2026-12-20T01:00:00Z", "cache_seconds": P.CACHE_SECONDS,
        "seven_days_ago": stats_history.empty(stats_history.USAGE_FIELDS),
    }


class Count:
    """Stands in for `compute`: hangs until `go` is set, then counts 2, 3, ..."""

    def __init__(self):
        self.go = asyncio.Event()
        self.runs = 0
        self.error = None

    async def __call__(self, conn, today, now):
        self.runs += 1
        n = self.runs + 1
        await self.go.wait()
        if self.error:
            raise self.error
        body = answer(n)
        del body["seven_days_ago"]
        return body


class Conn:
    async def fetchval(self, sql, *args):
        return dt.date(2026, 12, 20) if "CURRENT_DATE" in sql else None


class Pool:
    in_use = 0

    @asynccontextmanager
    async def acquire(self):
        self.in_use += 1
        try:
            yield Conn()
        finally:
            self.in_use -= 1


@pytest.fixture
def pool():
    return Pool()


@pytest.fixture
def count(monkeypatch, tmp_path, pool):
    c = Count()
    monkeypatch.setattr(P, "compute", c)
    monkeypatch.setattr(P, "_pool", lambda: pool)
    monkeypatch.setattr(P, "_cache", {"at": 0.0, "body": None})
    monkeypatch.setattr(P, "_running", None, raising=False)
    monkeypatch.setattr(P, "KEPT", tmp_path / "public_usage.json", raising=False)
    return c


def an_answer_older_than_five_minutes():
    P._cache.update(at=time.monotonic() - P.CACHE_SECONDS - 1, body=answer(1))


@pytest.fixture
def app():
    a = FastAPI()
    a.include_router(P.router)
    return a


def client(app):
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def ask(c, within=AT_ONCE):
    r = await asyncio.wait_for(c.get(P.PATH), within)
    assert r.status_code == 200
    return r.json()["requests_30d"]


async def until(condition):
    for _ in range(200):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("did not happen within two seconds")


async def test_after_five_minutes_the_old_answer_comes_at_once(app, count):
    """The defect: red before the fix, the call hangs as long as the count."""
    an_answer_older_than_five_minutes()
    async with client(app) as c:
        assert await ask(c) == 1
        count.go.set()
        await until(lambda: P._cache["body"]["requests_30d"] == 2)
        assert await ask(c) == 2
    assert count.runs == 1


async def test_a_fresh_answer_starts_no_count(app, count):
    P._cache.update(at=time.monotonic(), body=answer(1))
    async with client(app) as c:
        assert await ask(c) == 1
    await asyncio.sleep(0.05)
    assert count.runs == 0


async def test_many_callers_start_one_count(app, count):
    an_answer_older_than_five_minutes()
    async with client(app) as c:
        assert await asyncio.gather(*(ask(c) for _ in range(20))) == [1] * 20
        assert count.runs == 1


async def test_a_failed_count_keeps_the_old_answer_and_is_tried_again(app, count, caplog):
    an_answer_older_than_five_minutes()
    count.error = RuntimeError("secret detail")
    count.go.set()
    async with client(app) as c:
        assert await ask(c) == 1
        await until(lambda: P._running.done())
        assert "RuntimeError" in caplog.text and "secret detail" not in caplog.text
        count.error = None
        assert await ask(c) == 1
        await until(lambda: P._cache["body"]["requests_30d"] == 3)


async def test_the_start_computes_once_and_an_early_caller_joins_it(app, count):
    async with app.router.lifespan_context(app):
        await until(lambda: count.runs == 1)
        async with client(app) as c:
            early = asyncio.create_task(ask(c))
            await asyncio.sleep(0.05)
            assert not early.done()
            count.go.set()
            assert await early == 2
            assert await ask(c) == 2
    assert count.runs == 1


async def test_after_a_restart_the_last_answer_is_there_at_once(app, count):
    P.KEPT.write_text(json.dumps(answer(1)))
    async with app.router.lifespan_context(app):
        async with client(app) as c:
            assert await ask(c) == 1
            count.go.set()
            await until(lambda: P._cache["body"]["requests_30d"] == 2)
    assert count.runs == 1
    assert json.loads(P.KEPT.read_text())["requests_30d"] == 2


@pytest.mark.parametrize("kept", ["", "[]", "{\"requests_30d\": 1}", "not json"])
async def test_an_unusable_file_is_no_answer(app, count, kept):
    P.KEPT.write_text(kept)
    async with app.router.lifespan_context(app):
        assert P._cache["body"] is None


async def test_the_start_waits_for_a_late_database(app, count, pool, monkeypatch):
    monkeypatch.setattr(P, "POOL_WAIT_SECONDS", 0.01)
    monkeypatch.setattr(P, "_pool", lambda: None)
    async with app.router.lifespan_context(app):
        async with client(app) as c:
            assert (await c.get(P.PATH)).status_code == 503
        assert count.runs == 0
        monkeypatch.setattr(P, "_pool", lambda: pool)
        await until(lambda: count.runs == 1)


async def test_a_stop_ends_the_count_before_the_pool_closes(count, pool):
    """app/main.py closes the pool in its own shutdown handler and waits for every
    connection in use. A count still running there would hold up each restart."""
    in_use_at_close = []
    app = FastAPI()

    @app.on_event("shutdown")
    async def close_pool():
        in_use_at_close.append(pool.in_use)

    app.include_router(P.router)
    async with app.router.lifespan_context(app):
        await until(lambda: pool.in_use == 1)
    assert in_use_at_close == [0]
