"""The API stops within a bounded time, whatever is still open
(ops DEFEKT-NEUSTART-502-1223).

On 2026-12-23 uvicorn waited 38 seconds for one GET /stats/usage before it
stopped.
The first test repeats that with the installed uvicorn: without a limit the
process lives as long as the request. The others use the variable the drop-in in
ops/systemd sets, so a uvicorn that stops reading it turns this red.
"""
from __future__ import annotations

import os
import pathlib
import re
import signal
import socket
import subprocess
import sys
import time

import pytest

pytest.importorskip("uvicorn")

ROOT = pathlib.Path(__file__).resolve().parent.parent
DROPIN = ROOT / "ops" / "systemd" / "moltstack.service.d" / "shutdown-limit.conf"
VARIABLE = "UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN"
REQUEST_S = 6

APP = f'''
import asyncio, os, time

async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        while True:
            kind = (await receive())["type"]
            if kind == "lifespan.shutdown":
                await asyncio.sleep(float(os.environ.get("SLOW_HOOK", "0")))
            await send({{"type": kind + ".complete"}})
            if kind == "lifespan.shutdown":
                return
    print("REQUEST " + scope["path"], flush=True)
    if scope["path"] == "/slow":
        await asyncio.sleep({REQUEST_S})
    if scope["path"] == "/thread":
        await asyncio.to_thread(time.sleep, {REQUEST_S})
    await send({{"type": "http.response.start", "status": 200,
                "headers": [(b"content-length", b"2")]}})
    await send({{"type": "http.response.body", "body": b"ok"}})
'''


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def stop_with_open_request(tmp_path, path: str, limit: str | None,
                           slow_hook: int = 0) -> tuple[float, str]:
    """Seconds from SIGTERM to exit, and the log, with one request to `path`
    sent before the signal on a connection that stays open."""
    (tmp_path / "slowapp.py").write_text(APP)
    port = _free_port()
    env = {k: v for k, v in os.environ.items() if k != VARIABLE}
    env["SLOW_HOOK"] = str(slow_hook)
    if limit is not None:
        env[VARIABLE] = limit
    log = tmp_path / "log"
    with open(log, "w") as out:
        p = subprocess.Popen([sys.executable, "-m", "uvicorn", "slowapp:app",
                              "--host", "127.0.0.1", "--port", str(port)],
                             cwd=tmp_path, env=env, stdout=out, stderr=subprocess.STDOUT)
    try:
        def wait_for(text: str) -> None:
            end = time.monotonic() + 30
            while text not in log.read_text():
                assert p.poll() is None and time.monotonic() < end, log.read_text()
                time.sleep(0.05)

        wait_for("Uvicorn running on")
        with socket.create_connection(("127.0.0.1", port), timeout=30) as conn:
            conn.sendall(f"GET {path} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
            wait_for(f"REQUEST {path}")
            if path == "/idle":
                assert b"200" in conn.recv(1024)
            t0 = time.monotonic()
            p.send_signal(signal.SIGTERM)
            p.wait(timeout=60)
            return time.monotonic() - t0, log.read_text()
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


def test_without_a_limit_the_process_waits_for_the_request(tmp_path):
    took, log = stop_with_open_request(tmp_path, "/slow", None)
    assert "Waiting for connections to close" in log
    assert took > REQUEST_S - 1.5


def test_with_the_limit_an_open_request_is_cancelled(tmp_path):
    took, log = stop_with_open_request(tmp_path, "/slow", "1")
    assert "timeout graceful shutdown exceeded" in log
    assert took < REQUEST_S - 2


def test_an_idle_connection_does_not_hold_the_process(tmp_path):
    """A client that keeps its connection open between requests is not what the
    API waited for: uvicorn closes it at once, with or without a limit."""
    took, log = stop_with_open_request(tmp_path, "/idle", None)
    assert took < 2
    assert "Waiting for connections to close" not in log


def test_a_call_in_a_thread_does_not_hold_the_process(tmp_path):
    """asyncio.to_thread cannot be cancelled; the process ends all the same."""
    took, log = stop_with_open_request(tmp_path, "/thread", "1")
    assert "timeout graceful shutdown exceeded" in log
    assert took < REQUEST_S - 2


def test_the_limit_does_not_cover_the_shutdown_hook(tmp_path):
    """Why the drop-in also sets TimeoutStopSec: the hook in app/main.py closes
    the database pool, and that waits for every connection still in use."""
    took, _ = stop_with_open_request(tmp_path, "/idle", "1", slow_hook=REQUEST_S)
    assert took > REQUEST_S - 1.5


def test_the_drop_in_bounds_both():
    lines = [l.strip() for l in DROPIN.read_text().splitlines() if not l.startswith("#")]
    assert lines[0] == "[Service]"
    limit = int(re.search(rf"^Environment={VARIABLE}=(\d+)$", "\n".join(lines), re.M).group(1))
    stop = int(re.search(r"^TimeoutStopSec=(\d+)$", "\n".join(lines), re.M).group(1))
    from scripts import check_api_restarts as car
    assert 1 <= limit < stop <= car.MAX_SHUTDOWN_S
    # The start takes about four seconds, so the worst case stays below the
    # duration the invariant calls a finding.
    assert (stop + 4) * 1000 < car.MAX_DOWN_MS
