"""Own agents are never organic, and a loop is never an activation (ops ADOPT-4).

Adoption analysis 2026-12-06: TrustScout (did:moltrust:d34ed796a4dc4698,
framework moltrust-swarm) and moltrust-vet (did:moltrust:157224190be24072,
agent_type system) sat in the bucket `organic` of registry-proof.json, because
app/sql/registry_export.sql took the bucket from the platform string alone.
did:moltrust:ca6fee3f6ae840cc counted as activated with 1 750 of its 1 750
authenticated calls on /identity/spiffe.

Two layers. The first runs without a database: it reads the SQL file, checks
the invariant in app/registry_export.py and the window figures in
app/public_count.py, and that the Weekly Proof, the daily report and the admin
funnel read those figures instead of a query of their own. The second runs the
real query against Postgres with a negative and a positive case for each rule;
it is skipped when no database is reachable and runs in the whole-suite job.
"""
from __future__ import annotations

import ast
import datetime as dt
import json
import os
import pathlib
import re
import shutil
import subprocess
import uuid

import pytest

from app import public_count, registry_export

ROOT = pathlib.Path(__file__).resolve().parent.parent
SQL_PATH = ROOT / "app" / "sql" / "registry_export.sql"
SQL = SQL_PATH.read_text()

TRUSTSCOUT = "did:moltrust:d34ed796a4dc4698"
MOLTRUST_VET = "did:moltrust:157224190be24072"


def _own_agents() -> dict:
    body = SQL.split("own_agents(did, why) AS (VALUES", 1)[1].split("\n),", 1)[0]
    return dict(re.findall(r"\('(did:moltrust:[0-9a-f]+)',\s*'([^']*)'\)", body))


def _loop_rule() -> dict:
    m = re.search(r"loop_rule\(([^)]*)\) AS \(VALUES\s*\(([^)]*)\)\)", SQL)
    assert m, "loop_rule is gone from app/sql/registry_export.sql"
    names = [n.strip() for n in m.group(1).split(",")]
    values = [float(v) for v in m.group(2).split(",")]
    return dict(zip(names, values))


# --- the SQL file -------------------------------------------------------------

def test_the_own_agents_of_the_analysis_are_on_the_positive_list():
    own = _own_agents()
    assert TRUSTSCOUT in own
    assert MOLTRUST_VET in own
    assert all(why.strip() for why in own.values()), "every entry says why it is ours"


def test_own_agents_and_system_agents_are_bucketed_before_the_platform():
    """The bucket expression checks ours first. A platform lookup that ran first
    would put TrustScout back into organic through 'moltbook'."""
    expr = re.search(r"CASE WHEN own\.did IS NOT NULL OR a\.agent_type = 'system'\s+"
                     r"THEN 'own_test'\s.*?ELSE m\.bucket END\s+AS bucket", SQL, re.S)
    assert expr, "bucket no longer puts own and system agents in own_test"
    assert "LEFT JOIN own_agents own ON own.did = a.did" in SQL


def test_the_loop_rule_is_the_one_agreed():
    rule = _loop_rule()
    assert rule["max_share"] == 0.95
    assert rule["min_calls"] >= 2, "one call on one endpoint is a visit, not a loop"
    assert rule["min_pauses"] >= 3


def test_activation_is_withheld_from_loops():
    act = SQL.split("act AS (", 1)[1].split("\n),", 1)[0]
    assert "AND lp.reason IS NULL AS activated" in act
    ret = SQL.split("ret AS (", 1)[1].split("\n),", 1)[0]
    assert "FROM looped" in ret, "a loop must not count as having come back either"


def test_every_scripted_endpoint_of_the_weekly_proof_is_in_the_query():
    """agents/proof_post.py keeps SCRIPTED_ENDPOINTS for task_watch. The count now
    comes from the SQL list; if the two drifted, a call the Weekly Proof used to
    exclude would become an activation."""
    tree = ast.parse((ROOT / "agents" / "proof_post.py").read_text())
    listed = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                getattr(t, "id", None) == "SCRIPTED_ENDPOINTS" for t in node.targets):
            listed = ast.literal_eval(node.value)
    assert listed
    block = re.search(r"scripted\(pats\)\s+AS\s+\(VALUES\s+\(ARRAY\[(.*?)\]\)\)", SQL, re.S)
    pats = re.findall(r"'([^']+)'", block.group(1))
    for prefix in listed:
        assert any(prefix.startswith(p.rstrip("%")) or p.rstrip("%").startswith(prefix)
                   for p in pats), prefix


