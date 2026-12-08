"""Attack tests for the registry-proof document, app/registry_export.py (claim C143).

The builder is fed rows in the shape app/sql/registry_export.sql hands them
over (the psql call is replaced; it targets the production database name and
is not part of the promise). Everything the builder does with those rows runs
for real, and the published document is searched for anything that ties a
counted partner row to a partner or an agent.
"""
import hashlib
import json

from app import registry_export as RX

PARTNERS = [("did:moltrust:" + f"{i:016x}", "ownify" if i % 2 else "aeoess") for i in range(1, 7)]
ORGANIC = "did:moltrust:" + "0f" * 8


def _anchor(cred_id, did, ctype="AgentTrustCredential"):
    leaf = hashlib.sha256(f"{cred_id}|{did}|{ctype}".encode()).hexdigest()
    return {"credential_id": cred_id, "credential_type": ctype,
            "issued_at": f"2026-10-{cred_id % 28 + 1:02d}T10:00:00.000000",
            "merkle_proof": {"leaf": leaf, "root": "ab" * 32, "path": []},
            "anchor_tx": "0x" + "cd" * 32, "anchor_block": 51_000_000}


def _row(did, bucket, platform, cred_ids, referred=()):
    return {"did": did, "bucket": bucket, "platform": platform, "agent_type": "external",
            "own_reason": None, "registered": "2026-10-01", "before_telemetry_cutoff": False,
            "activated": True, "activated_endpoint_prefix": "/trust/gate",
            "last_independent_call_day": "2026-12-01", "source": "partner-portal",
            "referrer_did": PARTNERS[0][0], "referred": json.dumps(list(referred)),
            "anchors": [_anchor(c, did) for c in cred_ids]}


def test_c143_partner_rows_cannot_be_mapped_to_partner_or_agent(monkeypatch):
    """C143: partner rows with their DIDs, platforms, credential ids, issue times and referral names go in, and the document carries none of them and no ordering that lines anchors up with ids; silence: partners appear only as one aggregate row with counts and recomputable anchors."""
    raw = [_row(did, "partner", plat, [100 + 3 * i, 101 + 3 * i],
                referred=[{"did": PARTNERS[(i + 1) % 6][0], "activated": True}])
           for i, (did, plat) in enumerate(PARTNERS)]
    raw.append(_row(ORGANIC, "organic", "a2a", [500]))
    monkeypatch.setattr(RX, "_psql", lambda as_of, sql_path=None, timeout=300: [dict(r) for r in raw])
    doc = RX.build("2026-12-08T00:00:00+00:00")
    text = json.dumps(doc)

    for did, plat in PARTNERS:
        assert did not in text
        assert plat not in text
    assert "partner-portal" not in text
    agg = [r for r in doc["rows"] if r["kind"] == "aggregate"]
    assert len(agg) == 1 and agg[0]["bucket"] == "partner" and agg[0]["dids"] == len(PARTNERS)
    for a in agg[0]["anchors"]:
        assert "credential_id" not in a and "issued_at" not in a
    leaves = [a["merkle_proof"]["leaf"] for a in agg[0]["anchors"]]
    assert leaves == sorted(leaves) and len(leaves) == len(PARTNERS)
    assert all(r["kind"] != "agent" or r["did"] == ORGANIC for r in doc["rows"])
    for r in doc["rows"]:
        if r["kind"] == "agent":
            assert set(r) == set(RX.AGENT_ROW_FIELDS)
    assert doc["by_bucket"]["partner"]["dids"] == len(PARTNERS)
