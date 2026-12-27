"""ops MCP-V2-1225: /mcp speaks MCP 2026-07-28 and still answers older clients.

Until then the server answered every client in 2025-11-25, and an unknown method
with -32602, the code for wrong parameters. The first test asks the assembled
server, the others show that the check goes red and stays silent.
"""
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import check_mcp_protocol as check  # noqa: E402
from scripts.check_mcp_caller_address import free_port, wait_for_port  # noqa: E402

SERVER = """
import sys
sys.path.insert(0, "services")
import mcp_http
options = {**mcp_http.HTTP_OPTIONS, "port": int(sys.argv[1])}
mcp_http.mcp.run(transport="streamable-http", **options)
"""


def test_the_assembled_server_has_no_finding(capsys):
    port = free_port()
    server = subprocess.Popen([sys.executable, "-c", SERVER, str(port)], cwd=ROOT)
    try:
        wait_for_port(port)
        code = check.main(["x", f"http://127.0.0.1:{port}/mcp"])
    finally:
        server.terminate()
        server.wait(timeout=30)
    out = capsys.readouterr().out
    assert code == 0, out
    assert out.splitlines()[-1] == "0"


def server(**change):
    """Answers like a server without findings, except for what `change` replaces."""
    answers = {
        "discover": {"result": {"supportedVersions": [check.MODERN]}},
        "older": None,
        "tools": {"result": {"tools": [{"name": "a"}]}},
        "unknown": {"error": {"code": -32601}},
        "params": {"error": {"code": -32602}},
        **change,
    }

    def ask(method, params, new):
        if method == "server/discover":
            return answers["discover"]
        if method == "initialize":
            return answers["older"] or {"result": {"protocolVersion": params["protocolVersion"]}}
        if method == "tools/list":
            return answers["tools"] if new else {"result": {"tools": [{"name": "a"}]}}
        return answers["unknown" if method == check.UNKNOWN else "params"]
    return ask


def test_a_server_that_answers_as_it_should_is_no_finding():
    assert check.findings(server()) == []


@pytest.mark.parametrize("what, answer, count", [
    # As mcp 1.30 answered: the version refused, and -32602 for an unknown method.
    ("discover", {"error": {"code": -32600}}, 1),
    ("unknown", {"error": {"code": -32602}}, 2),
    ("older", {"result": {"protocolVersion": "2026-07-28"}}, 2),
    ("tools", {"result": {"tools": []}}, 1),
    ("params", {"error": {"code": -32603}}, 2),
])
def test_each_gap_is_found(what, answer, count):
    found = check.findings(server(**{what: answer}))
    assert len(found) == count and all(f.startswith(f"{what}: ") for f in found), found


def test_an_endpoint_that_cannot_be_read_is_not_green(capsys):
    assert check.main(["x", f"http://127.0.0.1:{free_port()}/mcp"]) == 2
    assert capsys.readouterr().out.strip().splitlines()[-1] != "0"