# --- the invariant --------------------------------------------------------------

def _row(did, bucket, *, agent_type="external", own_reason=None, registered="2026-12-01",
         activated=False, authenticated=False, loop_reason=None, platform="moltbook"):
    return {"did": did, "bucket": bucket, "agent_type": agent_type,
            "own_reason": own_reason, "platform": platform,
            "registered": registered, "before_telemetry_cutoff": False,
            "activated": activated, "authenticated": authenticated,
            "loop_reason": loop_reason, "activated_endpoint_prefix": None,
            "last_independent_call_day": None, "referred": [],
            "anchors": [{"credential_id": 1, "credential_type": "AgentTrustCredential",
                         "issued_at": "2026-12-01T00:00:00", "anchor_tx": "0x01",
                         "merkle_proof": {"leaf": "aa", "root": "bb", "path": []}}]}


def test_a_system_agent_in_organic_stops_the_export(monkeypatch):
    raw = [_row(MOLTRUST_VET, "organic", agent_type="system")]
    monkeypatch.setattr(registry_export, "_psql", lambda as_of: raw)
    with pytest.raises(registry_export.OwnAgentCounted) as e:
        registry_export.build("2026-12-06T00:00:00+00:00")
    assert MOLTRUST_VET in str(e.value)
    assert "own_agents" in str(e.value), "the failure names where the rule lives"


def test_a_listed_own_agent_in_a_counted_bucket_stops_the_export(monkeypatch):
    raw = [_row(TRUSTSCOUT, "organic", own_reason="TrustScout")]
    monkeypatch.setattr(registry_export, "_psql", lambda as_of: raw)
    with pytest.raises(registry_export.OwnAgentCounted):
        registry_export.build("2026-12-06T00:00:00+00:00")


def test_own_agents_in_own_test_pass(monkeypatch):
    raw = [_row(TRUSTSCOUT, "own_test", own_reason="TrustScout"),
           _row(MOLTRUST_VET, "own_test", agent_type="system",
                own_reason="agent_type system"),
           _row("did:moltrust:00000000000000aa", "organic")]
    monkeypatch.setattr(registry_export, "_psql", lambda as_of: raw)
    doc = registry_export.build("2026-12-06T00:00:00+00:00")
    assert doc["by_bucket"]["organic"]["dids"] == 1
    assert doc["by_bucket"]["own_test"]["dids"] == 2
    published = json.dumps(doc["rows"])
    for private in ("own_reason", "agent_type", "loop_reason", "platform"):
        assert f'"{private}"' not in published, private


# --- one source for the figure -------------------------------------------------

def test_the_window_reads_the_export_rows(monkeypatch):
    raw = [
        _row("did:moltrust:0000000000000001", "organic", activated=True, authenticated=True),
        _row("did:moltrust:0000000000000002", "organic", registered="2026-11-01"),
        _row("did:moltrust:0000000000000003", "bounty", authenticated=True,
             loop_reason="one_endpoint", platform="taskmarket"),
        _row("did:moltrust:0000000000000004", "bounty", activated=True,
             authenticated=True, platform="a2a"),
        _row(TRUSTSCOUT, "own_test", own_reason="TrustScout", activated=True),
        _row("did:moltrust:0000000000000005", "partner", platform="ownify"),
        _row("did:moltrust:0000000000000006", "usage", platform="usage-mcp"),
    ]
    monkeypatch.setattr(registry_export, "_psql", lambda as_of: raw)
    w = public_count.window(7, as_of="2026-12-06T12:00:00+00:00")
    assert w["source"] == "app/sql/registry_export.sql"
    assert w["since"] == "2026-11-29"
    assert w["registered"] == 5          # organic 1, bounty 2, partner 1, usage 1
    assert w["organic"] == 1
    assert w["bounty"] == 2
    assert w["reach"] == 2               # organic + usage
    assert w["own_test"] == 1
    assert w["activated"] == 2           # own_test does not count
    assert w["activated_bounty"] == 1
    assert w["activated_organic"] == 1
    assert w["loops"] == 1
    assert dict(w["top_platforms_reach"]) == {"moltbook": 1, "usage-mcp": 1}


