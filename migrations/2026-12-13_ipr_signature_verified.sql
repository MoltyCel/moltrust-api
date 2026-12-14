-- interaction_proof_records: when the agent's signature was verified.
--
-- POST /vc/ipr/submit now checks agent_signature (Ed25519 over the JCS payload
-- of app/provenance/ipr.py build_canonical_payload) against agents.public_key_hex
-- and refuses the record if it does not verify. The column holds the time of
-- that check; POST /vc/ipr/verify reports verified only when it is set.
-- Rows from before the check stay NULL: they were never verified.
--
-- Additive and idempotent; app startup runs the same statement (ensure_table).
ALTER TABLE interaction_proof_records ADD COLUMN IF NOT EXISTS signature_verified_at TIMESTAMPTZ;
