"""ops REGISTRY-MCP (01.12.2026): the initialize answer of /mcp names the same
version as the server card and the MCP Registry.

Until then serverInfo.version was 1.30.0, the version of the mcp library; the card
carried the package version 1.2.7 and the Registry listed 1.3.1. Since 1.4.0 the
package names its version itself.
"""
import pathlib
import re
from importlib.metadata import version

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "mcp_http.py").read_text()


def _pin(text: str) -> str:
    return re.search(r"^moltrust-mcp-server==(\S+)", text, re.M).group(1)


def test_the_server_names_the_version_of_the_package():
    from moltrust_mcp_server.server import mcp
    assert mcp.version == version("moltrust-mcp-server") != version("mcp")


def test_mcp_http_switches_off_auto_registration_before_the_package_import():
    off = SRC.index('os.environ.setdefault("MOLTRUST_NO_AUTO_REGISTER", "1")')
    assert off < SRC.index("from moltrust_mcp_server")


def test_requirements_and_lock_pin_the_same_package_version():
    req = _pin((ROOT / "requirements.txt").read_text())
    lock = _pin((ROOT / "requirements.lock").read_text())
    assert req == lock == "1.4.0"
