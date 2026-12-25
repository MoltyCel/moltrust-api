"""Guessed paths, literal placeholders, /agent/me and the discovery-404 watch
(ops ADOPT-3-PATHS, adoption analysis 06.12.2026)."""
import json
import pathlib
import re
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient
from starlette.routing import Match

import app.main as main
from app import path_hints as ph
import scripts.discovery_404 as d404

ROOT = pathlib.Path(__file__).resolve().parents[1]
CARD = ROOT / ".well-known" / "agent-card.json"


def _client() -> TestClient:
    # No `with`: the lifespan opens the database pool; these routes do not need it.
    return TestClient(main.app, follow_redirects=False)


def _routes_matching(path: str, method: str = "GET") -> list[str]:
    scope = {"type": "http", "path": path, "method": method, "root_path": ""}
    hits = []
    for r in main.app.router.routes:
        try:
            m, _ = r.matches(scope)
        except Exception:
            continue
        if m != Match.NONE:
            hits.append(getattr(r, "path", repr(r)))
    return hits


class TestRedirects:
    @pytest.mark.parametrize("path", sorted(ph.REDIRECTS))
    def test_each_listed_path_redirects(self, path):
        target, status = ph.REDIRECTS[path]
        r = _client().get(path)
        assert r.status_code == status
        assert r.headers["location"] == target

    @pytest.mark.parametrize("path", sorted(ph.REDIRECTS))
    def test_no_redirect_shadows_a_route(self, path):
        # A key that a real route also serves would hide the route.
        for method in ("GET", "POST", "HEAD"):
            assert _routes_matching(path, method) == [], (path, method)

    def test_post_keeps_its_method(self):
        r = _client().post("/api/mcp", json={"jsonrpc": "2.0", "method": "initialize", "id": 1})
        assert r.status_code == 308 and r.headers["location"] == "/mcp"

    def test_query_string_travels_along(self):
        r = _client().get("/swagger.json?x=1")
        assert r.headers["location"] == "/openapi.json?x=1"

    def test_balance_guesses_lead_to_agent_me(self):
        for p in ("/billing/balance", "/account/credits", "/credits/balance", "/credits"):
            assert ph.REDIRECTS[p] == ("/agent/me", 308)

    def test_targets_exist(self):
        # Every in-app target is a route or a file nginx serves on the API host.
        served_by_nginx = {"/.well-known/agent-card.json", "/.well-known/x402.json",
                           "/llms.txt", "/mcp"}
        for target, _ in ph.REDIRECTS.values():
            if target.startswith("http"):
                continue
            assert target in served_by_nginx or _routes_matching(target, "GET") \
                or _routes_matching(target, "POST"), target


class TestHints:
    @pytest.mark.parametrize("path", sorted(p for p in ph.HINTS if not _routes_matching(p)))
    def test_unrouted_hint_paths_name_the_way(self, path):
        r = _client().get(path)
        assert r.status_code == 404
        body = r.json()
        assert body["correct_path"] == ph.HINTS[path][0]
        assert body["openapi"] == "https://api.moltrust.ch/openapi.json"
        assert body["detail"] == "Not Found"

    def test_get_on_post_routes_keep_the_route_detail(self):
        body = ph.hint_body("/violation/record", "Violation record not found")
        assert body["detail"] == "Violation record not found"
        assert body["correct_path"] == "POST /violation/record"

    def test_unlisted_path_keeps_detail_and_gains_the_reference(self):
        body = _client().get("/no/such/path").json()
        assert body == {"detail": "Not Found", "openapi": ph.OPENAPI_URL,
                        "agent_card": "https://api.moltrust.ch/.well-known/agent-card.json"}

    def test_a_route_404_with_its_own_body_is_untouched(self):
        r = _client().get("/vc/resolve/did:moltrust:vcone")
        assert r.status_code == 404
        assert r.json()["didDocument"] is None
        assert "openapi.json" in r.json()["didResolutionMetadata"]["error"]["detail"]
        assert "openapi" not in r.json()

    def test_head_gets_no_rewritten_body(self):
        assert _client().head("/no/such/path").status_code == 404


