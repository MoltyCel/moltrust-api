-- 2026-12-23_reseller_password_sessions.sql  (ops job FIX-ASVS-4)
-- Reseller passwords that can be changed, sessions that end when idle.
--
-- 1. reseller_accounts.password_change_required: true for every existing row and
--    every new one. Until now no reseller could change a password, so all of them
--    are start passwords we assigned. POST /reseller/password sets it to false.
-- 2. reseller_sessions.last_seen_at: a session without a request for
--    app/session_policy.py IDLE is refused.
-- 3. reseller_admin_sessions.admin_session_sha256: the admin session an elevation
--    was made from. A row without it is refused, so elevations issued before the
--    deploy (30 minutes at most) have to be repeated.
--
-- Additive & reversible. All three tables are moltstack-owned -> ALTER allowed.
-- Idempotent. Mirrored by app/reseller.py:ensure_reseller_tables and
-- app/reseller_admin.py:ensure_reseller_admin_tables, which run at startup.
--
-- ============================ UP ============================

ALTER TABLE reseller_accounts
  ADD COLUMN IF NOT EXISTS password_change_required BOOLEAN NOT NULL DEFAULT true;
ALTER TABLE reseller_accounts ADD COLUMN IF NOT EXISTS password_changed_at TIMESTAMPTZ;
ALTER TABLE reseller_sessions
  ADD COLUMN IF NOT EXISTS last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now();
ALTER TABLE reseller_admin_sessions ADD COLUMN IF NOT EXISTS admin_session_sha256 TEXT;

-- =========================== DOWN ===========================
-- Drops only what UP added. Passwords changed in the meantime stay valid.
--
-- ALTER TABLE reseller_admin_sessions DROP COLUMN IF EXISTS admin_session_sha256;
-- ALTER TABLE reseller_sessions DROP COLUMN IF EXISTS last_seen_at;
-- ALTER TABLE reseller_accounts DROP COLUMN IF EXISTS password_changed_at;
-- ALTER TABLE reseller_accounts DROP COLUMN IF EXISTS password_change_required;
