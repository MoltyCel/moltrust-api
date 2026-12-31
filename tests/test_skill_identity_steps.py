"""skills/moltrust-identity/SKILL.md describes a `bind` that works (ops
FIX-CLAWHUB-SKILLS-1225).

The first test does what the skill says and nothing else: it sends the calls of the
`bind` section in their order, with the query, JSON members and headers named there,
and has the wallet sign the text printed there. Until 25.12.2026 it ended at the first
call with 422. Needs the API rig in tests/conftest.py; the rest needs no database.

Invariant: docs/invariants/e-skill-steps-match-api.yaml.
"""
import hashlib
import pathlib
from types import SimpleNamespace

import pytest

from scripts import check_skill_steps as check

SKILL = (pathlib.Path(__file__).resolve().parents[1]
         / "skills" / "moltrust-identity" / "SKILL.md").read_text(encoding="utf-8")
DID = "did:moltrust:0123456789abcdef"


async def test_bind_works_as_described(async_client, credit_test_agent, monkeypatch):
    import app.main as m
    from app import erc8004
    from app.keyless_register import solve_pow
    from eth_account import Account
    from eth_account.messages import encode_defunct
    from tests.test_identity_revoke_rotate import _b64url, _key

    async def no_erc8004(wallet):
        return SimpleNamespace(status=erc8004.AutolinkStatus.NONE)
    monkeypatch.setattr(erc8004, "find_existing_agent_id", no_erc8004)
    monkeypatch.setattr(m.limiter, "enabled", False)

    did, _ = await credit_test_agent()
    did_key, public = _key()
    async with m.db_pool.acquire() as conn:
        await conn.execute("UPDATE agents SET public_key_hex = $1 WHERE did = $2", public.hex(), did)
    wallet = Account.create()
    known = {"did": did, "chain": "base", "wallet_chain": "base",
             "public_key": public.hex(), "wallet_address": wallet.address}

    section = check.sections(SKILL)["bind"]
    answer = None
    for c in check.calls(section):
        if "wallet_signature" in c["members"]:
            text = check.message_block(section)
            for name, value in (("<did>", did), ("<your-wallet>", wallet.address),
                                ("<nonce>", known["nonce"]), ("<chain>", "base")):
                text = text.replace(name, value)
            known["wallet_signature"] = "0x" + bytes(
                wallet.sign_message(encode_defunct(text=text)).signature).hex()
        r = await async_client.request(
            c["method"], c["path"].replace("<did>", did),
            params={q: known[q] for q in c["query"]},
            headers={h: known[h] for h in c["headers"]},
            json={k: known[k] for k in c["members"]} or None)
        assert r.status_code == 200, (c["method"], c["path"], r.status_code, r.text)
        answer = r.json()
        if "pow" in answer:
            known["challenge"] = answer["challenge"]
            known["signature"] = _b64url(did_key.sign(answer["challenge"].encode()))
            known["pow_nonce"] = solve_pow(answer["pow"]["seed"], answer["pow"]["difficulty_bits"])
        if "api_key" in answer:
            known["X-API-Key"] = answer["api_key"]
        if "nonce" in answer:
            known["nonce"] = answer["nonce"]
    assert answer["status"] == "bound"
    # Stored in the one spelling every lookup compares (ops KLASSEN-SWEEP-1219, K5).
    async with m.db_pool.acquire() as conn:
        stored = await conn.fetchval("SELECT wallet_address FROM agents WHERE did = $1", did)
    assert stored == wallet.address.lower()


def test_every_call_fits_the_api():
    import app.main as m
    read, problems = check.compare(SKILL, m.app.openapi())
    assert problems == []
    assert read >= 6


def test_the_text_to_sign_is_the_one_the_api_hands_out(monkeypatch):
    import app.main as m
    from fastapi.testclient import TestClient
    monkeypatch.setattr(m.limiter, "enabled", False)
    for chain in ("base", "solana"):
        answer = TestClient(m.app).get("/identity/nonce", params={"did": DID, "chain": chain}).json()
        assert check.compare_message(SKILL, answer, DID, chain) == []


def test_the_skill_takes_no_private_key_as_an_argument():
    assert check.key_arguments(SKILL) == []


def test_the_probe_script_is_linked_at_a_commit():
    assert check.pinned(SKILL)
    assert all(check.AT_COMMIT.fullmatch(url) for url in check.pinned(SKILL))


# --- the check itself ----------------------------------------------------------

