-- 2026-12-23_reviewer_access.sql (ops ARCADE-KATALOG-1223)
-- Test accounts for catalog reviewers, app/reviewer_access.py. The table is also
-- created at startup by its ensure_tables, so a deploy does not depend on this
-- file having been run. Down: DROP TABLE reviewer_access;

BEGIN;

CREATE TABLE IF NOT EXISTS reviewer_access (
    id              BIGSERIAL   PRIMARY KEY,
    email           TEXT        NOT NULL,
    email_domain    TEXT        NOT NULL,
    code_sha256     TEXT        NOT NULL UNIQUE,
    requested_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    code_expires_at TIMESTAMPTZ NOT NULL,
    claimed_at      TIMESTAMPTZ,
    did             TEXT        UNIQUE,
    key_digest      TEXT,
    key_expires_at  TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_reviewer_access_domain
    ON reviewer_access (email_domain, requested_at);

COMMIT;
