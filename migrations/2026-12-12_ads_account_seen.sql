-- MolTrust Ads (2026-12-12). Additive and idempotent; app startup runs the same
-- statement (app/ads_plan.py ensure_ads_tables). Owned by the moltstack role.

-- Ad accounts each API key (SHA-256 fingerprint, never the key) has checked per
-- UTC month, so the plan's account allowance holds across requests.
CREATE TABLE IF NOT EXISTS ads_account_seen (
    key_fp     TEXT        NOT NULL,
    month_key  TEXT        NOT NULL,
    account_id TEXT        NOT NULL,
    first_seen TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (key_fp, month_key, account_id)
);
