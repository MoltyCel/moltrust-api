-- The leaf fields of an interaction proof record stay fixed from its first
-- anchor on, whatever happens to its anchor columns afterwards.
--
-- Replaces the function of migrations/2026-09-20_ipr_immutability.sql, which
-- decided by the anchor_status of the moment. A record that was anchored once
-- is the content of a transaction on chain; a correction is a new row
-- (app/provenance/ipr.py supersede_ipr). Resetting an anchor for re-anchoring
-- stays possible and leaves a trace in ipr_audit, which is also how the guard
-- knows that the record was anchored before.
--
-- Idempotent. Run at startup by app/provenance/ipr.py ensure_table and by
-- .github/scripts/ci_init_db.sh; there is no second copy under migrations/.

ALTER TABLE interaction_proof_records ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();

CREATE TABLE IF NOT EXISTS ipr_audit (
    id          BIGSERIAL PRIMARY KEY,
    ipr_id      UUID        NOT NULL,
    changed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    db_user     TEXT        NOT NULL DEFAULT current_user,
    field       TEXT        NOT NULL,
    old_value   TEXT,
    new_value   TEXT
);
CREATE INDEX IF NOT EXISTS idx_ipr_audit_ipr ON ipr_audit (ipr_id, changed_at DESC);

CREATE OR REPLACE FUNCTION ipr_guard_anchored_fields() RETURNS TRIGGER AS $$
DECLARE
    f TEXT;
    old_v TEXT;
    new_v TEXT;
    has_anchor BOOLEAN := OLD.anchor_status = 'anchored' OR OLD.anchor_tx IS NOT NULL;
BEGIN
    NEW.updated_at := now();

    FOREACH f IN ARRAY ARRAY['output_hash', 'agent_did', 'produced_at', 'confidence'] LOOP
        EXECUTE format('SELECT ($1).%I::text, ($2).%I::text', f, f)
            INTO old_v, new_v USING OLD, NEW;
        IF old_v IS DISTINCT FROM new_v THEN
            -- once_anchored: now, or before a reset recorded below
            IF has_anchor OR EXISTS (
                SELECT 1 FROM ipr_audit a
                 WHERE a.ipr_id = OLD.id AND a.field = 'anchor_status' AND a.old_value = 'anchored'
            ) THEN
                RAISE EXCEPTION
                    'IPR % was anchored in %; % is part of its Merkle leaf and cannot be changed. Insert a superseding row instead.',
                    OLD.id, COALESCE(OLD.anchor_tx, 'a batch'), f
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            INSERT INTO ipr_audit (ipr_id, field, old_value, new_value)
            VALUES (OLD.id, f, old_v, new_v);
        END IF;
    END LOOP;

    IF has_anchor THEN
        FOREACH f IN ARRAY ARRAY['anchor_status', 'anchor_tx', 'merkle_proof'] LOOP
            EXECUTE format('SELECT ($1).%I::text, ($2).%I::text', f, f)
                INTO old_v, new_v USING OLD, NEW;
            IF old_v IS DISTINCT FROM new_v THEN
                INSERT INTO ipr_audit (ipr_id, field, old_value, new_value)
                VALUES (OLD.id, f, old_v, new_v);
            END IF;
        END LOOP;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger
                    WHERE tgname = 'trg_ipr_guard_anchored_fields'
                      AND tgrelid = 'interaction_proof_records'::regclass) THEN
        CREATE TRIGGER trg_ipr_guard_anchored_fields
            BEFORE UPDATE ON interaction_proof_records
            FOR EACH ROW EXECUTE FUNCTION ipr_guard_anchored_fields();
    END IF;
END $$;
