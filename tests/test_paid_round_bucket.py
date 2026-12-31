"""A registration from a paid round is never organic (ops AGENTS-1000-1221).

2026-12-22: the AGENTS-1000 campaign pays 0.05 USDC per entry and fixes
source=agents1000-1 at registration. The platform is the agent's own choice.
app/sql/registry_export.sql took the bucket from the platform alone, so a paid
agent that sent platform=custom stood in `organic`, and one that came through
/identity/register-usage in `usage`. Both buckets are read as reach.

The first test reads the SQL file. The others run the real query against
Postgres, with a negative case for each rule; they are skipped when no
database is reachable and run in the whole-suite job.
"""
from __future__ import annotations

import json
import re
import subprocess
import uuid

import pytest

from scripts import agents1000_runde, agents_woche, wm3_growth
from tests.test_adopt4_count import AS_OF, SCHEMA_SQL, SQL, SQL_PATH, TRUSTSCOUT, _psql_target

# did, platform, source, expected bucket
CASES = [
    ("did:moltrust:00000000000000d1", "custom", "agents1000-1", "bounty"),
    ("did:moltrust:00000000000000d2", "usage-api", "wm3-bounty-1", "bounty"),
    ("did:moltrust:00000000000000d3", "a2a", "agents1000-1", "bounty"),
    # the weekly rounds (ops AGENTS-LAUFEND-1229)
    ("did:moltrust:00000000000000da", "custom", "agents-w01", "bounty"),
    ("did:moltrust:00000000000000db", "usage-api", "agents-w04", "bounty"),
    ("did:moltrust:00000000000000dc", "custom", "agents-web", "organic"),
    # not from a paid round: the platform decides, as before
    ("did:moltrust:00000000000000d4", "custom", None, "organic"),
    ("did:moltrust:00000000000000d5", "custom", "moltbook", "organic"),
    ("did:moltrust:00000000000000d6", "usage-api", "mcp-server", "usage"),
    # the prefix has to stand at the start of the source
    ("did:moltrust:00000000000000d7", "custom", "not-agents1000-1", "organic"),
    # partners stay aggregated and tests stay ours, whatever source they sent
    ("did:moltrust:00000000000000d8", "ownify", "agents1000-1", "partner"),
    ("did:moltrust:00000000000000d9", "test", "agents1000-1", "own_test"),
    (TRUSTSCOUT, "moltbook", "agents1000-1", "own_test"),
]


def test_the_paid_rounds_are_a_positive_list_that_covers_the_measured_ones():
    assert "paid_rounds(prefix, why) AS (VALUES" in SQL, "no list of paid rounds in the query"
    body = SQL.split("paid_rounds(prefix, why) AS (VALUES", 1)[1].split("\n),", 1)[0]
    listed = dict(re.findall(r"\('([a-z0-9-]+)',\s*'([^']+)'\)", body))
    assert wm3_growth.ROUND_PREFIX in listed
    assert wm3_growth.BOUNTY_PREFIX in listed
    assert any(agents1000_runde.SOURCE.startswith(p) for p in listed)
    for source in agents_woche.ROUNDS:
        assert any(source.startswith(p) for p in listed), source


@pytest.fixture(scope="module")
def buckets():
    target = _psql_target()
    if target is None:
        pytest.skip("no Postgres reachable")
    args, env = target
    schema = f"paidround_{uuid.uuid4().hex[:8]}"

    def run(sql):
        out = subprocess.run(args + ["-c", sql], capture_output=True, text=True,
                             env=env, timeout=60)
        assert out.returncode == 0, out.stderr

    lines = [f"CREATE SCHEMA {schema};", f"SET search_path TO {schema};", SCHEMA_SQL]
    for i, (did, platform, source, _) in enumerate(CASES, start=1):
        lines.append(f"INSERT INTO agents VALUES ('{did}','{platform}','external',"
                     f"'2026-11-01 00:00',NULL);")
        lines.append(f"INSERT INTO credentials (id, subject_did, credential_type, issued_at, "
                     f"proof_value) VALUES ({i},'{did}','AgentTrustCredential',"
                     f"'2026-11-01 00:01+00','p');")
        lines.append(f"INSERT INTO credential_anchors VALUES ({i},'0x{i:02x}',{i},'r',"
                     f"'{{\"leaf\":\"{i:02x}\",\"root\":\"r\",\"path\":[]}}',"
                     f"'2026-11-02 00:00+00');")
        if source:
            lines.append(f"INSERT INTO agent_source VALUES ('{did}','{source}');")
    try:
        run("\n".join(lines))
        res = subprocess.run(args + ["-A", "-t", "-v", f"AS_OF={AS_OF}", "-f", str(SQL_PATH)],
                             capture_output=True, text=True, timeout=60,
                             env=dict(env, PGOPTIONS=f"-c search_path={schema}"))
        assert res.returncode == 0, res.stderr
        rows = [json.loads(line) for line in res.stdout.splitlines() if line.strip()]
        assert len(rows) == len(CASES), "one row per agent, none lost and none doubled"
        yield {r["did"]: r["bucket"] for r in rows}
    finally:
        run(f"DROP SCHEMA IF EXISTS {schema} CASCADE;")


@pytest.mark.parametrize("did,platform,source,expected", CASES)
def test_db_bucket(buckets, did, platform, source, expected):
    assert buckets[did] == expected, f"platform={platform} source={source}"
