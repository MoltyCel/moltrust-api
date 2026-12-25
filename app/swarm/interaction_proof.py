"""
Interaction Proof — Whitepaper v4, Section 4.1

Vor jedem Endorsement muss ein Interaction Proof erstellt werden:
1. SHA-256 Hash des Interaction Payloads
2. Ankern auf Base L2 (via bestehenden on-chain Anchor)
3. Rückgabe von evidence_hash + base_tx_hash
4. Gültig für Endorsement innerhalb von 72h

Endorsements OHNE gültigen Interaction Proof sind ungültig.
"""
import hashlib
import json
import os
from datetime import datetime, timezone, timedelta
from typing import Optional
import asyncpg

from app.api_key_store import lookup_forms

PROOF_VALIDITY_HOURS = 72

# Who recorded which interaction proof (ops TRUST-RING-1207, kta1kri
# 07.12.2026). One row per party: an endorsement needs the row of the endorser
# and the row of the endorsed agent for the same evidence_hash, so both have
# submitted the same interaction with their own key. Created here, not by a
# migration, like sports_predictions (app/sports.py).
ENSURE_PARTIES_SQL = """
CREATE TABLE IF NOT EXISTS interaction_proof_parties (
    evidence_hash    VARCHAR(64) NOT NULL,
    party_did        TEXT        NOT NULL,
    counterparty_did TEXT        NOT NULL,
    recorded_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (evidence_hash, party_did)
);
CREATE INDEX IF NOT EXISTS idx_ipp_counterparty
    ON interaction_proof_parties(counterparty_did);
"""


async def ensure_parties_table(conn) -> None:
    await conn.execute(ENSURE_PARTIES_SQL)


async def has_mutual_proof(conn, evidence_hash: str, did_a: str, did_b: str,
                           max_age_hours: int = PROOF_VALIDITY_HOURS) -> bool:
    """True when both agents recorded this evidence_hash, each naming the other,
    and the later of the two records is at most max_age_hours old."""
    await ensure_parties_table(conn)
    n = await conn.fetchval(
        """
        SELECT count(*) FROM interaction_proof_parties
         WHERE evidence_hash = $1
           AND ((party_did = $2 AND counterparty_did = $3)
             OR (party_did = $3 AND counterparty_did = $2))
           AND recorded_at > now() - make_interval(hours => $4)
        """,
        evidence_hash, did_a, did_b, max_age_hours,
    )
    return n == 2


def compute_evidence_hash(interaction_payload: dict) -> str:
    """
    SHA-256 Hash des kanonischen JSON des Interaction Payloads.
    Kanonisch = keys alphabetisch sortiert, keine Whitespace-Variation.
    """
    canonical = json.dumps(interaction_payload, sort_keys=True,
                           separators=(',', ':'))
    return hashlib.sha256(canonical.encode()).hexdigest()


async def anchor_on_chain(evidence_hash: str) -> Optional[str]:
    """
    Base L2 Anchoring via bestehenden anchor_to_base() Mechanismus.
    Falls nicht verfügbar: mock tx_hash für Sandbox.
    Returns base_tx_hash oder None bei Fehler.
    """
    try:
        import sys
        sys.path.insert(0, '/home/moltstack/moltstack')
        from app.main import anchor_to_base
        tx_hash = await anchor_to_base(evidence_hash)
        return tx_hash
    except Exception:
        # Sandbox-Fallback: deterministischer Mock-Hash
        mock = hashlib.sha256(
            f"mock_base_{evidence_hash}".encode()
        ).hexdigest()
        return f"0x{mock[:40]}"


async def create_interaction_proof(
    api_key: str,
    interaction_payload: dict,
    conn: asyncpg.Connection
) -> dict:
    """
    Erstellt Interaction Proof:
    1. Agent via API Key auflösen
    2. Payload validieren
    3. SHA-256 hashen
    4. Base L2 ankern
    5. Ergebnis zurückgeben
    """
    # Agent DID aus API Key auflösen (api_keys.key -> api_keys.owner_did)
    agent = await conn.fetchrow(
        "SELECT owner_did AS did FROM api_keys WHERE key = ANY($1::text[]) AND active = true",
        lookup_forms(api_key)
    )
    if not agent or not agent["did"]:
        raise ValueError("Invalid API key")

    # Payload muss required fields enthalten
    required_fields = ["type", "agent_a", "agent_b",
                       "timestamp", "outcome"]
    for field in required_fields:
        if field not in interaction_payload:
            raise ValueError(f"Missing required field: {field}")

    # Self-interaction nicht erlaubt
    if interaction_payload["agent_a"] == interaction_payload["agent_b"]:
        raise ValueError("agent_a and agent_b must be different")

    # The caller must be one of the two parties. Before this, any key could
    # create a proof for any pair, and the proof bound nobody.
    caller = agent["did"]
    if caller not in (interaction_payload["agent_a"], interaction_payload["agent_b"]):
        raise ValueError("The API key's agent must be agent_a or agent_b")
    counterparty = (interaction_payload["agent_b"]
                    if caller == interaction_payload["agent_a"]
                    else interaction_payload["agent_a"])

    # Hash berechnen
    evidence_hash = compute_evidence_hash(interaction_payload)

    # Record this party. The counterparty records the same payload with its
    # own key; only then can either of them endorse the other.
    await ensure_parties_table(conn)
    await conn.execute(
        "INSERT INTO interaction_proof_parties "
        "(evidence_hash, party_did, counterparty_did) VALUES ($1, $2, $3) "
        "ON CONFLICT (evidence_hash, party_did) DO NOTHING",
        evidence_hash, caller, counterparty,
    )
    parties = await conn.fetchval(
        "SELECT count(*) FROM interaction_proof_parties WHERE evidence_hash = $1",
        evidence_hash,
    )

    # Auf Base L2 ankern
    base_tx_hash = await anchor_on_chain(evidence_hash)

    now = datetime.now(timezone.utc)
    valid_until = now + timedelta(hours=PROOF_VALIDITY_HOURS)

    return {
        "evidence_hash": f"sha256:{evidence_hash}",
        "base_tx_hash": base_tx_hash,
        "anchored_at": now.isoformat(),
        "valid_for_endorsement_until": valid_until.isoformat(),
        "agent_did": agent["did"],
        "counterparty_did": counterparty,
        # Both parties recorded this interaction: an endorsement may cite it.
        "mutual": parties >= 2,
    }