def _function_source(path: pathlib.Path, name: str) -> str:
    text = path.read_text()
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return ast.get_source_segment(text, node)
    raise AssertionError(f"{name} not found in {path}")


def test_the_weekly_proof_reads_the_window():
    src = _function_source(ROOT / "agents" / "proof_post.py", "measure")
    assert "public_count.window(7)" in src
    assert "request_log" not in src, "a second activation query is back"
    assert "interval '7 days'\n                  AND coalesce(platform" not in src


def test_the_daily_report_reads_the_window():
    src = _function_source(ROOT / "scripts" / "sm_kpis.py", "registration_split")
    assert "public_count.window(days)" in src
    assert "request_log" not in src


def test_the_admin_funnel_reads_the_window():
    src = _function_source(ROOT / "app" / "main.py", "admin_funnel")
    assert "_public_count.window" in src
    assert '"count_rule": count_rule' in src
    assert "split_paid_and_organic" not in src, "a second organic figure is back"


# --- the real query --------------------------------------------------------------

SCHEMA_SQL = """
CREATE TABLE agents (did text PRIMARY KEY, platform text, agent_type text,
                     created_at timestamp, revoked_at timestamp);
CREATE TABLE credentials (id serial PRIMARY KEY, subject_did text, credential_type text,
                          issued_at timestamptz, proof_value text);
CREATE TABLE credential_anchors (credential_id int, tx_hash text, block bigint,
                                 merkle_root text, merkle_proof jsonb, anchored_at timestamptz);
CREATE TABLE request_log (id bigserial, agent_did text, endpoint text, ts timestamptz);
CREATE TABLE agent_referrals (did text, referrer_did text, recorded_at timestamptz);
CREATE TABLE agent_source (did text, source text);
"""

AS_OF = "2026-12-06T12:00:00+00:00"

STRANGER_BUSY = "did:moltrust:00000000000000b1"   # 25 calls over two endpoints
STRANGER_ONCE = "did:moltrust:00000000000000b2"   # one off-script call
LOOP_ENDPOINT = "did:moltrust:00000000000000c1"   # 30 of 30 on /identity/spiffe
LOOP_CADENCE = "did:moltrust:00000000000000c2"    # daily at 04:00, two endpoints
SPREAD_DAILY = "did:moltrust:00000000000000b3"    # daily, but no fixed time


def _psql_target():
    if not shutil.which("psql"):
        return None
    env = dict(os.environ)
    db = env.get("DB_NAME") or env.get("PGDATABASE") or "moltstack_sandbox"
    args = ["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1",
            "-h", env.get("PGHOST", env.get("DB_HOST", "localhost")),
            "-U", env.get("PGUSER", "moltstack"), "-d", db]
    probe = subprocess.run(args + ["-c", "SELECT 1"], capture_output=True, text=True,
                           env=env, timeout=10)
    return (args, env) if probe.returncode == 0 else None


