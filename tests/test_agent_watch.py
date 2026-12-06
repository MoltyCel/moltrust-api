"""Change subscriptions on the key's own DID (ops ADOPT-1-WATCH).

No database, no FastAPI: the watcher logic with an in-memory store, the
delivery state machine, the signature, and the SSRF rules of the webhook path.
Each threshold carries its trigger and its silence test (CLAUDE.md, "Eine
Schwelle braucht eine Schweigeprobe").
"""
import asyncio
import datetime as dt
import json
import os
import socket
from contextlib import asynccontextmanager

import pytest

os.environ.setdefault("NONCE_SECRET", "unit-test-nonce-secret")

from app import agent_watch as aw  # noqa: E402
from app import egress  # noqa: E402

DID = "did:moltrust:11046280c72b421f"
T0 = dt.datetime(2026, 12, 6, 12, 0, tzinfo=dt.timezone.utc)


def run(coro):
    return asyncio.run(coro)


# ── fakes ──────────────────────────────────────────────────────────────────

class World:
    """What the sources say about DID: agent row, credentials, score."""

    def __init__(self):
        self.agent = {"revoked_at": None, "revocation_reason": None}
        self.creds = [{"id": 7, "credential_type": "AgentTrustCredential",
                       "expires_at": dt.datetime(2027, 6, 1), "revoked": False}]
        self.score = 42.0
        self.fail = None  # an exception instance to raise from every read

    async def fetchrow(self, sql, *a):
        if self.fail:
            raise self.fail
        return self.agent

    async def fetch(self, sql, *a):
        if self.fail:
            raise self.fail
        return self.creds

    async def score_fn(self, did, conn):
        if self.fail:
            raise self.fail
        return {"score": self.score, "withheld": self.score is None}


def grade(score):
    return "N/A" if score is None else ("B" if score >= 40 else "C")


class MemoryStore:
    def __init__(self, subs):
        self.subs = subs
        self.state_rows = {}
        self.changes = []

    async def watched_dids(self):
        return sorted({s["did"] for s in self.subs if s["active"]})

    async def state(self, did):
        return {k[1:]: v for k, v in self.state_rows.items() if k[0] == did}

    async def replace_state(self, did, values, now):
        self.state_rows = {k: v for k, v in self.state_rows.items() if k[0] != did}
        for (kind, subject), v in values.items():
            self.state_rows[(did, kind, subject)] = v

    async def record(self, did, changes, now):
        for kind, subject, old, new in changes:
            self.changes.append({"id": len(self.changes) + 1, "did": did, "kind": kind,
                                 "subject": subject, "old_value": old, "new_value": new,
                                 "observed_at": now})
            if new is None:
                self.state_rows.pop((did, kind, subject), None)
            else:
                self.state_rows[(did, kind, subject)] = new

    async def touch(self, did, now):
        pass

    async def webhook_subscriptions(self):
        return [dict(s) for s in self.subs if s["active"] and s["webhook_url"]]

    async def pending(self, sub, limit):
        return [c for c in self.changes if c["did"] == sub["did"]
                and c["id"] > sub["delivered_through"] and c["kind"] in sub["kinds"]][:limit]

    async def save_delivery(self, sub_id, st):
        for s in self.subs:
            if s["id"] == sub_id:
                s.update({k: v for k, v in st.items() if k != "advance"})

    async def prune(self, now):
        pass


class Pool:
    def __init__(self, conn):
        self.conn = conn

    @asynccontextmanager
    async def acquire(self):
        yield self.conn


SECRET = "whsec_unit"


def sub(**kw):
    s = {"id": "sub_1", "did": DID, "webhook_url": "https://hooks.example.org/in",
         "secret_enc": aw.encrypt_secret(SECRET), "kinds": list(aw.KINDS), "active": True,
         "delivered_through": 0, "head_attempts": 0, "consecutive_failures": 0,
         "disabled_at": None, "disabled_reason": None,
         "last_delivery_at": None, "last_delivery_status": None}
    s.update(kw)
    return s


class Receiver:
    """Stands in for egress.post; records what was sent."""

    def __init__(self, status=200):
        self.status = status
        self.calls = []

    def __call__(self, url, body, headers):
        self.calls.append((url, body, headers))
        if isinstance(self.status, Exception):
            raise self.status
        return egress.Response(status=self.status, body=b"", url=url)


