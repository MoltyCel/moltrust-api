"""
Output Provenance — IPR Schema, Validation, JCS Signature (Spec v0.4)

Interaction Proof Record: cryptographically signed, on-chain anchored proof
that a specific agent produced a specific output.
"""
import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import jcs

from app.safe_integers import require_safe_integers

# --- Constants ---

SCHEMA_VERSION = "1.0"
MAX_SOURCE_HASHES = 20
HASH_PATTERN = re.compile(r"^sha256:[a-f0-9]{64}$")
AAE_REF_PATTERN = re.compile(r"^sha256:[a-f0-9]{64}$")
# Clock skew allowed for produced_at ahead of the server clock (K4-13).
PRODUCED_AT_MAX_SKEW_S = 300
VALID_CONFIDENCE_BASES = ("declared", "rule_based", "model_logprob", "ensemble", "human_reviewed")
VALID_OUTPUT_TYPES = ("generic", "text", "code", "prediction", "analysis", "recommendation", "credential", "report")


# --- Table Creation ---

ENSURE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS interaction_proof_records (
  id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  schema_version   VARCHAR(10)  NOT NULL DEFAULT '1.0',
  agent_did        VARCHAR(255) NOT NULL,
  output_hash      VARCHAR(100) NOT NULL
                   CHECK (output_hash ~ '^sha256:[a-f0-9]{64}$'),
  output_type      VARCHAR(50)  NOT NULL DEFAULT 'generic',
  source_hashes    JSONB        NOT NULL DEFAULT '[]',
  source_refs      JSONB        NOT NULL DEFAULT '[]',
  confidence       FLOAT        NOT NULL
                   CHECK (confidence >= 0.0 AND confidence <= 1.0),
  confidence_basis VARCHAR(50)  NOT NULL DEFAULT 'declared',
  aae_ref          VARCHAR(100)
                   CHECK (aae_ref IS NULL OR aae_ref ~ '^sha256:[a-f0-9]{64}$'),
  agent_signature  VARCHAR(200) NOT NULL,
  produced_at      TIMESTAMPTZ  NOT NULL,
  created_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
  anchor_tx        VARCHAR(100),
  anchor_block     BIGINT,
  merkle_proof     JSONB,
  anchor_status    VARCHAR(20)  NOT NULL DEFAULT 'pending'
                   CHECK (anchor_status IN ('pending', 'anchored', 'failed')),
  anchor_retries   INTEGER      NOT NULL DEFAULT 0
                   CHECK (anchor_retries <= 3),
  outcome_hash     VARCHAR(100),
  outcome_correct  BOOLEAN,
  outcome_at       TIMESTAMPTZ
);

-- Set at intake once agent_signature verified against the agent's registered
-- key. NULL on rows from before the check: those were never verified.
ALTER TABLE interaction_proof_records ADD COLUMN IF NOT EXISTS signature_verified_at TIMESTAMPTZ;
-- produced_at as the agent wrote it. The signature covers that spelling, and
-- TIMESTAMPTZ keeps the instant only.
ALTER TABLE interaction_proof_records ADD COLUMN IF NOT EXISTS produced_at_signed TEXT;

CREATE UNIQUE INDEX IF NOT EXISTS idx_ipr_agent_output
  ON interaction_proof_records(agent_did, output_hash);
CREATE INDEX IF NOT EXISTS idx_ipr_agent_did
  ON interaction_proof_records(agent_did);
CREATE INDEX IF NOT EXISTS idx_ipr_pending
  ON interaction_proof_records(anchor_status, created_at)
  WHERE anchor_status = 'pending';
CREATE INDEX IF NOT EXISTS idx_ipr_failed
  ON interaction_proof_records(anchor_status)
  WHERE anchor_status = 'failed';
"""


# The guard on the leaf fields of a record that was anchored.
ONCE_ANCHORED_SQL = Path(__file__).resolve().parents[1] / "sql" / "ipr_once_anchored.sql"


async def ensure_table(conn):
    """Create the IPR table if it doesn't exist."""
    await conn.execute(ENSURE_TABLE_SQL)
    # On its own: a guard that cannot be replaced must not take the columns with it.
    await conn.execute(ONCE_ANCHORED_SQL.read_text(encoding="utf-8"))


# --- JCS Canonical Payload ---

