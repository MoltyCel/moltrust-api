"""/.well-known/<name>.txt serves any .txt file directly in the web-root
.well-known directory, byte for byte (WK-CLAIM-1209)."""
import asyncio
from unittest import mock

import pytest
from starlette.routing import Match

import app.main as main

PATH = "/.well-known/{name}.txt"


def _call(tmp_path, name):
    with mock.patch.object(main, "_WEB_ROOT_WELL_KNOWN", str(tmp_path)):
        return asyncio.run(main.well_known_web_root_txt(name))


def _first_route(path, method="GET"):
    scope = {"type": "http", "path": path, "method": method}
    for r in main.app.router.routes:
        m, _ = r.matches(scope)
        if m == Match.FULL:
            return r
    return None


def test_route_registered_for_get_and_head():
    r = next(r for r in main.app.routes if getattr(r, "path", None) == PATH)
    assert {"GET", "HEAD"} <= r.methods


def test_body_is_byte_identical(tmp_path):
    raw = b"vLaSDnWdIa1HwIFg2nRzOyFBiKRIOzbl4jNeq89huyE\n"
    (tmp_path / "treatyagents-claim.txt").write_bytes(raw)
    resp = _call(tmp_path, "treatyagents-claim")
    assert resp.status_code == 200
    assert resp.body == raw
    assert resp.headers["content-type"].startswith("text/plain")


@pytest.mark.parametrize("name", ["absent", ".hidden", "..", "a b", ""])
def test_missing_or_bad_name_is_404(tmp_path, name):
    with pytest.raises(main.HTTPException) as e:
        _call(tmp_path, name)
    assert e.value.status_code == 404


def test_symlink_out_of_directory_is_404(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret\n")
    wk = tmp_path / "wk"
    wk.mkdir()
    (wk / "link.txt").symlink_to(outside)
    with pytest.raises(main.HTTPException) as e:
        _call(wk, "link")
    assert e.value.status_code == 404


def test_named_routes_keep_their_handlers():
    assert _first_route("/.well-known/security.txt").endpoint is main.well_known_security_txt
    assert _first_route("/.well-known/treatyagents-claim.txt").endpoint is main.well_known_web_root_txt
    assert _first_route("/.well-known/agent-registration.json").endpoint is not main.well_known_web_root_txt