def watcher(world, store, receiver, tmp_path, now=T0):
    return run(aw.run_once(Pool(world), now, store_factory=lambda conn: store,
                           score_fn=world.score_fn, grade_fn=grade, post_fn=receiver,
                           heartbeat=tmp_path / "hb.json"))


# ── signature and secret ───────────────────────────────────────────────────

class TestSignature:
    def test_roundtrip_and_tamper(self):
        body = b'{"a":1}'
        h = aw.sign("s3cret", body, 1_765_000_000)
        assert aw.verify_signature("s3cret", body, h, 1_765_000_010)
        assert not aw.verify_signature("s3cret", b'{"a":2}', h, 1_765_000_010)
        assert not aw.verify_signature("other", body, h, 1_765_000_010)

    def test_old_timestamp_is_refused(self):
        h = aw.sign("s3cret", b"x", 1_765_000_000)
        assert not aw.verify_signature("s3cret", b"x", h, 1_765_000_000 + 301)
        assert aw.verify_signature("s3cret", b"x", h, 1_765_000_000 + 300)

    def test_garbage_header(self):
        assert not aw.verify_signature("s", b"x", "nonsense", 0)

    def test_secret_at_rest_is_not_clear(self):
        s = aw.new_secret()
        blob = aw.encrypt_secret(s)
        assert s.encode() not in blob and aw.decrypt_secret(blob) == s


# ── diff: trigger and silence ──────────────────────────────────────────────

def snap(score=42.0, grade_="B", revoked=False, creds=None):
    v = {("trust_score", ""): {"score": score, "grade": grade_, "withheld": score is None},
         ("revocation", ""): {"revoked": revoked, "at": None, "reason": None}}
    for cid, status in (creds or {"7": "valid"}).items():
        v[("credential", cid)] = {"type": "AgentTrustCredential", "status": status,
                                  "expires_at": "2027-06-01T00:00:00"}
    return v


class TestDiff:
    def test_identical_is_silent(self):
        assert aw.diff(snap(), snap()) == []

    def test_score_drift_below_step_is_silent(self):
        assert aw.diff(snap(42.0), snap(42.99)) == []

    def test_score_step_triggers(self):
        (c,) = aw.diff(snap(42.0), snap(43.0))
        assert c[0] == "trust_score" and c[2]["score"] == 42.0 and c[3]["score"] == 43.0

    def test_withheld_and_grade_trigger(self):
        assert aw.diff(snap(None, "N/A"), snap(30.0, "C"))
        assert aw.diff(snap(39.9, "C"), snap(40.1, "B"))

    def test_revocation_triggers(self):
        (c,) = aw.diff(snap(), snap(revoked=True))
        assert c[0] == "revocation" and c[2]["revoked"] is False and c[3]["revoked"] is True

    def test_credential_added_revoked_removed(self):
        changes = aw.diff(snap(creds={"7": "valid", "8": "valid"}),
                          snap(creds={"7": "revoked", "9": "valid"}))
        got = {(k, s): (o and o["status"], n and n["status"]) for k, s, o, n in changes}
        assert got == {("credential", "7"): ("valid", "revoked"),
                       ("credential", "8"): ("valid", None),
                       ("credential", "9"): (None, "valid")}


# ── observe: the sources ───────────────────────────────────────────────────

class TestObserve:
    def test_values(self):
        w = World()
        v = run(aw.observe(w, DID, T0, score_fn=w.score_fn, grade_fn=grade))
        assert v[("trust_score", "")] == {"score": 42.0, "grade": "B", "withheld": False}
        assert v[("revocation", "")]["revoked"] is False
        assert v[("credential", "7")]["status"] == "valid"

    def test_expired_and_revoked_credentials(self):
        w = World()
        w.creds = [{"id": 1, "credential_type": "X", "expires_at": dt.datetime(2026, 1, 1),
                    "revoked": False},
                   {"id": 2, "credential_type": "X", "expires_at": dt.datetime(2027, 1, 1),
                    "revoked": True}]
        v = run(aw.observe(w, DID, T0, score_fn=w.score_fn, grade_fn=grade))
        assert v[("credential", "1")]["status"] == "expired"
        assert v[("credential", "2")]["status"] == "revoked"

    def test_revoked_did_reads_like_the_public_route(self):
        w = World()
        w.agent = {"revoked_at": dt.datetime(2026, 12, 6), "revocation_reason": "test"}
        v = run(aw.observe(w, DID, T0, score_fn=w.score_fn, grade_fn=grade))
        assert v[("trust_score", "")] == {"score": 0.0, "grade": "REVOKED", "withheld": False}
        assert v[("revocation", "")] == {"revoked": True, "at": "2026-12-06T00:00:00",
                                        "reason": "test"}

    def test_unknown_did_is_unavailable_not_unrevoked(self):
        w = World()
        w.agent = None
        with pytest.raises(aw.SourceUnavailable):
            run(aw.observe(w, DID, T0, score_fn=w.score_fn, grade_fn=grade))

    def test_read_error_is_unavailable(self):
        w = World()
        w.fail = ConnectionError("db gone")
        with pytest.raises(aw.SourceUnavailable):
            run(aw.observe(w, DID, T0, score_fn=w.score_fn, grade_fn=grade))