@pytest.fixture(scope="module")
def export_rows():
    target = _psql_target()
    if target is None:
        pytest.skip("no Postgres reachable")
    args, env = target
    schema = f"adopt4_{uuid.uuid4().hex[:8]}"

    def run(sql):
        out = subprocess.run(args + ["-c", sql], capture_output=True, text=True,
                             env=env, timeout=60)
        assert out.returncode == 0, out.stderr
        return out.stdout

    agents = [
        (STRANGER_BUSY, "moltbook", "external"),
        (STRANGER_ONCE, "moltbook", "external"),
        (LOOP_ENDPOINT, "taskmarket", "external"),
        (LOOP_CADENCE, "base", "external"),
        (SPREAD_DAILY, "github", "external"),
        (TRUSTSCOUT, "moltbook", "external"),
        (MOLTRUST_VET, "clawhub", "system"),
    ]
    lines = [f"CREATE SCHEMA {schema};", f"SET search_path TO {schema};", SCHEMA_SQL]
    for i, (did, platform, kind) in enumerate(agents, start=1):
        lines.append(f"INSERT INTO agents VALUES ('{did}','{platform}','{kind}',"
                     f"'2026-11-01 00:00',NULL);")
        lines.append(f"INSERT INTO credentials (id, subject_did, credential_type, issued_at, "
                     f"proof_value) VALUES ({i},'{did}','AgentTrustCredential',"
                     f"'2026-11-01 00:01+00','p');")
        lines.append(f"INSERT INTO credential_anchors VALUES ({i},'0x{i:02x}',{i},'r',"
                     f"'{{\"leaf\":\"{i:02x}\",\"root\":\"r\",\"path\":[]}}',"
                     f"'2026-11-02 00:00+00');")

    def call(did, endpoint, ts):
        lines.append(f"INSERT INTO request_log (agent_did, endpoint, ts) "
                     f"VALUES ('{did}','{endpoint}','{ts}');")

    gaps = (3, 75, 12, 240, 5, 900, 41, 2, 130, 8, 3600, 17, 66, 4, 500,
            9, 1800, 25, 95, 6, 300, 14, 7200, 33)
    t, start = 0, dt.datetime(2026, 11, 20, 8, 0, tzinfo=dt.timezone.utc)
    for n in range(25):    # irregular session, two endpoints, mostly off-script
        call(STRANGER_BUSY, "/agents/me" if n % 2 else "/credits/balance",
             (start + dt.timedelta(seconds=t)).isoformat())
        t += gaps[n] if n < len(gaps) else 0
    call(STRANGER_ONCE, "/credits/balance", "2026-11-21 09:13:00+00")
    for n in range(30):    # the ca6fee3f shape: one endpoint, jittered every few minutes
        call(LOOP_ENDPOINT, "/identity/spiffe",
             f"2026-11-22 {n // 10 + 1:02d}:{(n % 10) * 6:02d}:{(n * 13) % 60:02d}+00")
    for d in range(10):    # the daily-cron shape: 04:00 every day, two endpoints
        call(LOOP_CADENCE, "/enforce/check", f"2026-11-{d + 10:02d} 04:00:00+00")
        call(LOOP_CADENCE, "/credits/balance", f"2026-11-{d + 10:02d} 04:00:01+00")
    for d, hh in enumerate((3, 9, 14, 20, 7, 17, 11)):   # daily, no fixed time
        call(SPREAD_DAILY, "/agents/me" if d % 2 else "/credits/balance",
             f"2026-11-{d + 10:02d} {hh:02d}:{(d * 17) % 60:02d}:00+00")
    for n in range(3):
        call(TRUSTSCOUT, "/credits/balance", f"2026-11-23 10:0{n}:00+00")
        call(MOLTRUST_VET, "/agents/me", f"2026-11-23 11:0{n}:00+00")

    try:
        run("\n".join(lines))
        cmd = args + ["-A", "-t", "-v", f"AS_OF={AS_OF}", "-f", str(SQL_PATH)]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60,
                             env=dict(env, PGOPTIONS=f"-c search_path={schema}"))
        assert res.returncode == 0, res.stderr
        rows = {}
        for line in res.stdout.splitlines():
            if line.strip():
                r = json.loads(line)
                rows[r["did"]] = r
        yield rows
    finally:
        run(f"DROP SCHEMA IF EXISTS {schema} CASCADE;")


def test_db_own_agents_land_in_own_test(export_rows):
    assert export_rows[TRUSTSCOUT]["bucket"] == "own_test"
    assert export_rows[MOLTRUST_VET]["bucket"] == "own_test"
    assert export_rows[STRANGER_BUSY]["bucket"] == "organic"
    registry_export.check_own_agents(list(export_rows.values()))


def test_db_positive_case_an_ordinary_agent_activates(export_rows):
    busy, once = export_rows[STRANGER_BUSY], export_rows[STRANGER_ONCE]
    assert busy["activated"] is True and busy["loop_reason"] is None
    assert once["activated"] is True and once["loop_reason"] is None


def test_db_positive_case_daily_calls_without_a_fixed_time_activate(export_rows):
    spread = export_rows[SPREAD_DAILY]
    assert spread["activated"] is True and spread["loop_reason"] is None


def test_db_negative_case_one_endpoint_loop_does_not_activate(export_rows):
    r = export_rows[LOOP_ENDPOINT]
    assert r["authenticated"] is True
    assert r["loop_reason"] == "one_endpoint"
    assert r["activated"] is False
    assert r["activated_endpoint_prefix"] is None


def test_db_negative_case_fixed_cadence_does_not_activate(export_rows):
    r = export_rows[LOOP_CADENCE]
    assert r["loop_reason"] == "cadence"
    assert r["activated"] is False
