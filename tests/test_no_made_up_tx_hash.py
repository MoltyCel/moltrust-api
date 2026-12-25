"""A transaction hash comes from the chain, never from this process.

POST /skill/interaction-proof answered with a `base_tx_hash` nobody had sent:
the call to the anchor failed every time on a missing argument, an `except`
caught it, and a value built from sha256("mock_base_...") was returned in its
place, next to an `anchored_at` (ops KLASSEN-SWEEP-1219, K1-09). A hash is
assigned by the network. Where there is none, the field is null.

The guard reads app/ and names every "0x..." string built in a function from a
digest, a uuid or a random value. Uses that are no transaction hash stand in
NOT_A_TX with their reason. Invariant: docs/invariants/c-no-made-up-tx-hash.yaml.
"""
import ast
import pathlib

import pytest

APP = pathlib.Path(__file__).resolve().parents[1] / "app"
MADE_HERE = {"hashlib", "uuid", "secrets", "random"}

# (file, function) -> what the value is.
NOT_A_TX: dict[tuple[str, str], str] = {}


def _names(node):
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _is_0x(node):
    """The parts put behind a literal that starts with 0x, or None."""
    if isinstance(node, ast.JoinedStr) and node.values and isinstance(node.values[0], ast.Constant) \
            and str(node.values[0].value).lower().startswith("0x"):
        return node.values[1:]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add) and isinstance(node.left, ast.Constant) \
            and str(node.left.value).lower() == "0x":
        return [node.right]
    return None


def made_up(source: str) -> list[str]:
    """Functions that put a value computed in this process behind "0x"."""
    found = []
    for fn in ast.walk(ast.parse(source)):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        local = set(MADE_HERE)
        for _ in range(3):  # names assigned from a made-up value, a few steps deep
            for n in ast.walk(fn):
                if isinstance(n, ast.Assign) and _names(n.value) & local:
                    local |= {t.id for t in n.targets if isinstance(t, ast.Name)}
        for n in ast.walk(fn):
            parts = _is_0x(n)
            if parts and any(_names(p) & local for p in parts):
                found.append(fn.name)
                break
    return found


def test_no_transaction_hash_is_made_up_in_app():
    found = {(p.relative_to(APP.parent).as_posix(), fn)
             for p in APP.rglob("*.py") for fn in made_up(p.read_text(encoding="utf-8"))}
    assert found - set(NOT_A_TX) == set()
    assert set(NOT_A_TX) - found == set(), "stale entry"


@pytest.mark.parametrize("body", [
    'mock = hashlib.sha256(b"x").hexdigest()\n    return f"0x{mock[:40]}"',
    'return "0x" + uuid.uuid4().hex',
    'h = hashlib.sha256(x)\n    d = h.hexdigest()\n    return {"tx": f"0x{d}"}',
    'return f"0x{secrets.token_hex(32)}"',
])
def test_the_guard_names_a_made_up_hash(body):
    assert made_up(f"async def anchor(x):\n    {body}\n") == ["anchor"]


@pytest.mark.parametrize("body", [
    'return f"0x{receipt.hash.hex()}"',
    'return "0x" + raw.lower()',
    'digest = hashlib.sha256(x).hexdigest()\n    return {"evidence": digest, "tx": None}',
])
def test_the_guard_is_silent_on_a_hash_from_elsewhere(body):
    assert made_up(f"def anchor(x, raw, receipt):\n    {body}\n") == []


async def test_an_interaction_proof_claims_no_anchor(monkeypatch):
    from app.swarm import interaction_proof as ip

    a, b = "did:moltrust:" + "a1" * 8, "did:moltrust:" + "b2" * 8

    class Conn:
        async def fetchrow(self, sql, *args):
            return {"did": a}

        async def fetchval(self, sql, *args):
            return 1

        async def execute(self, sql, *args):
            return "OK"

    async def table(conn):
        return None
    monkeypatch.setattr(ip, "ensure_parties_table", table)
    proof = await ip.create_interaction_proof("mt_x", {
        "type": "t", "agent_a": a, "agent_b": b, "timestamp": "2026-12-25T00:00:00Z", "outcome": "ok"}, Conn())
    assert proof["evidence_hash"].startswith("sha256:")
    assert proof["base_tx_hash"] is None
    assert proof["anchored_at"] is None
    assert proof["anchor_status"] == "not_anchored"
    assert proof["valid_for_endorsement_until"]