def build_canonical_payload(data: dict) -> bytes:
    """
    Build the canonical payload for Ed25519 signing per RFC 8785 (JCS).
    Fields: aae_ref, agent_did, confidence, confidence_basis,
            output_hash, output_type, produced_at, schema_version, source_hashes (sorted).
    """
    payload = {
        "aae_ref": data.get("aae_ref"),  # null is valid
        "agent_did": data["agent_did"],
        "confidence": data["confidence"],
        "confidence_basis": data["confidence_basis"],
        "output_hash": data["output_hash"],
        "output_type": data["output_type"],
        "produced_at": data["produced_at"],
        "schema_version": SCHEMA_VERSION,
        "source_hashes": sorted(data.get("source_hashes", [])),
    }
    require_safe_integers(payload)  # app/safe_integers.py: jcs rounds beyond 2**53-1
    return jcs.canonicalize(payload)


class SignatureRefused(ValueError):
    """agent_signature does not verify against the agent's registered key."""


def decode_signature(sig: str) -> bytes | None:
    """A 64-byte Ed25519 signature, as 128 hex characters or base64/base64url
    (padding optional). None for anything else."""
    import base64
    import binascii
    s = sig.strip()
    if re.fullmatch(r"[0-9a-fA-F]{128}", s):
        return bytes.fromhex(s)
    if re.fullmatch(r"[A-Za-z0-9+/_-]{86}={0,2}", s):
        try:
            raw = base64.urlsafe_b64decode(s.replace("+", "-").replace("/", "_").rstrip("=") + "==")
        except (binascii.Error, ValueError):
            return None
        return raw if len(raw) == 64 else None
    return None


def verify_agent_signature(data: dict, produced_at_as_sent: str, public_key_hex: str | None) -> None:
    """Check agent_signature: Ed25519 over build_canonical_payload, with
    produced_at exactly as the agent sent it, under the agent's registered key
    (agents.public_key_hex). Raises SignatureRefused with the reason.

    No key on file means nothing can show the agent signed, so that refuses too.
    """
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    if not public_key_hex:
        raise SignatureRefused("agent has no registered Ed25519 key; register one before submitting an IPR")
    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
    except ValueError:
        raise SignatureRefused("registered key is not a 32-byte Ed25519 key")
    sig = decode_signature(data.get("agent_signature") or "")
    if sig is None:
        raise SignatureRefused("agent_signature must be a 64-byte Ed25519 signature, hex or base64url")
    message = build_canonical_payload({**data, "produced_at": produced_at_as_sent})
    try:
        key.verify(sig, message)
    except InvalidSignature:
        raise SignatureRefused(
            "agent_signature does not verify: Ed25519 over the JCS payload (aae_ref, agent_did, "
            "confidence, confidence_basis, output_hash, output_type, produced_at, schema_version, "
            "source_hashes sorted) with the agent's registered key")


def _produced_at_spellings(record: dict) -> list[str]:
    """produced_at in the spelling the agent signed. Empty when the stored
    spelling names another instant than the record's produced_at.

    A record without a stored spelling (from before the column) is tried in the
    usual UTC spellings of its instant; the signature decides."""
    at = datetime.fromisoformat(record["produced_at"])
    sent = record.get("produced_at_signed")
    if sent is not None:
        try:
            return [sent] if datetime.fromisoformat(sent.replace("Z", "+00:00")) == at else []
        except ValueError:
            return []
    forms = {at.isoformat(timespec=t) for t in ("auto", "milliseconds", "microseconds")}
    same = sorted(f for f in forms if datetime.fromisoformat(f) == at)
    return same + [f.replace("+00:00", "Z") for f in same]


async def signing_keys(conn, record: dict) -> list[str]:
    """The keys agent_signature may be by: the agent's registered key, and a
    key retired since the record was taken in."""
    if not record.get("signature_verified_at"):
        return []
    rows = await conn.fetch(
        """SELECT public_key_hex FROM agents
            WHERE did = $1 AND public_key_hex IS NOT NULL
           UNION
           SELECT h.public_key_hex FROM agent_key_history h
             JOIN interaction_proof_records r ON r.agent_did = h.did
            WHERE r.id = $2 AND h.revoked_at >= r.signature_verified_at""",
        record["agent_did"], parse_ipr_id(record["id"]))
    return [r["public_key_hex"] for r in rows]


