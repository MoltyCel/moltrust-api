"""ops REGISTRY-MCP (01.12.2026): the initialize answer of /mcp names the same
version as the server card and the MCP Registry.

Until then serverInfo.version was 1.30.0, the version of the mcp library,
because FastMCP leaves the low-level server's version unset; the card carried
the package version 1.2.7 and the Registry listed 1.3.1.
"""
import pathlib
import re

from mcp.server.fastmcp import FastMCP

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "mcp_http.py").read_text()


def _pin(text: str) -> str:
    return re.search(r"^moltrust-mcp-server==(\S+)", text, re.M).group(1)


def test_setting_the_low_level_version_reaches_the_initialize_answer():
    m = FastMCP("probe")
    m._mcp_server.version = "9.8.7"
    assert m._mcp_server.create_initialization_options().server_version == "9.8.7"


def test_without_it_the_mcp_library_version_is_reported():
    from importlib.metadata import version
    m = FastMCP("probe")
    assert m._mcp_server.create_initialization_options().server_version == version("mcp")


def test_mcp_http_sets_the_package_version():
    # Read, not imported: importing mcp_http registers every tool.
    assert 'mcp._mcp_server.version = _package_version("moltrust-mcp-server")' in SRC


def test_mcp_http_switches_off_auto_registration_before_the_package_import():
    off = SRC.index('os.environ.setdefault("MOLTRUST_NO_AUTO_REGISTER", "1")')
    assert off < SRC.index("from moltrust_mcp_server")


def test_requirements_and_lock_pin_the_same_package_version():
    req = _pin((ROOT / "requirements.txt").read_text())
    lock = _pin((ROOT / "requirements.lock").read_text())
    assert req == lock == "1.3.1"
