"""POST /music/credential/issue takes null for its five optional fields.

mt_issue_music_credential lists description, genre and ISRC as optional and
sends null when the caller leaves them out. The route answered 422, so nobody
got a credential without filling all three (ops FIX-MUSIK-FELDER-1226, seen on
the live endpoint on 26.12.2026 at 11:31Z).
"""
import pytest
import pytest_asyncio

OPTIONAL = {"genre": "genre", "track_description": "description", "human_name": "humanName",
            "session": "session", "isrc": "isrc"}


def _body(did, **extra):
    return {"agent_did": did, "tool": "suno", "human_oversight": "partial",
            "rights": "CC-BY-4.0", "track_title": "optional fields", **extra}


async def _issue(client, key, body):
    return await client.post("/music/credential/issue", headers={"X-API-Key": key}, json=body)


@pytest_asyncio.fixture
async def agent(credit_test_agent):
    from app.main import db_pool
    did, key = await credit_test_agent()
    yield did, key
    async with db_pool.acquire() as conn:
        await conn.execute("DELETE FROM music_credentials WHERE agent_did = $1", did)


def _values(credential):
    subject = credential["credentialSubject"]
    return {**subject["track"], "humanName": subject["humanName"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("sent", [
    pytest.param(dict.fromkeys(OPTIONAL), id="all-null"),
    pytest.param(dict.fromkeys(("genre", "track_description", "isrc")), id="what-the-tool-sends"),
    pytest.param({}, id="left-out"),
])
async def test_issues_without_the_optional_fields(async_client, agent, sent):
    did, key = agent
    r = await _issue(async_client, key, _body(did, **sent))
    assert r.status_code == 200, r.text
    r = await async_client.get(f"/music/verify/{r.json()['id']}")
    assert r.status_code == 200, r.text
    assert r.json()["valid"] is True
    values = _values(r.json()["credential"])
    assert {values[name] for name in OPTIONAL.values()} == {None}


@pytest.mark.asyncio
async def test_a_value_still_arrives_and_is_still_checked(async_client, agent):
    did, key = agent
    given = {"genre": "ambient", "track_description": "d", "human_name": "n",
             "session": "s", "isrc": "CHXXX2600001"}
    r = await _issue(async_client, key, _body(did, **given))
    assert r.status_code == 200, r.text
    values = _values(r.json())
    assert {field: values[name] for field, name in OPTIONAL.items()} == given

    r = await _issue(async_client, key, _body(did, isrc="x" * 16, genre=7, rights=None))
    assert r.status_code == 422, r.text
    assert {e["loc"][-1] for e in r.json()["detail"]} == {"isrc", "genre", "rights"}
