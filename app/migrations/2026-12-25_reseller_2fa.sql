-- 2026-12-25_reseller_2fa.sql  (ops job FIX-ASVS-3)
-- Second factor of the reseller portal (ASVS 5.0 V6.3.3), one row per reseller.
--
-- The secret is encrypted with pgp_sym_encrypt under RESELLER_ADMIN_TOTP_KEY
-- (env), like reseller_admin_2fa. confirmed turns true with the first login that
-- brings a code of it; until then POST /reseller/2fa/enroll replaces the secret.
-- Used codes are in admin_totp_used under 'reseller:<payer_ref>' (app/totp.py).
--
-- Additive & reversible, idempotent, moltstack-owned.
-- Mirrored by app/reseller_totp.py:ensure_table, which runs at startup.
--
-- ============================ UP ============================

CREATE TABLE IF NOT EXISTS reseller_2fa (
    payer_ref       TEXT PRIMARY KEY REFERENCES reseller_accounts(payer_ref) ON DELETE CASCADE,
    totp_secret_enc BYTEA NOT NULL,
    confirmed       BOOLEAN NOT NULL DEFAULT false,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- =========================== DOWN ===========================
--
-- DROP TABLE IF EXISTS reseller_2fa;
