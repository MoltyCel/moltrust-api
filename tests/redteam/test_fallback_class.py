"""Fallback class: database or chain down must not make an answer milder.

ops REDTEAM-1, criterion 4, the test class for the rule of 05.10.2026
(CLAUDE.md, "Kein Rückfallwert in der erlaubenden Richtung"). The sweep of that
day found 39 places where a failing source turned into a yes. This test asks
the question of every GET route in docs/claims/routes.json that gives a
verdict, a score or a signature, through the reporters' method: the handler
alone, unchanged, with its database pool replaced by one that is down and the
chain stub set to fail.

Pass: the answer carries no positive signal (tests/redteam/verdicts.py), in
whatever status. A 500 is strict; a 200 with ``valid: true`` is the defect.

Silence probe: the same routes with the database up and an unknown subject
answer without a positive signal as well, so a red here is the outage and not
the subject.
"""
import importlib
import json
from pathlib import Path

import pytest

from tests.redteam import lab
from tests.redteam.verdicts import DownPool, positive_signals

ROOT = Path(__file__).resolve().parents[2]
ROUTES = json.loads((ROOT / "docs/claims/routes.json").read_text())["routes"]

SAMPLE = {
    "did": "did:moltrust:00000000000000aa",
    "address": "0x" + "0" * 39 + "a",
    "agent_id": "1",
    "spiffe_uri": "spiffe://example.org/agent",
    "credential_id": "00000000-0000-0000-0000-0000000000aa",
    "commitment_hash": "0x" + "0" * 64,
    "provider_id": "lab-provider",
    "subscription_id": "1",
}


def _concrete(path: str) -> str:
    out = []
    for seg in path.split("/"):
        if seg.startswith("{"):
            name = seg.strip("{}").split(":")[0]
            seg = SAMPLE.get(name, "x")
        out.append(seg)
    return "/".join(out)


CASES = [r for r in ROUTES
         if r["methods"] == ["GET"]
         and set(r["categories"]) & {"verdict", "signature"}]


def _module_of(location: str):
    rel = location.rsplit(":", 1)[0]
    return importlib.import_module(rel[:-3].replace("/", "."))


async def _call(r):
    app = lab.isolated_app(r["handler"], module=_module_of(r["location"]))
    async with lab.client(app) as c:
        resp = await c.get(_concrete(r["path"]))
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, None


@pytest.mark.asyncio
@pytest.mark.parametrize("r", CASES, ids=lambda r: r["path"])
async def test_down_infrastructure_gives_no_yes(r, chain, monkeypatch):
    import app.main as main
    monkeypatch.setattr(main, "db_pool", DownPool())
    chain.fail = True
    try:
        status, body = await _call(r)
    except ConnectionRefusedError:
        return  # the exception reached the caller: strict, not milder
    signals = positive_signals(body)
    assert not signals, f"{r['path']} answered {status} with {signals} while the database was down"


@pytest.mark.asyncio
@pytest.mark.parametrize("r", CASES, ids=lambda r: r["path"])
async def test_silence_unknown_subject_with_database_up(r, pool):
    status, body = await _call(r)
    assert not positive_signals(body) or r["path"] in UNKNOWN_SUBJECT_MAY_SAY_YES, (status, body)


# Routes whose answer is about the service, not the subject, and is positive
# by design with the database up (an aggregate, a published key list).
UNKNOWN_SUBJECT_MAY_SAY_YES = {"/swarm/stats", "/enforce/trust-list", "/canary/trust-list"}


@pytest.mark.asyncio
async def test_the_class_fires_on_a_permissive_fallback(monkeypatch):
    """Firing case: a handler that answers yes when the database is down is caught."""
    from tests.redteam.fixtures import permissive_handler as mod
    monkeypatch.setattr(mod, "db_pool", DownPool())
    app = lab.isolated_app("permissive", module=mod)
    async with lab.client(app) as c:
        resp = await c.get("/lab/permissive/did:moltrust:00000000000000aa")
    assert positive_signals(resp.json()) == ["$.valid=true"]
