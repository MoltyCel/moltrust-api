"""Attack tests for GET /music/verify/{credential_id} (claim C157).

Handler alone, unchanged (tests/redteam/lab.py), on the session-local
music_credentials table of test_claims_music_verify.py (the CI table predates
the columns the music routes read).
"""
import json
import uuid

import pytest

from tests.redteam import factory, lab
from tests.redteam.test_claims_music_verify import music_pool  # noqa: F401  fixture

PLACEHOLDERS = [
    {"type": "Ed25519Signature2020", "proofValue": "placeholder",
     "verificationMethod": "did:moltrust:registry#key-1"},
    {"type": "Ed25519Signature2020", "verificationMethod": "did:moltrust:registry#key-1"},
    {"type": "DataIntegrityProof", "proofValue": ""},
]


@pytest.mark.asyncio
async def test_c157_record_without_signature_has_no_proof_block(music_pool):  # noqa: F811
    """C157: records whose stored credential carries a placeholder proof, a proof without proofValue or an empty one are shown without any proof block and with signatureStatus naming the unsigned state; silence: the record is still shown with its subject and anchor."""
    ids = []
    async with music_pool.acquire() as conn:
        did = await factory.agent(conn)
        for p in PLACEHOLDERS + [None]:
            cid = f"music-{uuid.uuid4().hex[:12]}"
            stored = {"id": cid, "type": ["VerifiableCredential"], **({"proof": p} if p else {})}
            await conn.execute(
                "INSERT INTO music_credentials (id, agent_did, human_name, tool, track_title, track_hash, "
                "credential, anchor_tx) VALUES ($1, $2, 'rt artist', 'lab', 'rt track', $3, $4::jsonb, $5)",
                cid, did, "ab" * 32, json.dumps(stored), "0x" + "ef" * 32)
            ids.append(cid)
    app = lab.isolated_app("verify_music_credential")
    async with lab.client(app) as c:
        for cid in ids:
            r = await c.get(f"/music/verify/{cid}")
            assert r.status_code == 200
            b = r.json()
            vc = b["credential"]
            assert "proof" not in vc and "proof" not in b
            assert "proofValue" not in json.dumps(b) and "placeholder" not in json.dumps(b)
            assert vc["signatureStatus"]["state"] == "unsigned"
            assert vc["credentialSubject"]["agentDid"] == did
            assert vc["anchor"]["anchorTx"] == "0x" + "ef" * 32 and b["anchored"] is True
