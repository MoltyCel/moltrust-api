"""scripts/check_usage_answers_at_once.py: trigger and silence
(ops DEFEKT-STATS-USAGE-LATENZ-1223)."""
import asyncio
import time

import pytest
from fastapi.responses import JSONResponse

from app import public_usage as P
from scripts import check_usage_answers_at_once as C


@pytest.fixture(autouse=True)
def module_put_back(monkeypatch, tmp_path):
    """The check replaces these in its own process; here they are put back."""
    for name in ("_pool", "compute", "_cache", "usage_stats"):
        monkeypatch.setattr(P, name, getattr(P, name))
    monkeypatch.setattr(P, "_running", None)
    monkeypatch.setattr(P, "KEPT", tmp_path / "public_usage.json")
    monkeypatch.setattr(C, "ROUTE_LIMIT_S", 0.5)


async def waiting_route(_request):
    """The route as it was until the fix: whoever comes after the expiry computes."""
    if time.monotonic() - P._cache["at"] >= P.CACHE_SECONDS:
        async with P._pool().acquire() as conn:
            P._cache["body"] = await P.compute(conn, None, None)
    return JSONResponse(P._cache["body"])


def test_silent_on_the_route_as_it_is(capsys):
    assert C.main(live=lambda: 0.3) == 0
    assert capsys.readouterr().out.splitlines() == ["0"]


def test_the_route_before_the_fix_is_found(capsys):
    P.usage_stats = waiting_route
    assert C.main(live=lambda: 0.3) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[-1] == "1" and "until the count is done" in out[0]


def test_a_slow_live_answer_is_found_and_a_busy_one_is_not(capsys):
    async def quick():
        return False
    assert C.main(waits=quick, live=lambda: 41.0) == 1
    assert "41.0 s" in capsys.readouterr().out
    assert C.main(waits=quick, live=lambda: 2.5) == 0


def test_an_unreachable_api_is_not_a_quick_one(capsys):
    async def quick():
        return False

    def down():
        raise C.Unreadable("connection refused")
    assert C.main(waits=quick, live=down) == 2
    assert "UNREADABLE" in capsys.readouterr().out


def test_a_changed_body_counts_as_waiting():
    async def other(_request):
        return JSONResponse({"previous": None})
    P.usage_stats = other
    assert asyncio.run(C.route_waits()) is True
