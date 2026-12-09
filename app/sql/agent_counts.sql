-- Canonical agent counting rules.
--
-- One file, read by /stats, /swarm/stats and /admin/dashboard/overview
-- (app/main.py) and the 07:00/19:00 digest (scripts/daily_stats.sh). Keeping the predicates in two places is how the two
-- drifted apart: /stats counted every row (99) while the digest dropped anything
-- whose display name contained probe/test/ambassador (72), a heuristic that hid
-- 19 real partner registrations and still let 4 agents on platform 'test'
-- through.
--
--   registered           every DID still on the books. Nothing is ever deleted
--                        and there is no status column, so "not revoked" is the
--                        whole of it.
--   active               distinct DIDs with at least one API-key-authenticated
--                        call in the window. Source is usage_daily_keys, the
--                        rollup that outlives the 30-day request_log pruning.
--   active_window_days   caller identity has only been recorded since
--                        2026-09-14 (#342), so the window grows with the data
--                        instead of printing "30d" over four days of it. Reaches
--                        the full 30 on 2026-10-14.
--   test                 our own test surface: platform 'test' plus the system
--                        agents.
--   partner_test         registered agents whose display name matches the old
--                        heuristic. Informational only -- these are genuine
--                        partner registrations and are deducted nowhere.
--   revoked              DIDs with revoked_at set. The complement of
--                        registered: shown next to it so a reader comparing
--                        with a raw COUNT(*) sees where the difference went
--                        (ops CNT-1027).
--   usage                registered DIDs from the origin group "usage": made on
--                        first use by one of our client packages, by the
--                        Paperclip plugin, or by the one-call registration
--                        /identity/register-usage (ops WM-3). Same platform list
--                        as bucket `usage` in registry_export.sql and
--                        USAGE_PLATFORMS in app/usage_register.py; a test checks
--                        all three agree. Appended last, so a reader that takes
--                        the columns by position keeps working.
--   active_agents        the headline of the daily stats (ops WM-3-STATS, Lars
--                        08.12.2026): registered DIDs with at least one
--                        API-key-authenticated call in the same window as
--                        `active`, minus our own test surface (`test`: platform
--                        'test' plus the system agents) and minus `partner_test`
--                        (display name heuristic). `active` above keeps counting
--                        every DID in the rollup, revoked ones and our own test
--                        and system agents included; on 09.12.2026 that was 14
--                        against 2 here. NULL platform or display name counts as
--                        not matching, the same way `test` and `partner_test`
--                        treat them. Appended last, after `usage`.
--
-- test, partner_test, usage and active_agents are subsets of registered; they
-- do not sum with it.
-- registered + revoked is every row in agents.
WITH active_window AS (
    SELECT COALESCE(LEAST(30, GREATEST(1, current_date - MIN(day))), 30)::int AS days
    FROM usage_daily_keys
)
SELECT
    (SELECT COUNT(*) FROM agents
      WHERE revoked_at IS NULL) AS registered,

    (SELECT COUNT(DISTINCT k.did) FROM usage_daily_keys k
      WHERE k.did IS NOT NULL
        AND k.day > current_date - (SELECT days FROM active_window)) AS active,

    (SELECT days FROM active_window) AS active_window_days,

    (SELECT COUNT(*) FROM agents
      WHERE revoked_at IS NULL
        AND (platform = 'test' OR agent_type = 'system')) AS test,

    (SELECT COUNT(*) FROM agents
      WHERE revoked_at IS NULL
        AND NOT (platform = 'test' OR agent_type = 'system')
        AND (lower(display_name) LIKE '%test%'
          OR lower(display_name) LIKE '%probe%'
          OR lower(display_name) LIKE '%ambassador%')) AS partner_test,

    (SELECT COUNT(*) FROM agents
      WHERE revoked_at IS NOT NULL) AS revoked,

    (SELECT COUNT(*) FROM agents
      WHERE revoked_at IS NULL
        AND platform IN ('usage-x402', 'usage-enforce', 'usage-mcp',
                         'paperclip', 'usage-api')) AS usage,

    (SELECT COUNT(DISTINCT k.did) FROM usage_daily_keys k
       JOIN agents a ON a.did = k.did
      WHERE k.day > current_date - (SELECT days FROM active_window)
        AND a.revoked_at IS NULL
        AND NOT (COALESCE(a.platform, '') = 'test'
              OR COALESCE(a.agent_type, '') = 'system')
        AND NOT (COALESCE(lower(a.display_name), '') LIKE '%test%'
              OR COALESCE(lower(a.display_name), '') LIKE '%probe%'
              OR COALESCE(lower(a.display_name), '') LIKE '%ambassador%')) AS active_agents;