def signature_covers_record(record: dict, keys: list[str]) -> bool:
    """Does agent_signature verify over the record's fields as they are now?

    Only for a record whose signature was checked at intake: one from before
    that check stays unverified."""
    if not record.get("signature_verified_at"):
        return False
    for sent in _produced_at_spellings(record):
        for key in keys:
            try:
                verify_agent_signature(record, sent, key)
                return True
            except SignatureRefused:
                continue
    return False


def compute_payload_hash(data: dict) -> str:
    """SHA-256 hash of JCS canonical payload."""
    canonical = build_canonical_payload(data)
    return hashlib.sha256(canonical).hexdigest()


# --- Validation ---

def validate_ipr_input(data: dict) -> dict:
    """
    Validate IPR submit input. Returns cleaned data or raises ValueError.
    """
    # K4-13 (ops KLASSEN-SWEEP-1219, 19.12.2026): every field is type-checked
    # before it is matched, so a wrong type is a 422 and not a 500, and the
    # values that go into the signed record keep their meaning.
    errors = []

    # output_hash
    oh = data.get("output_hash", "")
    if not isinstance(oh, str) or not HASH_PATTERN.match(oh):
        errors.append("output_hash must be 'sha256:<64 hex chars>'")

    # agent_did
    agent_did = data.get("agent_did", "")
    if not isinstance(agent_did, str) or not agent_did.startswith("did:moltrust:"):
        errors.append("agent_did must start with 'did:moltrust:'")

    # output_type
    output_type = data.get("output_type", "generic")
    if not isinstance(output_type, str) or output_type not in VALID_OUTPUT_TYPES:
        errors.append(f"output_type must be one of {VALID_OUTPUT_TYPES}")

    # source_hashes
    source_hashes = data.get("source_hashes", [])
    if not isinstance(source_hashes, list):
        errors.append("source_hashes must be a list")
    elif len(source_hashes) > MAX_SOURCE_HASHES:
        errors.append(f"source_hashes max {MAX_SOURCE_HASHES} entries")
    else:
        for i, sh in enumerate(source_hashes):
            if not isinstance(sh, str) or not HASH_PATTERN.match(sh):
                errors.append(f"source_hashes[{i}] must be 'sha256:<64 hex chars>'")

    # source_refs
    source_refs = data.get("source_refs", [])
    if not isinstance(source_refs, list):
        errors.append("source_refs must be a list")
    elif len(source_refs) > MAX_SOURCE_HASHES:
        errors.append(f"source_refs max {MAX_SOURCE_HASHES} entries")

    # confidence
    confidence = data.get("confidence")
    # bool is an int in Python; `true` is not a confidence of 1.0.
    if confidence is None or isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        errors.append("confidence must be a float 0.0-1.0")
    elif not (0.0 <= confidence <= 1.0):
        errors.append("confidence must be between 0.0 and 1.0")

    # confidence_basis
    cb = data.get("confidence_basis", "declared")
    if not isinstance(cb, str) or cb not in VALID_CONFIDENCE_BASES:
        errors.append(f"confidence_basis must be one of {VALID_CONFIDENCE_BASES}")

    # aae_ref
    aae_ref = data.get("aae_ref")
    if aae_ref is not None and (not isinstance(aae_ref, str) or not AAE_REF_PATTERN.match(aae_ref)):
        errors.append("aae_ref must be 'sha256:<64 hex chars>' or null")

    # agent_signature
    sig = data.get("agent_signature", "")
    if not isinstance(sig, str) or len(sig) < 10:
        errors.append("agent_signature is required")

    # produced_at: a string, with a zone, not ahead of our clock by more than
    # the skew. A non-string used to be skipped, a naive or future value passed.
    produced_at = data.get("produced_at", "")
    if not isinstance(produced_at, str):
        errors.append("produced_at must be a valid ISO 8601 timestamp")
    else:
        try:
            ts = datetime.fromisoformat(produced_at.replace("Z", "+00:00"))
        except ValueError:
            errors.append("produced_at must be a valid ISO 8601 timestamp")
        else:
            if ts.tzinfo is None:
                errors.append("produced_at must carry a time zone (e.g. Z or +00:00)")
            elif (ts - datetime.now(timezone.utc)).total_seconds() > PRODUCED_AT_MAX_SKEW_S:
                errors.append("produced_at lies in the future")

    if errors:
        raise ValueError("; ".join(errors))

    return {
        "output_hash": oh,
        "agent_did": agent_did,
        "output_type": output_type,
        "source_hashes": source_hashes,
        "source_refs": source_refs,
        "confidence": float(confidence),
        "confidence_basis": cb,
        "aae_ref": aae_ref,
        "agent_signature": sig,
        "produced_at": datetime.fromisoformat(produced_at.replace("Z", "+00:00")) if isinstance(produced_at, str) else produced_at,
        "produced_at_signed": produced_at,
    }