# ── delivery state machine ─────────────────────────────────────────────────

FAIL = aw.Attempt(False, "500")
OK = aw.Attempt(True, "200")


class TestNextState:
    def test_three_retries_then_give_up(self):
        s = sub()
        for i in range(aw.MAX_RETRIES):
            s.update(aw.next_state(s, 5, FAIL, T0))
            assert s["advance"] is False and s["delivered_through"] == 0, i
        s.update(aw.next_state(s, 5, FAIL, T0))  # 1 + MAX_RETRIES attempts used
        assert s["advance"] is True and s["delivered_through"] == 5
        assert s["consecutive_failures"] == 1 and s["active"] is True

    def test_success_after_retries_resets(self):
        s = sub(head_attempts=aw.MAX_RETRIES, consecutive_failures=2)
        s.update(aw.next_state(s, 5, OK, T0))
        assert s["delivered_through"] == 5 and s["head_attempts"] == 0
        assert s["consecutive_failures"] == 0 and s["active"] is True

    def _give_up(self, s, change_id):
        for _ in range(1 + aw.MAX_RETRIES):
            s.update(aw.next_state(s, change_id, FAIL, T0))

    def test_disabled_after_three_changes_given_up(self):
        s = sub()
        for cid in (1, 2, 3):
            self._give_up(s, cid)
        assert s["active"] is False and "3 changes in a row" in s["disabled_reason"]

    def test_two_given_up_stays_active(self):
        # silence: two dead changes, then a good one, never disables
        s = sub()
        self._give_up(s, 1)
        self._give_up(s, 2)
        assert s["active"] is True
        s.update(aw.next_state(s, 3, OK, T0))
        self._give_up(s, 4)
        self._give_up(s, 5)
        assert s["active"] is True and s["consecutive_failures"] == 2


# ── whole runs ─────────────────────────────────────────────────────────────

