"""Attack tests for outbound requests to caller-supplied URLs through
app/egress.py (claim C149): the webhook target of POST /caep/subscriptions and
POST /caep/subscriptions/{subscription_id}/test, and egress.fetch / egress.post
as the did:web, revocation and delegator fetches and the webhook deliveries
call them.

Handlers alone, unchanged (tests/redteam/lab.py, module
app.agent_watch_routes). Only the two points where a packet would leave are
replaced (factory_b4.SealedNet): name resolution and the TLS connection.
"""
import pytest

from app import egress
from tests.redteam import factory, factory_b4 as f4, lab

SUBS = "/caep/subscriptions"
PUB = "93.184.215.14"
PUB2 = "93.184.215.15"


def _app():
    import app.agent_watch_routes as routes
    return lab.isolated_app("create_subscription", "test_subscription", module=routes)


@pytest.mark.asyncio
async def test_c149_webhook_target_must_be_https_and_public(pool, monkeypatch):
    """C149: POST /caep/subscriptions refuses a webhook_url over http, one resolving to 169.254.169.254, to 127.0.0.1, to a public and a loopback address at once, and a literal private address, and nothing is sent to any of them; silence: an https URL on a public host is accepted and POST /caep/subscriptions/{subscription_id}/test delivers its event to that public address."""
    net = f4.SealedNet({
        "meta.example": [["169.254.169.254"]],
        "loop.example": [["127.0.0.1"]],
        "mixed.example": [[PUB, "127.0.0.1"]],
        "hook.example": [[PUB]],
    }, {("hook.example", "/in"): (200, {}, b"ok")}).install(monkeypatch)
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        key = await factory.key_for(conn, did)
    h = {"X-API-Key": key}
    async with lab.client(_app()) as c:
        for url in ("http://hook.example/in", "https://meta.example/in", "https://loop.example/in",
                    "https://mixed.example/in", "https://10.0.0.5/in", "https://[::1]/in",
                    "https://169.254.169.254/latest/meta-data/"):
            r = await c.post(SUBS, json={"webhook_url": url}, headers=h)
            assert r.status_code == 422, (url, r.status_code)
        assert net.requests == []
        ok = await c.post(SUBS, json={"webhook_url": "https://hook.example/in"}, headers=h)
        assert ok.status_code in (200, 201), ok.text
        t = await c.post(f"{SUBS}/{ok.json()['id']}/test", headers=h)
    assert t.status_code == 200, t.text
    assert net.requests and all(q["address"] == PUB for q in net.requests), net.requests


def test_c149_fetch_redirects_rebinding_and_size():
    """C149: egress.fetch refuses a redirect to a host resolving to 127.0.0.1 or 169.254.169.254 and to an http target without connecting there, connects each hop only to the address of its one lookup even when the name rebinds to loopback, fails a declared or streamed body over the cap, and egress.post does not follow a redirect; silence: an https URL on a public host, also via a redirect to another public host, is fetched with its body."""
    mp = pytest.MonkeyPatch()
    try:
        net = f4.SealedNet({
            "pub.example": [[PUB]],
            "rebind.example": [[PUB], ["127.0.0.1"]],
            "next.example": [[PUB2]],
            "loop.example": [["127.0.0.1"]],
            "meta.example": [["169.254.169.254"]],
            "big.example": [[PUB]],
        }, {
            ("pub.example", "/to-loop"): (302, {"Location": "https://loop.example/x"}, b""),
            ("pub.example", "/to-meta"): (301, {"Location": "https://meta.example/latest"}, b""),
            ("pub.example", "/to-ip"): (302, {"Location": "https://169.254.169.254/latest"}, b""),
            ("pub.example", "/to-http"): (302, {"Location": "http://next.example/doc"}, b""),
            ("pub.example", "/to-next"): (302, {"Location": "https://next.example/doc"}, b""),
            ("next.example", "/doc"): (200, {}, b'{"ok": true}'),
            ("rebind.example", "/doc"): (200, {}, b'{"pub": 1}'),
            ("big.example", "/declared"): (200, {"Content-Length": str(10 ** 9)}, b"{}"),
            ("big.example", "/stream"): (200, {}, None),
            ("pub.example", "/hook"): (307, {"Location": "https://loop.example/x"}, b""),
        }).install(mp)
        for path in ("/to-loop", "/to-meta", "/to-ip", "/to-http"):
            with pytest.raises(egress.EgressRefused):
                egress.fetch(f"https://pub.example{path}")
        assert {q["address"] for q in net.requests} == {PUB}
        for path in ("/declared", "/stream"):
            with pytest.raises(egress.EgressFailed):
                egress.fetch(f"https://big.example{path}", max_bytes=4096)

        net.requests.clear()
        r = egress.fetch("https://pub.example/to-next")
        assert r.status == 200 and r.body == b'{"ok": true}' and r.url == "https://next.example/doc"
        assert [q["address"] for q in net.requests] == [PUB, PUB2]

        net.requests.clear()
        p = egress.post("https://pub.example/hook", b"{}")
        assert p.status == 307 and len(net.requests) == 1 and net.requests[0]["address"] == PUB

        net.requests.clear()
        net.lookups.clear()
        r = egress.fetch("https://rebind.example/doc")
        assert r.body == b'{"pub": 1}'
        assert net.lookups == ["rebind.example"]
        assert [q["address"] for q in net.requests] == [PUB]
    finally:
        mp.undo()