class TestPlaceholders:
    @pytest.mark.parametrize("path,seg", [
        ("/api/agent/detail/{address}", "{address}"),
        ("/api/agent/score/:address", ":address"),
        ("/api/market/check/0x…", "0x…"),
        ("/api/market/check/0x...", "0x..."),
        ("/api/trust/<did>", "<did>"),
    ])
    def test_placeholder_answers_404_and_names_it(self, path, seg):
        r = _client().get(path)
        assert r.status_code == 404
        body = r.json()
        assert body["error"] == "placeholder_in_path"
        assert body["placeholder"] == seg
        assert body["openapi"] == ph.OPENAPI_URL

    def test_a_route_that_answers_otherwise_keeps_its_answer(self):
        # tests/test_ipr_status_id_form.py: the IPR route explains a literal
        # {ipr_id} with a 400 and runs no query. The middleware rewrites 404s only.
        assert _routes_matching("/vc/ipr/{ipr_id}/status")
        src = (ROOT / "app" / "main.py").read_text()
        block = src[src.index("async def path_hints_middleware"):]
        block = block[:block.index("# --- Credit Middleware ---")]
        assert block.index("await call_next(request)") < block.index("placeholder_in(")

    def test_route_detail_survives(self):
        assert ph.placeholder_body("/violation/{record_id}", "{record_id}",
                                   "Violation not found")["detail"] == "Violation not found"

    def test_example_uses_the_demo_values(self):
        assert ph.placeholder_body("/identity/erc8004/{address}", "{address}")["example"] == \
            f"/identity/erc8004/{ph.DEMO_ADDRESS}"
        assert ph.placeholder_body("/skill/trust-score/{did}", "{did}")["example"] == \
            f"/skill/trust-score/{ph.DEMO_DID}"

    @pytest.mark.parametrize("path", [
        "/identity/resolve/did:moltrust:d34ed796a4dc4698",
        "/v1/message:send",
        "/a2a/v1/message:send",
        "/wallet/0xd8f5bB747f7459BF3e1cc1aD041E2cA57B946C38",
        "/wallet/0x1",
        "/credits/pricing",
    ])
    def test_real_values_are_no_placeholders(self, path):
        assert ph.placeholder_in(path) is None


class _Conn:
    def __init__(self, did, balance, plan=None, subs=None):
        self.did, self.balance, self.plan = did, balance, plan
        self.subs = subs or []

    async def fetch(self, sql, *a):
        return self.subs if "FROM agent_watch_subscriptions" in sql else []

    async def fetchval(self, sql, *a):
        if "FROM api_keys" in sql:
            return self.did
        if "FROM credit_balances" in sql:
            return self.balance
        return None

    async def fetchrow(self, sql, *a):
        return self.plan if "billing_subscriptions" in sql else None

    async def execute(self, *a):
        return None


class _Pool:
    def __init__(self, conn):
        self.conn = conn

    @asynccontextmanager
    async def acquire(self):
        yield self.conn


class TestAgentMe:
    KEY = "adopt3-test-key"

    def _get(self, monkeypatch, conn, key=KEY):
        monkeypatch.setattr(main, "db_pool", _Pool(conn))
        monkeypatch.setattr(main, "API_KEYS", set(main.API_KEYS) | {self.KEY})
        return _client().get("/agent/me", headers={"X-API-Key": key})

    def test_did_balance_and_subscriptions_in_one_call(self, monkeypatch):
        r = self._get(monkeypatch, _Conn(ph.DEMO_DID, 87))
        assert r.status_code == 200, r.text
        b = r.json()
        assert b["did"] == ph.DEMO_DID
        assert b["balance"] == {"credits": 87, "currency": "CREDITS"}
        assert b["plan"] == {"tier": "free", "active": False}
        # Since ops ADOPT-1-WATCH the feature exists: an agent without
        # subscriptions gets an empty list and the flag true.
        assert b["subscriptions"] == [] and b["subscriptions_available"] is True
        assert "/caep/subscriptions" in b["subscriptions_note"]

    def test_own_subscriptions_are_listed_without_secret(self, monkeypatch):
        import datetime as dt
        row = {"id": "sub_0123456789abcdef", "did": ph.DEMO_DID,
               "webhook_url": "https://agent.example.com/hook", "secret_enc": b"cipher",
               "kinds": ["revocation"], "active": True,
               "created_at": dt.datetime(2026, 12, 6, tzinfo=dt.timezone.utc),
               "delivered_through": 0, "head_attempts": 0, "consecutive_failures": 0,
               "last_delivery_at": None, "last_delivery_status": None,
               "disabled_at": None, "disabled_reason": None}
        b = self._get(monkeypatch, _Conn(ph.DEMO_DID, 1, subs=[row])).json()
        assert [s["id"] for s in b["subscriptions"]] == ["sub_0123456789abcdef"]
        assert b["subscriptions"][0]["delivery"] == "webhook"
        assert "secret" not in json.dumps(b["subscriptions"]).replace("secret_note", "")

    def test_store_failure_is_null_not_empty(self, monkeypatch):
        import asyncpg

        class Broken(_Conn):
            async def fetch(self, sql, *a):
                raise asyncpg.UndefinedTableError("agent_watch_subscriptions")
        b = self._get(monkeypatch, Broken(ph.DEMO_DID, 1)).json()
        assert b["subscriptions"] is None and b["subscriptions_available"] is False
        assert "unavailable" in b["subscriptions_note"]

    def test_a_paid_plan_shows(self, monkeypatch):
        plan = {"tier": "professional", "current_period_end": None, "cancel_at_period_end": False}
        b = self._get(monkeypatch, _Conn(ph.DEMO_DID, 0, plan)).json()
        assert b["plan"]["tier"] == "professional" and b["plan"]["active"] is True

    def test_key_without_agent_is_401(self, monkeypatch):
        r = self._get(monkeypatch, _Conn(None, 0))
        assert r.status_code == 401 and "/identity/register-usage" in r.text

    def test_no_key_is_401_unknown_key_403(self, monkeypatch):
        monkeypatch.setattr(main, "db_pool", None)
        monkeypatch.setattr(main, "_api_keys_loaded", True)
        assert _client().get("/agent/me").status_code == 401
        assert _client().get("/agent/me", headers={"X-API-Key": "nope"}).status_code == 403

    def test_free_and_in_openapi(self):
        from app.credits import get_endpoint_cost
        assert get_endpoint_cost("GET", "/agent/me") == 0
        assert "/agent/me" in main.app.openapi()["paths"]