# --- DB Operations ---

async def insert_ipr(conn, data: dict) -> dict:
    """Insert a new IPR record. Returns the created record or existing if duplicate."""
    # Check for duplicate (idempotent)
    existing = await conn.fetchrow(
        "SELECT id, anchor_status FROM interaction_proof_records "
        "WHERE agent_did = $1 AND output_hash = $2",
        data["agent_did"], data["output_hash"]
    )
    if existing:
        return {
            "ipr_id": str(existing["id"]),
            "accepted": False,
            "reason": "duplicate",
            "anchor_status": existing["anchor_status"],
        }

    ipr_id = uuid.uuid4()
    await conn.execute(
        """INSERT INTO interaction_proof_records
           (id, schema_version, agent_did, output_hash, output_type,
            source_hashes, source_refs, confidence, confidence_basis,
            aae_ref, agent_signature, produced_at, signature_verified_at,
            produced_at_signed)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12,
                   CASE WHEN $13 THEN now() END, $14)""",
        ipr_id, SCHEMA_VERSION, data["agent_did"], data["output_hash"],
        data["output_type"], json.dumps(data["source_hashes"]),
        json.dumps(data["source_refs"]), data["confidence"],
        data["confidence_basis"], data["aae_ref"], data["agent_signature"],
        data["produced_at"], bool(data.get("signature_verified")),
        data.get("produced_at_signed"),
    )
    return {
        "ipr_id": str(ipr_id),
        "accepted": True,
        "anchor_status": "pending",
    }


class InvalidIprId(ValueError):
    """The caller gave something that is not an IPR id."""


def parse_ipr_id(ipr_id: str) -> uuid.UUID:
    """The id as a UUID, or a refusal the caller can act on.

    uuid.UUID() raises ValueError on anything malformed, and that escaped the
    handler as a 500 — so asking for /vc/ipr/1 looked like a broken proof
    endpoint rather than a wrong id. An external auditor read it that way on
    2026-09-20, which is the correct reading of a 500.
    """
    try:
        return uuid.UUID(str(ipr_id))
    except (ValueError, AttributeError, TypeError) as e:
        raise InvalidIprId(f"not a valid IPR id: {ipr_id!r}") from e


async def get_ipr(conn, ipr_id: str) -> Optional[dict]:
    """Get a single IPR by ID."""
    row = await conn.fetchrow(
        "SELECT * FROM interaction_proof_records WHERE id = $1",
        parse_ipr_id(ipr_id)
    )
    if not row:
        return None
    return _row_to_dict(row)


async def get_iprs_by_agent(conn, agent_did: str, limit: int = 20, offset: int = 0) -> list:
    """Get IPRs for an agent, newest first."""
    rows = await conn.fetch(
        "SELECT * FROM interaction_proof_records "
        "WHERE agent_did = $1 ORDER BY produced_at DESC LIMIT $2 OFFSET $3",
        agent_did, limit, offset
    )
    return [_row_to_dict(r) for r in rows]


async def get_ipr_stats(conn) -> dict:
    """Get aggregate IPR stats."""
    row = await conn.fetchrow("""
        SELECT
            COUNT(*) as total,
            COUNT(*) FILTER (WHERE anchor_status = 'anchored') as anchored,
            COUNT(*) FILTER (WHERE anchor_status = 'pending') as pending,
            COUNT(*) FILTER (WHERE anchor_status = 'failed') as failed,
            COUNT(DISTINCT agent_did) as unique_agents,
            AVG(confidence) as avg_confidence
        FROM interaction_proof_records
    """)
    return {
        "total_iprs": row["total"],
        "anchored": row["anchored"],
        "pending": row["pending"],
        "failed": row["failed"],
        "unique_agents": row["unique_agents"],
        "avg_confidence": round(float(row["avg_confidence"] or 0), 3),
    }


