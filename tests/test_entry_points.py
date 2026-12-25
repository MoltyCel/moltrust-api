"""The three offers: one source, and every answer of the API follows it
(ops EINSTIEG-UMSETZUNG-1225).

config/entry_points.json is the source. The answers of this repository are held
to it here; the live surfaces, the website and MoltGuard among them, by
scripts/check_entry_points.py. The second half holds that check to its word:
each kind of deviation is reported, and a text that agrees is not.
"""
import copy
import pathlib
import re

import pytest
import yaml
from fastapi.testclient import TestClient

import app.main as m
from app import register_hint
from scripts import check_entry_points as check

ROOT = pathlib.Path(__file__).resolve().parents[1]
SOURCE = check.load_source()
client = TestClient(m.app)


def _routes() -> set[str]:
    """Method and path as the contract writes it: {did:path} in the code is {did} there."""
    return {f"{method} {re.sub(r':[a-z]+}', '}', r.path)}"
            for r in m.app.routes for method in getattr(r, "methods", None) or ()}


# --- the answers of this repository ---

def test_every_step_is_a_route_we_serve():
    steps = [s for o in SOURCE["offers"] for s in o["steps"]]
    assert [s for s in steps if s not in _routes()] == []


def test_the_root_answers_with_the_offers():
    r = client.get("/")
    assert r.status_code == 200
    body = r.json()
    assert check.check_offers(body["offers"], SOURCE) == []
    assert body["encoding"] == SOURCE["encoding"] and body["companies"] == SOURCE["companies"]
    for name in ("openapi", "agent_card", "docs", "llms_txt", "mcp"):
        assert body["links"][name].startswith("https://api.moltrust.ch/")
    assert client.head("/").status_code == 200


def test_the_root_is_not_an_operation_of_the_contract():
    assert "/" not in m.app.openapi()["paths"]


def test_the_openapi_description_names_the_offers():
    assert check.check_text(m.app.openapi()["info"]["description"], SOURCE) == []


def test_the_register_operation_says_what_it_gives():
    text = m.app.openapi()["paths"]["/identity/register"]["post"]["description"]
    for route in ("/identity/first-key", "/identity/register-pop", "/identity/register-usage"):
        assert route in text


@pytest.mark.parametrize("payload", [{"error": "insufficient_credits"}, {"message": "x"}])
def test_the_402_names_the_offers(payload):
    body = register_hint.with_hint(payload, source="402-credits")
    assert check.check_offers(body["register_hint"]["offers"], SOURCE) == []
    text = body.get("how_to_register") or body["message"]
    places = [text.index(o["name"]) for o in SOURCE["offers"]]
    assert places == sorted(places)


def test_the_401_names_the_offers():
    r = client.get("/agent/me")
    assert r.status_code == 401
    assert check.check_offers(r.json()["register_hint"]["offers"], SOURCE) == []


def test_a_caller_who_has_a_key_is_not_offered_the_trial_again():
    assert "offers" not in register_hint.own_key_hint(source="register-usage-repeat")


def test_the_trial_answer_states_its_limits():
    """After /identity/first-key there is still no credential and no anchor."""
    limits = next(o for o in SOURCE["offers"] if o["id"] == "trial")["limits"]
    assert "no credential and no anchor" in limits
    src = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    start = src.index("async def first_key(")
    route = src[start:src.index("\n@app.", start)]
    assert "issue_credential(" not in route and "anchor_registration(" not in route


# --- the check ---

def _section(**swap) -> str:
    parts = ["## Get access"]
    for o in SOURCE["offers"]:
        parts.append(f"- **{swap.get(o['id'], o['name'])}**: " + ", ".join(o["steps"]))
    parts.append("public_key in hex, signature in base64url")
    return "\n".join(parts)


def test_a_text_that_agrees_is_silent():
    assert check.check_text("# MolTrust\n" + _section(), SOURCE) == []


def test_a_page_that_agrees_is_silent():
    page = ("<!DOCTYPE html><html><head><title>/auth/signup</title></head><body><nav>/auth/signup</nav>"
            f"<p>{_section()}</p></body></html>")
    assert check.check_text(page, SOURCE) == []