class TestRun:
    def test_first_run_is_baseline_not_change(self, tmp_path):
        w, store, rx = World(), MemoryStore([sub()]), Receiver()
        r = watcher(w, store, rx, tmp_path)
        assert r.status == "ok" and r.baselines == 1 and r.changes == 0 and rx.calls == []

    def test_trigger_revocation_is_delivered_signed(self, tmp_path):
        w, store, rx = World(), MemoryStore([sub()]), Receiver()
        watcher(w, store, rx, tmp_path)
        w.agent = {"revoked_at": dt.datetime(2026, 12, 6, 12, 5), "revocation_reason": "probe"}
        r = watcher(w, store, rx, tmp_path, T0 + dt.timedelta(minutes=10))
        # revocation, and the score drops to 0.0 / REVOKED
        assert r.changes == 2 and r.delivered == 2 and len(rx.calls) == 2
        url, body, headers = rx.calls[0]
        assert url == "https://hooks.example.org/in"
        now = int((T0 + dt.timedelta(minutes=10)).timestamp())
        assert aw.verify_signature(SECRET, body, headers[aw.SIGNATURE_HEADER], now)
        doc = json.loads(body)
        assert doc["type"] == aw.EVENT_TYPE and doc["did"] == DID
        assert {"old", "new", "observed_at", "kind", "change_id"} <= set(doc)
        kinds = {json.loads(b)["kind"] for _, b, _ in rx.calls}
        assert kinds == {"revocation", "trust_score"}
        assert store.subs[0]["delivered_through"] == 2

    def test_silence_nothing_changed_nothing_sent(self, tmp_path):
        w, store, rx = World(), MemoryStore([sub()]), Receiver()
        watcher(w, store, rx, tmp_path)
        w.score = 42.4  # drift below the step
        for i in range(1, 4):
            r = watcher(w, store, rx, tmp_path, T0 + dt.timedelta(minutes=10 * i))
            assert r.status == "ok" and r.changes == 0
        assert rx.calls == [] and store.changes == []

    def test_kind_filter(self, tmp_path):
        w, store, rx = World(), MemoryStore([sub(kinds=["credential"])]), Receiver()
        watcher(w, store, rx, tmp_path)
        w.agent = {"revoked_at": dt.datetime(2026, 12, 6), "revocation_reason": "x"}
        watcher(w, store, rx, tmp_path, T0 + dt.timedelta(minutes=10))
        assert rx.calls == [] and len(store.changes) == 2  # recorded, not for this sub

    def test_source_down_reports_nothing_and_keeps_subscription(self, tmp_path):
        w, store, rx = World(), MemoryStore([sub()]), Receiver()
        watcher(w, store, rx, tmp_path)
        before = dict(store.state_rows)
        w.fail = OSError("connection reset")
        r = watcher(w, store, rx, tmp_path, T0 + dt.timedelta(minutes=10))
        assert r.status == "degraded" and r.changes == 0 and rx.calls == []
        assert store.state_rows == before and store.subs[0]["active"] is True
        hb = json.loads((tmp_path / "hb.json").read_text())
        assert hb["status"] == "degraded" and "source unavailable for 1 DIDs" in hb["detail"]
        # and when it comes back with the same values: still no change
        w.fail = None
        r = watcher(w, store, rx, tmp_path, T0 + dt.timedelta(minutes=20))
        assert r.status == "ok" and r.changes == 0

    def test_no_pool_is_error_not_silence(self, tmp_path):
        r = run(aw.run_once(None, T0, heartbeat=tmp_path / "hb.json"))
        hb = json.loads((tmp_path / "hb.json").read_text())
        assert r.status == "error" and hb["status"] == "error" and "not ready" in hb["detail"]

    def test_dead_receiver_is_retried_then_disabled_never_deleted(self, tmp_path):
        w, store, rx = World(), MemoryStore([sub()]), Receiver(status=503)
        watcher(w, store, rx, tmp_path)
        t = T0
        for n in range(aw.DISABLE_AFTER):
            w.score = 50.0 + 10 * n  # one new score change per round
            for _ in range(1 + aw.MAX_RETRIES):
                t += dt.timedelta(minutes=10)
                watcher(w, store, rx, tmp_path, t)
        s = store.subs[0]
        assert len(rx.calls) == aw.DISABLE_AFTER * (1 + aw.MAX_RETRIES)
        assert s["active"] is False and s["disabled_reason"]
        assert len(store.subs) == 1  # disabled, still there
        # once disabled, nothing more is sent
        w.score = 99.0
        watcher(w, store, rx, tmp_path, t + dt.timedelta(minutes=10))
        assert len(rx.calls) == aw.DISABLE_AFTER * (1 + aw.MAX_RETRIES)

    def test_poll_only_subscription_sends_nothing(self, tmp_path):
        w = World()
        store, rx = MemoryStore([sub(webhook_url=None, secret_enc=None)]), Receiver()
        watcher(w, store, rx, tmp_path)
        w.score = 60.0
        r = watcher(w, store, rx, tmp_path, T0 + dt.timedelta(minutes=10))
        assert r.changes == 1 and rx.calls == []

    def test_unreadable_secret_is_a_failed_attempt(self, tmp_path):
        w, store, rx = World(), MemoryStore([sub(secret_enc=b"not-fernet")]), Receiver()
        watcher(w, store, rx, tmp_path)
        w.score = 60.0
        r = watcher(w, store, rx, tmp_path, T0 + dt.timedelta(minutes=10))
        assert rx.calls == [] and r.failed_attempts == 1
        assert store.subs[0]["last_delivery_status"] == "secret unreadable"


# ── SSRF ───────────────────────────────────────────────────────────────────

