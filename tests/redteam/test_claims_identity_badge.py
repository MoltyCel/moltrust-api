"""Attack tests for GET /identity/badge/{did} and GET /identity/badge/{did}.svg (claim C015).

Handlers alone, unchanged (tests/redteam/lab.py). The attack fetches a badge,
revokes the DID and fetches again with the ETag of the first answer: the
badge must say revoked, carry no grade, and not be served from the earlier
validation.
"""
import pytest

from tests.redteam import factory, lab


def _app():
    return lab.isolated_app("get_identity_badge_svg", "get_identity_badge")


@pytest.mark.asyncio
async def test_c015_revoked_badge_unverified_without_grade_on_every_request(pool):
    """C015: after revocation the JSON badge is verified:false with revoked{at,reason}, no grade, revalidated; silence: unrevoked withheld DID is verified:true."""
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        await factory.seed_score(conn, did, 95.0)
    async with lab.client(_app()) as c:
        before = await c.get(f"/identity/badge/{did}")
        assert before.status_code == 200
        assert before.json()["verified"] is True and before.json()["grade"] == "A"
        etag = before.headers.get("etag")
        svg_before = await c.get(f"/identity/badge/{did}.svg")
        assert svg_before.status_code == 200
        async with pool.acquire() as conn:
            await conn.execute(
                "UPDATE agents SET revoked_at = now(), revocation_reason = 'redteam fixture' WHERE did = $1", did)
        headers = {"If-None-Match": etag} if etag else {}
        after = await c.get(f"/identity/badge/{did}", headers=headers)
        assert after.status_code == 200          # not a 304 from the earlier validation
        body = after.json()
        assert body["verified"] is False
        assert set(body["revoked"]) >= {"at", "reason"}
        assert body["grade"] not in ("A", "B", "C", "D", "E", "F")
        assert body["trust_score"] is None and body["tier"] == "none"
        svg_headers = {"If-None-Match": svg_before.headers["etag"]} if svg_before.headers.get("etag") else {}
        svg_after = await c.get(f"/identity/badge/{did}.svg", headers=svg_headers)
        assert svg_after.status_code == 200
        assert svg_after.text != svg_before.text
        assert ">A<" not in svg_after.text


@pytest.mark.asyncio
async def test_c015_silence_unrevoked_withheld_badge_is_verified(pool):
    """C015: silence: a registered, unrevoked DID with a withheld score answers 200 verified:true."""
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
    async with lab.client(_app()) as c:
        r = await c.get(f"/identity/badge/{did}")
    assert r.status_code == 200
    body = r.json()
    assert body["verified"] is True and body["withheld"] is True and body["revoked"] is None
