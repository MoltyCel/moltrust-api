-- 2026-12-25_reviewer_access_network.sql (ops FIX-REVIEWER-SPERRE-1225)
-- The network a reviewer code was asked from, as a hash, so that one caller
-- cannot use up the mails of a whole domain. app/reviewer_access.py removes the
-- value after two days. The column is also added at startup by its
-- ensure_tables, so a deploy does not depend on this file having been run.
-- Down: ALTER TABLE reviewer_access DROP COLUMN ip_hash;

ALTER TABLE reviewer_access ADD COLUMN IF NOT EXISTS ip_hash TEXT;
