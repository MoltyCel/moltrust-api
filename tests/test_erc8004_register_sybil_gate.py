"""POST /identity/erc8004/register pays the same Sybil cost as /identity/register.

Both routes grant FREE_REGISTRATION_CREDITS to a fresh DID. /identity/register
has carried three gates on that path since the email-path Sybil work: the
per-key backoff (check_registration_rate), at most EMAIL_PATH_MAX_DIDS_PER_IP_24H
new DIDs per anonymized network and at most EMAIL_PATH_MAX_DIDS_PER_DOMAIN_24H
per confirmed non-public email domain, counted over registration_ip on agents and over
email_path_registrations. The ERC-8004 dual route had none of them and stored no
registration_ip, so one free key per DID (POST /auth/signup) turned it into a
faucet, platform=test even without on-chain cost (reported by kta1kri,
19.12.2026, ops DEFEKT-API-1219-2).

No database: the pool is a stand-in that keeps agents, email_path_registrations
and api_keys in memory and answers the counting queries of both routes from
them, so the caps count what the routes really wrote. The chain doors and the
credential are stand-ins; check_registration_rate is the shipped one with an
empty tracker. Guard over all grant sites: tests/test_check_credit_grant_sybil_gate.py.
"""
import contextlib
import uuid

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

import app.main as m
from app import accounts, agent_profile, subscriptions

NET_A = "198.51.100.7"
NET_A2 = "198.51.100.200"     # same /24 as NET_A
NET_B = "203.0.113.9"
NET_C = "192.0.2.44"


class DB:
    def __init__(self):
        self.agents = []          # dicts by column name
        self.epr = []             # (did, email_domain, registration_ip)
        self.keys = {}            # api key -> email
        self.grants = []          # (did, amount)
        self.chain = []           # dids that reached a chain door


class Conn:
    def __init__(self, db):
        self.db = db

    async def fetchval(self, sql, *args):
        s = " ".join(sql.split())
        if s.startswith("SELECT COUNT(*) FROM agents WHERE display_name"):
            return sum(1 for a in self.db.agents
                       if a.get("display_name") == args[0] and a.get("platform") == args[1])
        if s.startswith("SELECT COUNT(*) FROM agents WHERE registration_ip"):
            return sum(1 for a in self.db.agents if a.get("registration_ip") == args[0])
        if s.startswith("SELECT COUNT(*) FROM email_path_registrations WHERE email_domain"):
            return sum(1 for r in self.db.epr if r[1] == args[0])
        if s.startswith("SELECT email FROM api_keys WHERE key"):
            # Looked up by every form the key may be stored in (app/api_key_store.py).
            return next((self.db.keys[k] for k in args[0] if k in self.db.keys), None)
        if "COUNT(" in s.upper():
            return 0
        return None

    async def fetchrow(self, sql, *args):
        return None

    async def fetch(self, sql, *args):
        return []

    async def execute(self, sql, *args):
        s = " ".join(sql.split())
        if s.upper().startswith("INSERT INTO AGENTS "):
            cols = [c.strip() for c in s.split("(", 1)[1].split(")", 1)[0].split(",")]
            vals = s.split("VALUES", 1)[1]
            row = {}
            # Columns bound to $n take that argument; literals stay literals.
            for col, v in zip(cols, vals.split("(", 1)[1].rsplit(")", 1)[0].split(",")):
                v = v.strip()
                if v.startswith("$"):
                    row[col] = args[int(v[1:]) - 1]
                else:
                    row[col] = v.strip("'")
            self.db.agents.append(row)
        elif s.startswith("INSERT INTO email_path_registrations"):
            self.db.epr.append(tuple(args[:3]))
        return "INSERT 0 1"

    @contextlib.asynccontextmanager
    async def transaction(self):
        yield


class Pool:
    def __init__(self, db):
        self.db = db

    @contextlib.asynccontextmanager
    async def acquire(self):
        yield Conn(self.db)


class ChainResult(dict):
    """The registry door's answer; awaitable too, so the stand-in fits the door
    whether it is a plain function or a coroutine function."""

    def __await__(self):
        if False:
            yield
        return self


class Archive:
    async def archive(self, *a, **k):
        return None


@pytest.fixture
def lab(monkeypatch, status_position):
    db = DB()

    async def none(*a, **k):
        return None

    async def no_plan(*a, **k):
        return 0

    async def anchor(platform, did, ts):
        db.chain.append(("anchor", did))
        return None, "not_anchored"

    async def registry(platform, did):
        db.chain.append(("erc8004", did))
        return ChainResult()

    async def grant(conn, did, amount, *a, **k):
        db.grants.append((did, amount))

    def client_ip(request):
        return request.headers.get("x-lab-ip", NET_C)

    def key(request: Request):
        return request.headers.get("x-lab-key", "mt_lab_default")

    monkeypatch.setattr(m, "db_pool", Pool(db))
    monkeypatch.setattr(m, "_reg_tracker", {})
    monkeypatch.setattr(m, "_reg_violations", {})
    monkeypatch.setattr(m, "_get_client_ip", client_ip)
    monkeypatch.setattr(m, "anchor_registration", anchor)
    monkeypatch.setattr(m, "erc8004_register_for_platform", registry)
    monkeypatch.setattr(m, "issue_credential",
                        lambda did, typ, claims, **kw: {"issuer": "did:web:api.moltrust.ch"})
    monkeypatch.setattr(m, "vc_valid_from", lambda vc: "2026-12-19T00:00:00Z")
    monkeypatch.setattr(m, "vc_valid_until", lambda vc: "2027-12-19T00:00:00Z")
    monkeypatch.setattr(m, "get_primary_proof_value", lambda vc: "z")
    monkeypatch.setattr(m, "_vc_archive", Archive())
    monkeypatch.setattr(m, "link_api_key_to_did", none)
    monkeypatch.setattr(m, "ensure_balance_row", none)
    monkeypatch.setattr(m, "grant_credits", grant)
    # A key is its own account here, without a plan. Addresses at corp.example are
    # confirmed; the confirmation itself is in tests/test_register_race.py.
    async def account(conn, api_key):
        return api_key

    async def confirmed(conn, payer_ref, email):
        return email.endswith("@corp.example")

    monkeypatch.setattr(accounts, "payer_ref_for_key", account)
    monkeypatch.setattr(accounts, "slot_quota", no_plan)
    monkeypatch.setattr(accounts, "link_agent", none)
    monkeypatch.setattr(subscriptions, "is_confirmed", confirmed)
    monkeypatch.setattr(agent_profile, "store_declared", none)
    monkeypatch.setattr(agent_profile, "enrich_in_background", none)
    monkeypatch.setattr(m.limiter, "enabled", False)
    m.app.dependency_overrides[m.verify_api_key] = key
    try:
        yield db, TestClient(m.app)
    finally:
        m.app.dependency_overrides.pop(m.verify_api_key, None)