class TestExamples:
    FAKES = re.compile(r"did:moltrust:(abc123|1234567890abcdef|0{16})\b|0xWALLET|0x…|0x\.\.\.")

    def test_openapi_has_no_fake_examples(self):
        text = json.dumps(main.app.openapi(), ensure_ascii=False)
        assert self.FAKES.findall(text) == []

    def test_agent_card_has_no_fake_examples(self):
        text = CARD.read_text()
        assert self.FAKES.findall(text) == []
        assert ph.DEMO_DID in text and "/agent/me" in text

    def test_the_pattern_finds_what_it_should(self):
        # Negative case first: real values are left alone.
        assert not self.FAKES.search(f"{ph.DEMO_DID} {ph.DEMO_ADDRESS} {ph.REFERRER_DID}")
        assert self.FAKES.search("GET /skill/trust-score/did:moltrust:abc123")
        assert self.FAKES.search("/guard/api/sybil/scan/0xWALLET")

    def test_resolve_miss_offers_a_registered_did(self):
        body = main._resolve_miss_body()
        meta = body["didResolutionMetadata"]["moltrust"]
        assert meta["example_did"] == ph.DEMO_DID and meta["openapi"] == ph.OPENAPI_URL


class TestDiscovery404Watch:
    # request_log 06.11.-05.12.2026, measured 06.12.2026 with scripts/discovery_404.py's
    # definition. RESIDUAL: each day without the paths app/path_hints.py now redirects.
    RESIDUAL = [38, 38, 32, 35, 42, 35, 29, 31, 28, 44, 34, 41, 45, 46, 44, 66, 39, 53, 41,
                109, 37, 40, 37, 38, 53, 37, 51, 49, 51, 54]
    # 30.11.-05.12.2026 as they were, the redirected paths included.
    BEFORE_FIX = [157, 297, 292, 292, 260, 213]

    def test_normal_days_stay_silent(self):
        assert [n for n in self.RESIDUAL if d404.breach(n)] == []

    def test_days_without_working_redirects_report(self):
        assert all(d404.breach(n) for n in self.BEFORE_FIX)

    def test_the_limit_lies_between_the_series(self):
        assert max(self.RESIDUAL) <= d404.LIMIT_PER_DAY < min(self.BEFORE_FIX)

    def test_invariant_output(self):
        assert "DISCOVERY 404 OK" in d404.invariant_lines("2026-12-05", 54)
        assert "DISCOVERY 404 OK" not in d404.invariant_lines("2026-12-05", 213)

    def test_daily_line(self):
        rows = {d404.Q_YESTERDAY: [["2026-12-05", "213"]], d404.Q_FIRST_HOUR: [["13", "23", "9"]]}
        line = d404.daily_line(run=lambda q: rows[q])
        assert "2026-12-05: 213 (limit 120) ABOVE LIMIT" in line
        assert "9 of 23 keyed calls = 39% (13 registrations)" in line

    def test_no_calls_is_not_a_zero_share(self):
        assert "= n/a" in d404.first_hour_text(1, 0, 0)

    def test_the_query_counts_redirected_paths_and_leaves_scanners_out(self):
        q = d404.Q_YESTERDAY
        assert "'/a2a/agent-card.json'" in q and "'/v1/message:send'" not in q
        assert "LIKE '/.well-known/%'" in q
        for cls in ("'self'", "'scanner'", "'bulk'", "'monitor'"):
            assert cls in q
        assert "r.source = 'fastapi'" in q

    def test_invariant_file_runs_the_script(self):
        text = (ROOT / "docs" / "invariants" / "c-discovery-404-agent-clients.yaml").read_text()
        assert "scripts/discovery_404.py --invariant" in text
        assert "DISCOVERY 404 OK" in text and "06.12.2026" in text

    def test_daily_stats_prints_the_line(self):
        sh = (ROOT / "scripts" / "daily_stats.sh").read_text()
        assert "discovery_404.py" in sh and "$DISC404" in sh
