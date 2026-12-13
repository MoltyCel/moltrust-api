"""MCP call log (ops ADOPT-7-MEASURE): method and tool per message, never arguments.

No database, no network, no mcp package: the middleware is driven as a plain
ASGI app, the weekly reader on a temp file. Addresses are documentation ranges.
"""
import asyncio
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import mcp_call_log  # noqa: E402
import mcp_calls_week  # noqa: E402

SECRET_ARG = "mt_" + "beef" * 8


def _call(body: bytes, ua=b"claude-code/2.1", ip=b"203.0.113.77", status=200, path=None):
    seen = {}

    async def app(scope, receive, send):
        got = b""
        while True:
            m = await receive()
            got += m.get("body", b"")
            if not m.get("more_body"):
                break
        seen["body"] = got
        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    parts = [body[:7], body[7:]]
    msgs = [{"type": "http.request", "body": parts[0], "more_body": True},
            {"type": "http.request", "body": parts[1], "more_body": False}]

    async def receive():
        return msgs.pop(0)

    sent = []

    async def send(m):
        sent.append(m)

    scope = {"type": "http", "method": "POST", "path": "/mcp",
             "headers": [(b"user-agent", ua), (b"x-real-ip", ip)],
             "client": ("127.0.0.1", 5000)}
    asyncio.run(mcp_call_log.CountCalls(app, path)(scope, receive, send))
    return seen, sent


def _lines(path):
    return [json.loads(x) for x in pathlib.Path(path).read_text().splitlines()]


def test_tool_call_logged_without_arguments(tmp_path):
    log = tmp_path / "mcp_calls.log"
    body = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                       "params": {"name": "mt_trust_score",
                                  "arguments": {"did": "did:moltrust:abc", "api_key": SECRET_ARG}}}).encode()
    seen, sent = _call(body, path=str(log))
    # the app got the body unchanged, the caller got the app's answer
    assert seen["body"] == body
    assert sent[0]["status"] == 200
    rows = _lines(log)
    assert rows == [{"ts": rows[0]["ts"], "method": "tools/call", "tool": "mt_trust_score",
                     "ua": "claude-code/2.1", "net": "203.0.113.0/24", "status": 200}]
    text = log.read_text()
    assert SECRET_ARG not in text and "did:moltrust:abc" not in text and "203.0.113.77" not in text


def test_batch_and_handshake(tmp_path):
    log = tmp_path / "l.log"
    body = json.dumps([{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"clientInfo": {"name": "x"}}},
                       {"jsonrpc": "2.0", "method": "notifications/initialized"},
                       {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]).encode()
    _call(body, path=str(log))
    assert [(r["method"], r["tool"]) for r in _lines(log)] == [
        ("initialize", None), ("notifications/initialized", None), ("tools/list", None)]


def test_free_text_never_reaches_the_file(tmp_path):
    log = tmp_path / "l.log"
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "drop table; " + SECRET_ARG}}).encode()
    _call(body, ua=b"bot 198.51.100.23 me@example.org", path=str(log))
    r = _lines(log)[0]
    assert r["tool"] == "<other>"
    assert r["ua"] == "bot 198.51.100.0/24 <email>"
    assert SECRET_ARG not in log.read_text()


def test_unparsed_and_non_post(tmp_path):
    log = tmp_path / "l.log"
    _call(b"not json at all", path=str(log))
    assert _lines(log)[0]["method"] == "<unparsed>"

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 405, "headers": []})

    async def receive():
        raise AssertionError("GET must not be read")

    async def send(m):
        pass

    asyncio.run(mcp_call_log.CountCalls(app, str(log))(
        {"type": "http", "method": "GET", "headers": []}, receive, send))
    assert len(_lines(log)) == 1


def test_write_failure_does_not_change_the_answer(tmp_path):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode()
    seen, sent = _call(body, path=str(tmp_path / "missing-dir" / "x.log"))
    assert sent[0]["status"] == 200 and seen["body"] == body


def _row(ts, method, tool=None, ua="claude-code/2.1", net="203.0.113.0/24", status=200):
    return json.dumps({"ts": ts, "method": method, "tool": tool, "ua": ua, "net": net, "status": status})


def test_week_separates_calls_handshake_and_monitors(tmp_path):
    log = tmp_path / "mcp_calls.log"
    now = "2026-12-13T10:00:00+00:00"
    lines = [
        _row(now, "tools/call", "mt_trust_score"),
        _row(now, "tools/call", "mt_trust_score"),
        _row(now, "tools/call", "mt_verify", status=401),
        _row(now, "initialize"), _row(now, "ping"), _row(now, "tools/list"),
        # monitor by the deployed UA rule, and our own address
        _row(now, "tools/call", "mt_trust_score", ua="Uptime-Kuma/1.23", net="198.51.100.0/24"),
        _row(now, "tools/call", "mt_trust_score", ua="python-httpx/0.27", net="46.225.175.0/24"),
        # outside the window
        _row("2026-11-01T10:00:00+00:00", "tools/call", "mt_old"),
    ]
    log.write_text("\n".join(lines) + "\n")
    import datetime
    rows = mcp_calls_week.read(7, str(log), now=datetime.datetime(2026, 12, 13, 12, tzinfo=datetime.timezone.utc))
    k = mcp_calls_week.summarise(rows)
    assert k["tool_calls"] == 2
    assert k["tool_calls_not_2xx"] == 1
    assert k["handshake"] == 3
    assert k["monitor_lines"] == 2
    assert {m["group"] for m in k["monitors"]} == {"monitor", "self"}
    assert k["tools"] == [{"tool": "mt_trust_score", "n": 2}]


def test_week_silence_only_handshake_is_zero_calls(tmp_path):
    log = tmp_path / "mcp_calls.log"
    now = "2026-12-13T10:00:00+00:00"
    log.write_text("\n".join(_row(now, m) for m in ("initialize", "ping", "tools/list") * 50) + "\n")
    import datetime
    k = mcp_calls_week.summarise(mcp_calls_week.read(
        7, str(log), now=datetime.datetime(2026, 12, 13, 12, tzinfo=datetime.timezone.utc)))
    assert k["tool_calls"] == 0 and k["handshake"] == 150 and k["monitor_lines"] == 0


def test_week_missing_log_is_no_number(tmp_path):
    k = mcp_calls_week.collect(7, str(tmp_path / "none.log"))
    assert "error" in k and "tool_calls" not in k


def test_rules_follow_the_deployed_sql():
    labels = [r[0] for r in mcp_calls_week.RULES]
    assert labels[:2] == ["self", "monitor"]
    assert mcp_calls_week.classify("46.225.175.0/24", "x", 0) == "self"
    assert mcp_calls_week.classify("127.0.0.0/24", "x", 0) == "self"
    assert mcp_calls_week.classify("203.0.113.0/24", "UptimeRobot/2.0", 0) == "monitor"
    assert mcp_calls_week.classify("203.0.113.0/24", "claude-code/2.1", 0) == "unknown"
    assert mcp_calls_week.classify("203.0.113.0/24", "claude-code/2.1", 10 ** 6) == "bulk"