API = {
    "paths": {
        "/a/{did}": {"get": {}},
        "/n": {"get": {"parameters": [{"name": "did", "in": "query", "required": True},
                                      {"name": "chain", "in": "query"}]}},
        "/b": {"post": {
            "parameters": [{"name": "X-API-Key", "in": "header", "required": False}],
            "requestBody": {"content": {"application/json": {
                "schema": {"$ref": "#/components/schemas/B"}}}}}},
    },
    "components": {"schemas": {"B": {"properties": {"x": {}, "y": {}}, "required": ["x"]}}},
}


def _skill(step: str) -> str:
    return f"# s\n\n### `bind`\n\n1. {step}\n\n## Reference\n\n`GET /not/read`\n"


@pytest.mark.parametrize("step", [
    "`GET https://api.moltrust.ch/a/<did>`",
    "`GET https://api.moltrust.ch/n?did=<did>`",
    "`GET /n?did=<did>&chain=<chain>`",
    "`POST /b` with the header\n   `X-API-Key: <api-key>` and JSON `{x}`",
    "`POST /b` with `X-API-Key` and `{x,\n   y}`",
])
def test_a_step_that_fits_is_left_alone(step):
    assert check.compare(_skill(step), API) == (1, [])


@pytest.mark.parametrize("step,problem", [
    ("`GET /gone`", "no such route"),
    ("`POST /a/<did>`", "no such route"),
    ("`GET /n` for a fresh nonce", "did is required"),
    ("`GET /n?did=<did>&wallet=<w>`", "wallet is not known"),
    ("`POST /b` with JSON `{x}`", "X-API-Key"),
    ("`POST /b` with `X-API-Key`", "x is required"),
    ("`POST /b` with `X-API-Key` and `{x, z}`", "z is not known"),
])
def test_a_step_that_does_not_fit_is_named(step, problem):
    read, problems = check.compare(_skill(step), API)
    assert read == 1 and len(problems) == 1 and problem in problems[0], problems


def test_another_text_to_sign_is_named():
    answer = {"nonce": "1:ab", "message_template":
              f"MolTrust DID Binding\nDID: {DID}\nWallet: <your-wallet>\nNonce: 1:ab\nChain: base"}
    good = ("The wallet signs:\n\n   ```\n   MolTrust DID Binding\n   DID: <did>\n"
            "   Wallet: <your-wallet>\n   Nonce: <nonce>\n   Chain: <chain>\n   ```")
    assert check.compare_message(_skill(good), answer, DID, "base") == []
    assert check.compare_message(_skill(good.replace("Chain", "Network")), answer, DID, "base")
    assert check.compare_message(_skill("Sign the nonce."), answer, DID, "base")


@pytest.mark.parametrize("line,found", [
    ("moltrust bind <did> <key>", True),
    ("python3 p.py --did <did> --key 00ff", True),
    ("sign --seed <seed phrase>", True),
    ("moltrust probe <did> --key-file <file>", False),
    ("moltrust bind <did> <wallet-address>", False),
    ("curl -H 'X-API-Key: <api-key>'", False),
])
def test_a_private_key_in_a_command_is_found(line, found):
    assert bool(check.key_arguments(f"```\n{line}\n```\n")) is found


def test_a_linked_file_needs_a_commit_and_its_checksum():
    at = f"https://raw.githubusercontent.com/MoltyCel/r/{'a' * 40}/p.py"
    digest = hashlib.sha256(b"x").hexdigest()
    assert check.check_pins(f"{at}\n{digest}", lambda url: b"x") == []
    assert "SHA-256" in check.check_pins(f"{at}\n{digest}", lambda url: b"y")[0]
    assert "SHA-256" in check.check_pins(at, lambda url: b"x")[0]
    branch = "https://github.com/MoltyCel/r/blob/main/p.py"
    assert "not at a commit" in check.check_pins(f"{branch}\n{digest}", lambda url: b"x")[0]


@pytest.mark.parametrize("served,code,last", [
    (_skill("nothing to call here"), 2, "UNREADABLE"),
    (_skill("`GET /gone`"), 1, "skill-steps=FAIL"),
])
def test_exit_codes(monkeypatch, capsys, served, code, last):
    import json
    answers = {check.SKILL_PATH: served.encode(), "/openapi.json": json.dumps(API).encode(),
               f"/identity/nonce?did={check.PROBE_DID}&chain=base":
                   json.dumps({"nonce": "1:a", "message_template": "m"}).encode()}
    monkeypatch.setattr(check, "_get", lambda url: answers[url.removeprefix(check.BASE)])
    assert check.main() == code
    assert capsys.readouterr().out.splitlines()[-1].startswith(last)


def test_an_unreachable_api_is_not_a_pass(monkeypatch, capsys):
    def down(url):
        raise check.Unreadable(url)
    monkeypatch.setattr(check, "_get", down)
    assert check.main() == 2
    assert "UNREADABLE" in capsys.readouterr().out