async def submit_outcome(conn, ipr_id: str, outcome_hash: str, outcome_correct: bool) -> bool:
    """Record an outcome for an IPR (for confidence calibration)."""
    result = await conn.execute(
        """UPDATE interaction_proof_records
           SET outcome_hash = $1, outcome_correct = $2, outcome_at = NOW()
           WHERE id = $3 AND outcome_hash IS NULL""",
        outcome_hash, outcome_correct, parse_ipr_id(ipr_id)
    )
    return "UPDATE 1" in result


def _row_to_dict(row) -> dict:
    """Convert asyncpg Record to dict."""
    d = dict(row)
    d["id"] = str(d["id"])
    d["source_hashes"] = json.loads(d["source_hashes"]) if isinstance(d["source_hashes"], str) else d["source_hashes"]
    d["source_refs"] = json.loads(d["source_refs"]) if isinstance(d["source_refs"], str) else d["source_refs"]
    d["merkle_proof"] = json.loads(d["merkle_proof"]) if isinstance(d["merkle_proof"], str) else d["merkle_proof"]
    for k in ("produced_at", "created_at", "outcome_at", "signature_verified_at"):
        if d.get(k):
            d[k] = d[k].isoformat()
    return d


# ── Correcting an anchored record ────────────────────────────────────────────
# An anchored record is what a transaction on chain vouches for, so it is not
# edited. A correction becomes a new row that points back at the old one, gets
# its own leaf, and is picked up by the next batch. The original keeps its
# anchor and its proof.
#
# Precedent for why this matters: on 2026-04-20 a DID correction was applied to
# anchored rows directly. Three leaves stopped reproducing, and two further
# records in the same batch lost their proofs without being touched at all.

LEAF_FIELDS = ("output_hash", "agent_did", "produced_at", "confidence")


async def supersede_ipr(conn, ipr_id: str, changes: dict, reason: str) -> dict:
    """Write a corrected copy of an anchored IPR and link the two.

    `changes` may only touch fields that go into the leaf — anything else is an
    ordinary UPDATE and does not need a new row.
    """
    bad = [k for k in changes if k not in LEAF_FIELDS]
    if bad:
        raise ValueError(f"supersede is for leaf fields only; {bad} are not")

    old = await conn.fetchrow(
        "SELECT * FROM interaction_proof_records WHERE id = $1", parse_ipr_id(ipr_id))
    if not old:
        raise ValueError(f"IPR {ipr_id} not found")

    new_id = uuid.uuid4()
    row = dict(old)
    row.update(changes)
    await conn.execute(
        """INSERT INTO interaction_proof_records
             (id, schema_version, agent_did, output_hash, output_type, source_hashes,
              source_refs, confidence, confidence_basis, aae_ref, agent_signature,
              produced_at, created_at, anchor_status, anchor_retries, chain,
              supersedes_id, record_version, integrity_note)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,now(),'pending',0,$13,$14,$15,$16)""",
        new_id, row["schema_version"], row["agent_did"], row["output_hash"],
        row["output_type"], row["source_hashes"], row["source_refs"], row["confidence"],
        row["confidence_basis"], row["aae_ref"], row["agent_signature"],
        row["produced_at"], row["chain"], old["id"], (old["record_version"] or 1) + 1, reason)
    # signature_verified_at stays NULL on the copy: every leaf field is also in
    # the signed payload, so the agent's signature does not cover the correction.

    # superseded_by is not a leaf field, so the trigger lets it through on an
    # anchored row — the original's leaf stays exactly as it was anchored.
    await conn.execute(
        "UPDATE interaction_proof_records SET superseded_by = $1 WHERE id = $2",
        new_id, old["id"])
    return {"superseded": str(old["id"]), "new_id": str(new_id),
            "version": (old["record_version"] or 1) + 1, "reason": reason}


def leaf_reproduces(record: dict) -> bool | None:
    """Does the stored proof's leaf still follow from the record's own fields?

    None when there is nothing to check against — no proof, or no leaf in it.
    """
    from app.provenance.anchor import compute_leaf
    proof = record.get("merkle_proof")
    if isinstance(proof, str):
        try:
            proof = json.loads(proof)
        except Exception:
            return None
    if not isinstance(proof, dict) or not proof.get("leaf"):
        return None
    produced = record["produced_at"]
    produced = produced if isinstance(produced, str) else produced.isoformat()
    return compute_leaf(record["output_hash"], record["agent_did"],
                        produced, record["confidence"]) == proof["leaf"]