class TestSSRF:
    @pytest.mark.parametrize("url", [
        "http://hooks.example.org/in",
        "https://127.0.0.1/hook",
        "https://10.0.0.5/hook",
        "https://192.168.1.10/hook",
        "https://169.254.169.254/latest/meta-data/",
        "https://[::1]/hook",
        "https://[fe80::1]/hook",
        "https://localhost/hook",
        "https://user:pw@hooks.example.org/in",
    ])
    def test_refused(self, url):
        with pytest.raises(egress.EgressRefused):
            egress.check_url(url)

    def test_name_resolving_to_private_is_refused(self, monkeypatch):
        monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 443))])
        with pytest.raises(egress.EgressRefused):
            egress.check_url("https://rebind.example.org/hook")

    def test_public_name_passes(self, monkeypatch):
        monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))])
        assert egress.check_url("https://hooks.example.org/in")[3] == ["93.184.216.34"]

    def test_delivery_rechecks_dns_and_never_connects(self, monkeypatch, tmp_path):
        # Accepted at creation, rebound to loopback by delivery time.
        monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))])
        connected = []
        monkeypatch.setattr(egress, "_CONNECTION", lambda *a, **k: connected.append(a))
        w, store = World(), MemoryStore([sub()])
        watcher(w, store, None, tmp_path)
        w.score = 60.0
        r = watcher(w, store, None, tmp_path, T0 + dt.timedelta(minutes=10))
        assert r.failed_attempts == 1 and connected == []
        assert store.subs[0]["last_delivery_status"].startswith("refused")

    def test_post_does_not_follow_redirects_and_pins_address(self, monkeypatch):
        monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))])
        seen = {}

        class Conn:
            def __init__(self, host, address, port, *, timeout, context):
                seen.update(host=host, address=address, timeout=timeout)

            def request(self, method, path, body=None, headers=None):
                seen.update(method=method, body=body, headers=headers)

            def getresponse(self):
                class R:
                    status = 302

                    def getheaders(self):
                        return [("Location", "https://127.0.0.1/")]

                    def read(self, n):
                        return b""
                return R()

            def close(self):
                pass
        monkeypatch.setattr(egress, "_CONNECTION", Conn)
        resp = egress.post("https://hooks.example.org/in", b"{}", timeout=aw.DELIVERY_TIMEOUT_S)
        assert resp.status == 302  # returned, not followed: a failed delivery
        assert seen["address"] == "93.184.216.34" and seen["method"] == "POST"
        assert 0 < seen["timeout"] <= aw.DELIVERY_TIMEOUT_S


# ── criterion 6: returning keys in the daily stats ─────────────────────────

class TestReturningKeys:
    def test_own_definitions_come_from_the_export_query(self):
        import scripts.returning_keys as rk
        platforms, dids = rk.own_definitions()
        assert {"test", "system"} <= set(platforms)
        assert "did:moltrust:d34ed796a4dc4698" in dids and len(dids) >= 4

    def test_missing_definitions_raise_not_count_everything(self):
        import scripts.returning_keys as rk
        with pytest.raises(ValueError):
            rk.own_definitions("SELECT 1")

    def test_self_networks_cover_traffic_class(self):
        import re as _re
        import scripts.returning_keys as rk
        from app.usage import TRAFFIC_CLASS_SQL
        self_branch = TRAFFIC_CLASS_SQL.split("THEN 'self'")[0]
        for pat in _re.findall(r"'([0-9.%]+)'", self_branch):
            assert pat in rk.SELF_IP_LIKE, pat

    def test_query_excludes_own_and_counts_days(self):
        import scripts.returning_keys as rk
        q_keys, q_subs = rk.queries()
        assert "agent_type IS DISTINCT FROM 'system'" in q_keys
        assert "'did:moltrust:d34ed796a4dc4698'" in q_keys and "'57.129.23.%'" in q_keys
        assert "days >= 7" in q_keys and "- 30" in q_keys
        assert "agent_watch_subscriptions" in q_subs

    def test_line(self):
        import scripts.returning_keys as rk
        rows = iter([[["3", "40"]], [["2", "1"]]])
        out = rk.daily_line(run=lambda sql: next(rows))
        assert out.startswith("Returning keys 30d") and "3 of 40 keyed DIDs" in out
        assert "2 (1 webhook, 1 poll)" in out


def test_heartbeat_is_where_the_service_may_write():
    # moltstack.service: ProtectSystem=strict, ReadWritePaths=<checkout>/logs.
    # A heartbeat elsewhere is never written, and the register reads red.
    import yaml
    assert aw.HEARTBEAT.parent.name == "logs"
    reg = yaml.safe_load((aw.BASE / "config" / "expectations.yaml").read_text())
    spec = next(p for p in reg["pipelines"] if p["name"] == "agent_watch")
    assert spec["heartbeat"] == "logs/agent_watch_heartbeat.json"
    assert not aw.HEARTBEAT.name.endswith(".log")  # logrotate takes logs/*.log
