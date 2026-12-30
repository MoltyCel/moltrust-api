"""
SkillEndorsementCredential — Whitepaper v4, Section 4.1

Regeln:
- Endorsement NUR mit gültigem evidence_hash (max 72h alt)
- evidence_hash muss ein Interaction Proof sein, den BEIDE Agenten mit
  eigenem Key über POST /skill/interaction-proof erfasst haben
  (interaction_proof_parties; ops TRUST-RING-1207, kta1kri 07.12.2026).
  Bestehende Endorsements bleiben stehen bis zum Ablauf (90 Tage); ihr
  Gewicht wird mit anti_collusion.circular_endorsers neu berechnet.
- Kein Self-Endorsement
- evidence_hash muss einmalig sein (UNIQUE constraint)
- Credential als W3C VC mit Ed25519 Signatur; Aussteller ist die Registry, der
  empfehlende Agent steht in credentialSubject.endorser
- Endorser braucht keinen Mindest-Score (bootstrapping erlaubt)
- Läuft nach 90 Tagen ab (time-decay)
- Paid: $0.05 USDC via x402
"""
import uuid
import json
from datetime import datetime, timezone, timedelta
from typing import Optional
import asyncpg

from app.api_key_store import lookup_forms

ENDORSEMENT_EXPIRY_DAYS = 90
EVIDENCE_MAX_AGE_HOURS = 72

VALID_VERTICALS = {
    "skill", "shopping", "travel",
    "prediction", "salesguard", "sports", "core"
}

VALID_SKILLS = {
    "python", "javascript", "security", "prediction",
    "trading", "data_analysis", "api_integration",
    "smart_contracts", "nlp", "computer_vision", "general"
}


def unsigned_credential(*, endorser_did: str, endorsed_did: str, skill: str,
                        evidence_hash: str, evidence_timestamp: str, vertical: str,
                        issued_at: datetime, expires_at: datetime,
                        hybrid: bool = False) -> dict:
    """The endorsement before `credentialStatus` and proof.

    The issuer is the registry, because the registry's key signs. A W3C library
    refuses a credential whose issuer does not control the signing key, and
    until ops DEFEKT-ENDORSEMENT-AUSSTELLER-1224 the endorsing agent stood
    there. The agent is `credentialSubject.endorser`: the registry attests that
    the holder of that DID's API key made this endorsement.
    """
    from app.credentials import (ISSUER_DID, MOLTRUST_CONTEXT,
                                 MOLTRUST_CONTEXT_HYBRID, VC_V2_CONTEXT)
    return {
        "@context": [
            VC_V2_CONTEXT,
            MOLTRUST_CONTEXT_HYBRID if hybrid else MOLTRUST_CONTEXT,
        ],
        "id": f"urn:uuid:{uuid.uuid4()}",
        "type": ["VerifiableCredential", "SkillEndorsementCredential"],
        "issuer": ISSUER_DID,
        "validFrom": issued_at.isoformat(),
        "validUntil": expires_at.isoformat(),
        "credentialSubject": {
            "id": endorsed_did,
            "endorser": endorser_did,
            "skill": skill,
            "evidenceHash": f"sha256:{evidence_hash}",
            "evidenceTimestamp": evidence_timestamp,
            "weight": 1.0,
            "vertical": vertical,
        },
    }


