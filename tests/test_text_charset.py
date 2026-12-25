"""Every route that answers with text names its character set (ops FIX-ASVS-10, ASVS V4.1.1).

Until 23.12.2026 the three SVG badges were sent as `image/svg+xml` and nothing
else. Starlette adds `; charset=utf-8` to text/* only, so an XML type has to name
it itself. The badge of a signal provider carries the provider's own name, which
need not be ASCII.

TEXT_ROUTES asks each route of app/ that builds a text response and reads the
header it gets. Which routes those are is read from the source by
scripts/check_text_charset.py, so a new text route without an entry here fails
tests/test_check_text_charset.py::test_every_text_route_is_asked.

Invariant: docs/invariants/c-text-responses-name-charset.yaml. Needs the API rig
in tests/conftest.py (sandbox database).
"""
import xml.etree.ElementTree as ET

import pytest

UNKNOWN = "did:moltrust:0000000000000000"
NAME = "Zürich <Sports> 東京"


@pytest.fixture(autouse=True)
def _no_rate_limit(app_with_lifespan):
    from app.main import limiter
    previous = limiter.enabled
    limiter.enabled = False
    yield
    limiter.enabled = previous


async def _docs(client, monkeypatch, tmp_path, agent):
    return await client.get("/docs")


async def _security_txt(client, monkeypatch, tmp_path, agent):
    import app.main as main
    monkeypatch.setattr(main, "_read_web_root_file", lambda rel: "Contact: mailto:x@example.org\n")
    return await client.get("/.well-known/security.txt")


async def _web_root_txt(client, monkeypatch, tmp_path, agent):
    import app.main as main
    (tmp_path / "probe.txt").write_text("Zürich\n", encoding="utf-8")
    monkeypatch.setattr(main, "_WEB_ROOT_WELL_KNOWN", str(tmp_path))
    return await client.get("/.well-known/probe.txt")


async def _skill_md(client, monkeypatch, tmp_path, agent):
    return await client.get("/.well-known/agent-skills/moltrust-identity/SKILL.md")


async def _signal_badge(client, monkeypatch, tmp_path, agent):
    import app.main as main

    async def provider(conn, provider_id):
        return {"provider_id": provider_id, "agent_did": UNKNOWN, "provider_name": NAME}

    async def track(conn, did):
        return {"accuracy": 0.5, "settled": 20}

    monkeypatch.setattr(main, "get_provider_by_id", provider)
    monkeypatch.setattr(main, "get_track_record", track)
    return await client.get("/sports/signals/badge/sp_00000000.svg")


async def _trust_badge(client, monkeypatch, tmp_path, agent):
    return await client.get(f"/badge/{UNKNOWN}")


async def _identity_badge(client, monkeypatch, tmp_path, agent):
    return await client.get(f"/identity/badge/{UNKNOWN}.svg")


async def _compliance_report(client, monkeypatch, tmp_path, agent):
    did, api_key = await agent(balance=100)
    return await client.get(f"/compliance/report/{did}", headers={"X-API-Key": api_key})


async def _aws_fulfillment(client, monkeypatch, tmp_path, agent):
    from app import aws_marketplace

    def unconfigured(token):
        raise RuntimeError("no credentials")

    monkeypatch.setattr(aws_marketplace, "_resolve_customer", unconfigured)
    return await client.post("/aws/fulfillment", data={"x-amzn-marketplace-token": "t"})


# Route -> (how to ask it, status of an answer that carries the text)
TEXT_ROUTES = {
    "GET /docs": (_docs, 200),
    "GET /.well-known/security.txt": (_security_txt, 200),
    "GET /.well-known/{name}.txt": (_web_root_txt, 200),
    "GET /.well-known/agent-skills/{name}/SKILL.md": (_skill_md, 200),
    "GET /sports/signals/badge/{provider_id}.svg": (_signal_badge, 200),
    "GET /badge/{did:path}": (_trust_badge, 200),
    "GET /identity/badge/{did}.svg": (_identity_badge, 200),
    "GET /compliance/report/{did}": (_compliance_report, 200),
    "POST /aws/fulfillment": (_aws_fulfillment, 503),
}
SVG = sorted(r for r in TEXT_ROUTES if r.endswith(".svg") or r.startswith("GET /badge/"))


def _is_text(content_type):
    base = content_type.split(";")[0].strip().lower()
    return base.startswith("text/") or base.endswith("+xml")


@pytest.mark.parametrize("route", sorted(TEXT_ROUTES))
async def test_a_text_route_names_utf8(route, async_client, monkeypatch, tmp_path,
                                       credit_test_agent):
    ask, status = TEXT_ROUTES[route]
    r = await ask(async_client, monkeypatch, tmp_path, credit_test_agent)
    content_type = r.headers["content-type"]
    assert r.status_code == status, (route, r.status_code, r.text[:200])
    assert _is_text(content_type), (route, content_type)
    assert "charset=utf-8" in content_type.lower().replace(" ", ""), (route, content_type)


async def test_redoc_names_utf8(async_client):
    """FastAPI builds this page itself, no handler in app/ stands for it."""
    r = await async_client.get("/redoc")
    assert r.status_code == 200
    assert r.headers["content-type"].lower() == "text/html; charset=utf-8"


async def test_a_revalidated_badge_names_utf8_and_still_answers_304(async_client):
    path = f"/badge/{UNKNOWN}"
    first = await async_client.get(path)
    assert first.headers["content-type"] == "image/svg+xml; charset=utf-8"
    again = await async_client.get(path, headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304


async def test_the_provider_name_survives_the_declared_charset(async_client, monkeypatch, tmp_path):
    r = await _signal_badge(async_client, monkeypatch, tmp_path, None)
    assert r.headers["content-type"] == "image/svg+xml; charset=utf-8"
    texts = [t.strip() for t in ET.fromstring(r.content).itertext()]
    assert NAME in texts
