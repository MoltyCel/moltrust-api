-- usdc_deposits.tx_hash only in canonical form (ops DEFEKT-DEPOSIT-1219, 2026-12-19).
--
-- UNIQUE(tx_hash) is the one guard against claiming a transfer twice, and it
-- compares strings. A Base node resolves a hash as 32 bytes in any case, so a
-- row in another spelling is a second claim of the same transfer. The code
-- writes the canonical form since this date (app/usdc.py canonical_tx_hash,
-- monitor/hexutil.hex0x); this constraint makes the database refuse any other
-- form from any writer.
--
-- Not applied by app startup. Applying it is a schema change on production
-- and runs only after Lars' go. It refuses to run while a non-canonical row
-- exists: such rows are cleaned up first, as a separate step with its own go.
-- Stock on 2026-12-19: 0 rows in usdc_deposits.
-- Idempotent.

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM usdc_deposits WHERE tx_hash !~ '^0x[0-9a-f]{64}$') THEN
        RAISE EXCEPTION 'usdc_deposits holds non-canonical tx_hash rows; clean them up first';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'usdc_deposits_tx_hash_canonical') THEN
        ALTER TABLE usdc_deposits
            ADD CONSTRAINT usdc_deposits_tx_hash_canonical CHECK (tx_hash ~ '^0x[0-9a-f]{64}$');
    END IF;
END
$$;
