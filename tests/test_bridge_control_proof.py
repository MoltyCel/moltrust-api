"""A bridge without a control proof imports no score and resolves no endorser.

POST /identity/bridge-simple maps any external DID to the caller's own DID
without a proof. That row may be resolved and shown, but a score import and
a test-harness endorsement follow only a bridge made via POST /identity/bridge
(wallet signature, wallet_address set) or the harness shadow DID.
One definition: app/bridge_proof.py.
Invariant: docs/invariants/c-score-import-needs-proven-bridge.yaml.

The first block needs no database. The route tests need the API rig in
tests/conftest.py (sandbox database).
"""
import secrets
import uuid

import pytest

from app import bridge_proof


# --- pure: the rule itself ----------------------------------------------------

def _ext() -> str:
    return f"did:example:{uuid.uuid4().hex}"


def test_wallet_bridge_has_proof():
    assert bridge_proof.has_control_proof({"moltrust_did": "did:moltrust:a", "wallet_address": "0xabc"})


@pytest.mark.parametrize("row", [
    None,
    {},
    {"moltrust_did": "did:moltrust:a"},
    {"moltrust_did": "did:moltrust:a", "wallet_address": ""},
    {"moltrust_did": "did:moltrust:a", "wallet_address": "   "},
    {"moltrust_did": "did:moltrust:a", "wallet_address": None},
])
def test_no_wallet_no_proof(row):
    """Missing, empty or unreadable counts as unproven, never as proven."""
    assert bridge_proof.has_control_proof(row) is False


def test_shadow_formula_matches_harness():
    """bridge_proof recomputes the DID the harness mints; both must agree.

    The harness keeps the only `ext_` f-string (tests/test_did_patterns.py),
    so the formula is pinned here against its source text.
    """
    import hashlib
    from pathlib import Path
    ext = "did:key:z6MkExample"
    assert bridge_proof.shadow_did_for(ext) == (
        "did:moltrust:ext_" + hashlib.sha256(ext.encode()).hexdigest()[:16]
    )
    src = (Path(__file__).resolve().parent.parent / "app" / "test_harness" / "routes.py").read_text()
    assert 'f"did:moltrust:ext_{hashlib.sha256(req.caller_did.encode()).hexdigest()[:16]}"' in src


def test_endorsement_resolution_by_kind():
    ext = _ext()
    caller = f"did:moltrust:{uuid.uuid4().hex[:16]}"
    proven = {"moltrust_did": caller, "wallet_address": "0x" + secrets.token_hex(20)}
    label = {"moltrust_did": caller, "wallet_address": ""}
    shadow = {"moltrust_did": bridge_proof.shadow_did_for(ext), "wallet_address": ""}
    assert bridge_proof.resolves_for_endorsement(ext, proven) == caller
    assert bridge_proof.resolves_for_endorsement(ext, label) is None
    assert bridge_proof.resolves_for_endorsement(ext, shadow) == bridge_proof.shadow_did_for(ext)
    assert bridge_proof.resolves_for_endorsement(ext, None) is None
    # A shadow DID of a different external DID is a label, not the shadow.
    other = {"moltrust_did": bridge_proof.shadow_did_for(_ext()), "wallet_address": ""}
    assert bridge_proof.resolves_for_endorsement(ext, other) is None


# --- routes, against the sandbox database ----------------------------------------

IMPORT_ENDORSER = "did:moltrust:external_import"


@pytest.fixture
def _no_rate_limit(app_with_lifespan):
    from app.main import limiter
    previous = limiter.enabled
    limiter.enabled = False
    yield
    limiter.enabled = previous


@pytest.fixture
async def bridges(app_with_lifespan, _no_rate_limit):
    """Records every external DID a test bridges, removes rows afterwards.

    Depends on app_with_lifespan only, so it is torn down before the agents
    of credit_test_agent it points at (did_bridges.moltrust_did is a FK).
    """
    from app.main import db_pool
    seen: list[tuple[str, str]] = []
    yield seen
    async with db_pool.acquire() as conn:
        for ext, did in seen:
            await conn.execute("DELETE FROM did_bridges WHERE external_did = $1", ext)
            await conn.execute(
                "DELETE FROM endorsements WHERE endorser_did = $1 AND endorsed_did = $2",
                IMPORT_ENDORSER, did,
            )


async def _import(client, api_key, did, ext):
    return await client.post(
        "/identity/import-score",
        headers={"X-API-Key": api_key},
        json={"moltrust_did": did, "external_did": ext,
              "external_score": 0.9, "external_system": "generic"},
    )


async def _import_rows(did) -> int:
    from app.main import db_pool
    async with db_pool.acquire() as conn:
        return await conn.fetchval(
            "SELECT count(*) FROM endorsements WHERE endorser_did = $1 AND endorsed_did = $2",
            IMPORT_ENDORSER, did,
        )


async def test_bridge_simple_cannot_import_score(async_client, credit_test_agent, bridges):
    did, key = await credit_test_agent()
    ext = _ext()
    bridges.append((ext, did))

    r = await async_client.post("/identity/bridge-simple", headers={"X-API-Key": key},
                                json={"external_did": ext})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "bridged"
    assert r.json()["control_proof"] == "none"

    r = await _import(async_client, key, did, ext)
    assert r.status_code == 403, r.text
    assert "control proof" in r.json()["detail"]
    assert await _import_rows(did) == 0


async def test_proven_bridge_imports_score(async_client, credit_test_agent, bridges):
    """Schweigeprobe: the legitimate path still works."""
    from app.main import db_pool
    did, key = await credit_test_agent()
    ext = _ext()
    bridges.append((ext, did))
    async with db_pool.acquire() as conn:
        # The row POST /identity/bridge writes after the wallet signature.
        await conn.execute(
            "INSERT INTO did_bridges (external_did, moltrust_did, chain, wallet_address) "
            "VALUES ($1, $2, 'base', $3)",
            ext, did, "0x" + secrets.token_hex(20),
        )

    r = await _import(async_client, key, did, ext)
    assert r.status_code == 200, r.text
    assert r.json()["mapped_score"] == 95.0
    assert await _import_rows(did) == 1


async def test_harness_resolution_skips_label_bridge(credit_test_agent, bridges):
    from app.main import _resolve_to_moltrust_did, db_pool
    did, _key = await credit_test_agent()
    label_ext, proven_ext = _ext(), _ext()
    bridges.extend([(label_ext, did), (proven_ext, did)])
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO did_bridges (external_did, moltrust_did, chain, wallet_address) "
            "VALUES ($1, $2, 'external', '')",
            label_ext, did,
        )
        await conn.execute(
            "INSERT INTO did_bridges (external_did, moltrust_did, chain, wallet_address) "
            "VALUES ($1, $2, 'base', $3)",
            proven_ext, did, "0x" + secrets.token_hex(20),
        )
        assert await _resolve_to_moltrust_did(label_ext, conn) is None
        assert await _resolve_to_moltrust_did(proven_ext, conn) == did
        assert await _resolve_to_moltrust_did(did, conn) == did


def test_invariant_file_reads():
    """The guard is in the catalogue scripts/selftest.py loads, and it parses."""
    from pathlib import Path
    import yaml
    path = (Path(__file__).resolve().parent.parent / "docs" / "invariants"
            / "c-score-import-needs-proven-bridge.yaml")
    inv = yaml.safe_load(path.read_text())
    assert inv["id"] == path.stem
    assert inv["abfrage"]["art"] == "sql"
    assert inv["erwartung"] == {"operator": "contains", "wert": "unproven-imports=0;"}
    assert "did:moltrust:external_import" in inv["abfrage"]["wert"]
