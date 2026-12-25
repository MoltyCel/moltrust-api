-- 2026-12-24_reseller_start_password_expiry.sql  (ops job RESELLER-PW-RESET-1223)
-- A start password expires (ASVS 5.0 V6.4.1).
--
-- reseller_accounts.start_password_expires_at is read only while
-- password_change_required is true. NULL counts as expired: a start password
-- from before this column needs a reset by an admin
-- (POST /admin/reseller/tenant/{payer_ref}/password).
--
-- Additive & reversible, idempotent. reseller_accounts is moltstack-owned.
-- Mirrored by app/reseller.py:ensure_reseller_password_schema, which runs at startup.
--
-- ============================ UP ============================

ALTER TABLE reseller_accounts ADD COLUMN IF NOT EXISTS start_password_expires_at TIMESTAMPTZ;

-- =========================== DOWN ===========================
--
-- ALTER TABLE reseller_accounts DROP COLUMN IF EXISTS start_password_expires_at;
