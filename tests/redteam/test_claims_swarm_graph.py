"""Attack tests for GET /swarm/graph/{did} (claims C033, C034).

Handler alone, unchanged (tests/redteam/lab.py), for the graph content and
the DID check. The rate limit is a decorator, which the isolated handler does
not carry; that part runs against the full application (app.main.app).
"""
import datetime

import pytest

from tests.redteam import factory, lab

GRADES = {"A", "B", "C", "D", "E", "F"}


async def _endorse(conn, endorser, endorsed, vertical="skill"):
    now = datetime.datetime.now(datetime.timezone.utc)
    await conn.execute(
        "INSERT INTO endorsements (endorser_did, endorsed_did, skill, evidence_hash, evidence_timestamp, "
        "vertical, issued_at, expires_at) VALUES ($1, $2, 'lab', $3, $4, $5, $4, $6)",
        endorser, endorsed, f"sha256:{endorser[-16:]}{endorsed[-16:]}", now, vertical,
        now + datetime.timedelta(days=90))


async def _graph(path):
    app = lab.isolated_app("get_swarm_graph")
    async with lab.client(app) as c:
        return await c.get(path)


@pytest.mark.asyncio
async def test_c033_revoked_node_in_two_hop_graph_marked_without_grade(pool):
    """C033: a revoked endorser at hop 1 and one at hop 2 are marked revoked with no grade; silence: an unrevoked seeded endorser keeps its grade."""
    async with pool.acquire() as conn:
        target = await factory.agent(conn)
        hop1_revoked = await factory.agent(conn)
        hop1_live = await factory.agent(conn)
        hop2_revoked = await factory.agent(conn)
        for d in (hop1_revoked, hop1_live):
            await factory.seed_score(conn, d, 90.0)
            await _endorse(conn, d, target)
        await _endorse(conn, hop2_revoked, hop1_live)
        await conn.execute(
            "UPDATE agents SET revoked_at = now(), revocation_reason = 'redteam fixture' "
            "WHERE did = ANY($1::text[])", [hop1_revoked, hop2_revoked])
    r = await _graph(f"/swarm/graph/{target}")
    assert r.status_code == 200
    nodes = {n["did"]: n for n in r.json()["nodes"]}
    for d in (hop1_revoked, hop2_revoked):
        assert nodes[d].get("revoked"), d
        assert nodes[d]["grade"] not in GRADES and nodes[d]["score"] is None
    assert nodes[hop1_live]["grade"] == "A" and not nodes[hop1_live].get("revoked")


@pytest.mark.asyncio
@pytest.mark.parametrize("junk", ["did:moltrust:not-hex", "did:moltrust:<script>", "did:web:example.com",
                                  "0x" + "ab" * 20, "did:moltrust:" + "a" * 200])
async def test_c034_malformed_did_rejected(pool, junk):
    """C034: malformed DIDs answer 4xx; silence: a valid registered DID returns its graph."""
    r = await _graph(f"/swarm/graph/{junk}")
    assert 400 <= r.status_code < 500
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
    ok = await _graph(f"/swarm/graph/{did}")
    assert ok.status_code == 200 and ok.json()["did"] == did


@pytest.mark.asyncio
async def test_c034_burst_of_valid_requests_meets_429(pool):
    """C034: a burst over 60/minute on the full app meets 429; silence: the first requests below the limit return the graph."""
    import app.main as main
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
    main.limiter.reset()
    try:
        async with lab.client(main.app) as c:
            codes = [(await c.get(f"/swarm/graph/{did}")).status_code for _ in range(62)]
    finally:
        main.limiter.reset()
    assert codes[0] == 200
    assert all(code == 200 for code in codes[:60])
    assert 429 in codes[60:]