@pytest.mark.parametrize("text, reason", [
    ("# MolTrust\nnothing", "no section"),
    ("POST /auth/signup with an e-mail\n" + _section(), "/auth/signup above"),
    (_section(trial="Sandbox"), "'Trial access'"),
    (_section(check="Identity", identity="Check"), "in its place"),
    (_section().replace("/identity/register-pop", "/register"), "does not name /identity/register-pop"),
    (_section().replace("base64url", "encoded"), "base64url"),
    (None, "no text"),
])
def test_a_text_that_deviates_is_reported(text, reason):
    assert reason in "; ".join(check.check_text(text, SOURCE))


@pytest.mark.parametrize("change", ["missing", "order", "name", "step", "empty"])
def test_an_offer_list_that_deviates_is_reported(change):
    offers = copy.deepcopy(SOURCE["offers"])
    assert check.check_offers(offers, SOURCE) == []
    if change == "missing":
        offers.pop()
    elif change == "order":
        offers.reverse()
    elif change == "name":
        offers[1]["name"] = "Account"
    elif change == "step":
        offers[2]["steps"] = ["POST /auth/signup"]
    else:
        offers = []
    assert check.check_offers(offers, SOURCE)


def test_a_page_has_to_link_in_text_and_head():
    target = "/for-agents.html#get-access"
    good = f'<head><link rel="help" href="{target}"></head><body><a href="{target}">For agents</a></body>'
    assert check.check_link(good, target) == []
    assert len(check.check_link("<head></head><body></body>", target)) == 2


def test_the_mcp_surfaces():
    refusal = {"content": [{"type": "text", "text": "No key. Register at https://api.moltrust.ch."}]}
    assert check.check_mcp_register(refusal, SOURCE)
    refusal["content"][0]["text"] = "No key. POST https://api.moltrust.ch/identity/register-usage returns one."
    assert check.check_mcp_register(refusal, SOURCE) == []
    assert check.check_mcp_card({"tools": "dynamic"}, {"a", "b"})
    assert check.check_mcp_card({"tools": [{"name": "a"}]}, {"a", "b"})
    assert check.check_mcp_card({"tools": [{"name": "a"}, {"name": "b"}]}, {"a", "b"}) == []


def _run(monkeypatch, capsys, surfaces, deviations, argv):
    monkeypatch.setattr(check, "SURFACES", surfaces)
    monkeypatch.setattr(check, "examine", lambda s, source: deviations(s))
    code = check.main(argv)
    return code, capsys.readouterr().out


def test_a_waiting_surface_counts_in_ci_and_after_its_date(monkeypatch, capsys):
    waits = [{"name": "card", "until": "2999-01-01", "why": "signature"}]
    late = [{"name": "card", "until": "2026-12-01", "why": "signature"}]
    def deviates(s):
        return ["names no offers"]
    code, out = _run(monkeypatch, capsys, waits, deviates, ["--selftest"])
    assert code == 0 and "ENTRY POINTS AGREE" in out and "waiting    card" in out
    code, out = _run(monkeypatch, capsys, waits, deviates, [])
    assert code == 1 and "ENTRY POINTS AGREE" not in out
    code, out = _run(monkeypatch, capsys, late, deviates, ["--selftest"])
    assert code == 1 and "ENTRY POINTS AGREE" not in out


def test_an_unreadable_surface_is_not_green(monkeypatch, capsys):
    def fails(s):
        raise OSError("HTTP 503")
    code, out = _run(monkeypatch, capsys, [{"name": "root"}], fails, ["--selftest"])
    assert code == 2 and "ENTRY POINTS AGREE" not in out and out.startswith("UNREADABLE")


def test_the_invariant_runs_the_check():
    inv = yaml.safe_load((ROOT / "docs/invariants/c-entry-points-agree.yaml").read_text(encoding="utf-8"))
    assert "scripts/check_entry_points.py --selftest" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "contains", "wert": "ENTRY POINTS AGREE"}