async def issue_endorsement(
    endorser_api_key: str,
    endorsed_did: str,
    skill: str,
    evidence_hash: str,
    evidence_timestamp: str,
    vertical: str,
    conn: asyncpg.Connection,
    *,
    hybrid: bool = False,
) -> dict:
    """
    Stellt SkillEndorsementCredential aus.
    Returns W3C VC als dict.
    Raises ValueError bei Validierungsfehlern.
    hybrid=True only on the caller's explicit request (ops PQC-LIVE-W2); raises
    app.crypto.hybrid.HybridUnavailable before any row is written if the
    ML-DSA leg cannot be signed.
    """
    if hybrid:
        from app.crypto.hybrid import require_hybrid_available
        require_hybrid_available()

    # 1. Endorser via API Key auflösen
    endorser = await conn.fetchrow(
        "SELECT owner_did AS did FROM api_keys WHERE key = ANY($1::text[]) AND active = true",
        lookup_forms(endorser_api_key)
    )
    if not endorser or not endorser["did"]:
        raise ValueError("Invalid API key")
    endorser_did = endorser["did"]

    # 2. Self-Endorsement verhindern
    if endorser_did == endorsed_did:
        raise ValueError("Self-endorsement is not allowed")

    # 3. endorsed_did muss registriert sein
    endorsed_agent = await conn.fetchrow(
        "SELECT did FROM agents WHERE did = $1", endorsed_did
    )
    if not endorsed_agent:
        raise ValueError(f"Agent not found: {endorsed_did}")

    # 4. Vertical validieren
    if vertical not in VALID_VERTICALS:
        raise ValueError(
            f"Invalid vertical: {vertical}. "
            f"Must be one of: {', '.join(sorted(VALID_VERTICALS))}"
        )

    # 5. Skill validieren
    if skill not in VALID_SKILLS:
        raise ValueError(
            f"Invalid skill: {skill}. "
            f"Must be one of: {', '.join(sorted(VALID_SKILLS))}"
        )

    # 6. evidence_hash Format prüfen
    clean_hash = evidence_hash.removeprefix("sha256:")
    if len(clean_hash) != 64:
        raise ValueError(
            "Invalid evidence_hash format. "
            "Expected sha256:<64-char-hex>"
        )

    # 6b. Gemeinsame Interaktion: beide Agenten haben diesen Proof erfasst.
    from app.swarm.interaction_proof import has_mutual_proof
    if not await has_mutual_proof(conn, clean_hash, endorser_did, endorsed_did):
        raise ValueError(
            "No mutual interaction proof for this evidence_hash. Both agents "
            "submit the same interaction payload via POST /skill/interaction-proof "
            "with their own API key; then either may endorse the other."
        )

    # 7. evidence_timestamp max 72h alt
    try:
        ev_ts = datetime.fromisoformat(
            evidence_timestamp.replace("Z", "+00:00")
        )
    except ValueError:
        raise ValueError(
            "Invalid evidence_timestamp. Expected ISO 8601."
        )
    age = datetime.now(timezone.utc) - ev_ts
    if age.total_seconds() > EVIDENCE_MAX_AGE_HOURS * 3600:
        raise ValueError(
            f"evidence_timestamp is too old "
            f"(max {EVIDENCE_MAX_AGE_HOURS}h). "
            f"Create a new interaction proof."
        )

    # 8. Timestamps
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=ENDORSEMENT_EXPIRY_DAYS)

    # 9-11 in one transaction: a signature that fails after the insert (hybrid
    # ML-DSA) rolls the row back, so nothing stays written for a refused call.
    async with conn.transaction():
        # 9. In DB einfügen (UNIQUE constraint verhindert Duplikate)
        try:
            await conn.execute(
                """
                INSERT INTO endorsements
                  (endorser_did, endorsed_did, skill, evidence_hash,
                   evidence_timestamp, vertical, weight,
                   issued_at, expires_at)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
                """,
                endorser_did, endorsed_did, skill,
                clean_hash, ev_ts, vertical, 1.0,
                now, expires_at
            )
        except asyncpg.UniqueViolationError:
            raise ValueError(
                "Duplicate endorsement: this evidence_hash has "
                "already been used for an endorsement."
            )

        # 10. W3C VC aufbauen
        vc = unsigned_credential(
            endorser_did=endorser_did, endorsed_did=endorsed_did, skill=skill,
            evidence_hash=clean_hash, evidence_timestamp=evidence_timestamp,
            vertical=vertical, issued_at=now, expires_at=expires_at, hybrid=hybrid)

        # A verifier sees a revocation in the published lists (ops STATUSLISTE-1223).
        from app import status_list
        vc["credentialStatus"] = await status_list.reserve(conn, endorsed_did)

        # 11. Ed25519 via JCS; Ed25519 + ML-DSA-65 only on request (ops PQC-LIVE-W2)
        from app.credentials import get_signing_key
        from app.crypto.hybrid import dual_sign
        signing_key = get_signing_key()
        vc = dual_sign(vc, signing_key, hybrid=hybrid)

        # VC JWT in DB speichern
        await conn.execute(
            "UPDATE endorsements SET vc_jwt = $1 "
            "WHERE endorser_did = $2 AND endorsed_did = $3 "
            "AND evidence_hash = $4",
            json.dumps(vc), endorser_did, endorsed_did, clean_hash
    )
    from app import vc_archive
    await vc_archive.archive(conn, vc, "swarm/endorsement")

    # Trust Score Cache invalidieren
    await conn.execute(
        "DELETE FROM trust_score_cache WHERE did = $1",
        endorsed_did
    )

    return vc