def fresh_key(db, email=None):
    """What POST /auth/signup hands out for any new address: one key, no check."""
    k = f"mt_{uuid.uuid4().hex}"
    db.keys[k] = email or f"farm{uuid.uuid4().hex[:8]}@gmail.com"
    return k


def dual(client, key, ip, platform="base"):
    return client.post("/identity/erc8004/register",
                       json={"name": f"lab-{uuid.uuid4().hex[:8]}", "platform": platform},
                       headers={"x-lab-key": key, "x-lab-ip": ip})


def plain(client, key, ip):
    return client.post("/identity/register",
                       json={"display_name": f"lab-{uuid.uuid4().hex[:8]}", "platform": "base"},
                       headers={"x-lab-key": key, "x-lab-ip": ip})


CAP_IP = m.EMAIL_PATH_MAX_DIDS_PER_IP_24H
CAP_DOMAIN = m.EMAIL_PATH_MAX_DIDS_PER_DOMAIN_24H


@pytest.mark.parametrize("platform", ["base", "test"])
def test_fresh_keys_from_one_network_get_at_most_the_network_cap(lab, platform):
    """The reporter's run: five fresh keys, five dual registrations, one network.
    platform=test spends nothing on chain and must be capped all the same."""
    db, client = lab
    codes = [dual(client, fresh_key(db), ip, platform).status_code
             for ip in (NET_A, NET_A2, NET_A, NET_A2, NET_A)]
    assert codes == [200] * CAP_IP + [429] * (5 - CAP_IP), codes
    assert len(db.grants) == CAP_IP, db.grants
    assert sum(a for _, a in db.grants) == CAP_IP * m.FREE_REGISTRATION_CREDITS
    assert len(db.agents) == CAP_IP


def test_one_key_cannot_register_past_the_key_backoff(lab):
    db, client = lab
    k = fresh_key(db)
    codes = [dual(client, k, ip).status_code for ip in (NET_A, NET_B, NET_C)]
    assert codes == [200, 200, 429], codes
    assert len(db.grants) == 2


def test_a_company_domain_gets_at_most_the_domain_cap(lab):
    db, client = lab
    keys = [fresh_key(db, f"agent{i}@corp.example") for i in range(CAP_DOMAIN + 1)]
    ips = [NET_A, NET_B, NET_C][:len(keys)]
    codes = [dual(client, k, ip).status_code for k, ip in zip(keys, ips)]
    assert codes == [200] * CAP_DOMAIN + [429], codes


def test_a_dual_registration_leaves_the_rows_the_caps_count(lab):
    db, client = lab
    r = dual(client, fresh_key(db, "ops@corp.example"), NET_A)
    assert r.status_code == 200, r.text
    did = r.json()["moltrust_did"]
    row = [a for a in db.agents if a.get("did") == did]
    assert len(row) == 1 and row[0].get("registration_ip") == "198.51.100.0", db.agents
    assert db.epr == [(did, "corp.example", "198.51.100.0")]


def test_a_refused_dual_registration_writes_nothing_and_signs_nothing(lab):
    db, client = lab
    for _ in range(CAP_IP):
        assert dual(client, fresh_key(db), NET_A).status_code == 200
    agents, grants, chain = len(db.agents), len(db.grants), len(db.chain)
    r = dual(client, fresh_key(db), NET_A2)
    assert r.status_code == 429, r.text
    assert (len(db.agents), len(db.grants), len(db.chain)) == (agents, grants, chain)


@pytest.mark.parametrize("first, then", [(plain, dual), (dual, plain)])
def test_both_routes_count_against_one_network_cap(lab, first, then):
    db, client = lab
    assert first(client, fresh_key(db), NET_A).status_code == 200
    for _ in range(CAP_IP - 1):
        assert then(client, fresh_key(db), NET_A2).status_code == 200
    assert first(client, fresh_key(db), NET_A).status_code == 429
    assert then(client, fresh_key(db), NET_A2).status_code == 429


def test_the_plain_route_keeps_its_gates(lab):
    """Unchanged behaviour of /identity/register after the gates moved into one helper."""
    db, client = lab
    codes = [plain(client, fresh_key(db), NET_A).status_code for _ in range(CAP_IP + 1)]
    assert codes == [200] * CAP_IP + [429], codes
    k = fresh_key(db)
    codes = [plain(client, k, ip).status_code for ip in (NET_B, NET_C, "192.0.2.200")]
    assert codes[:2] == [200, 200] and codes[2] == 429, codes
