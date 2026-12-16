-- Evidence quota (ops BELEG-ZAEHLUNG-1216, 2026-12-16). Additive and idempotent;
-- app startup runs the same statements (app/evidence_quota.py ensure_tables).
-- All three tables are owned by the moltstack role. account_ref is a payer_ref,
-- "key:<sha256 of the key>" for a key without an account, or "did:<did>".

-- One row per counted operation (mandate + transaction), so each counts once a month.
CREATE TABLE IF NOT EXISTS evidence_ops (
    account_ref TEXT        NOT NULL,
    month_key   TEXT        NOT NULL,
    op_id       TEXT        NOT NULL,
    kind        TEXT        NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (account_ref, month_key, op_id)
);

-- Counts per account, UTC month and kind ('evidence' or 'agent_plan').
CREATE TABLE IF NOT EXISTS evidence_meter (
    account_ref  TEXT        NOT NULL,
    month_key    TEXT        NOT NULL,
    kind         TEXT        NOT NULL,
    used         BIGINT      NOT NULL DEFAULT 0,
    overage      BIGINT      NOT NULL DEFAULT 0,
    warned_80_at TIMESTAMPTZ,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (account_ref, month_key, kind)
);

-- Receipts past the quota of a paid plan, for the Stripe meter hand-off.
CREATE TABLE IF NOT EXISTS evidence_overage_events (
    id          BIGSERIAL   PRIMARY KEY,
    account_ref TEXT        NOT NULL,
    month_key   TEXT        NOT NULL,
    op_id       TEXT        NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    reported_at TIMESTAMPTZ,
    UNIQUE (account_ref, month_key, op_id)
);
CREATE INDEX IF NOT EXISTS idx_evidence_overage_unreported
    ON evidence_overage_events (month_key) WHERE reported_at IS NULL;
