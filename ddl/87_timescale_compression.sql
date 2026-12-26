-- 87: TimescaleDB Hypertable Compression Policies & Covering Indexes
-- Note: Do NOT wrap CONCURRENTLY or add_compression_policy in a single transaction block.
-- Idempotent: safe to re-run.

-- 1) Enable compression & add 90-day compression policies on all 4 hypertables
DO $$
BEGIN
    -- bp_quote_clean
    IF EXISTS (
        SELECT 1 FROM timescaledb_information.hypertables
        WHERE hypertable_name = 'bp_quote_clean' AND NOT compression_enabled
    ) THEN
        EXECUTE 'ALTER TABLE bp_quote_clean SET (
            timescaledb.compress,
            timescaledb.compress_segmentby = ''symbol, source, adjust'',
            timescaledb.compress_orderby = ''trade_date DESC''
        )';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM timescaledb_information.jobs
        WHERE hypertable_name = 'bp_quote_clean' AND proc_name = 'policy_compression'
    ) THEN
        PERFORM add_compression_policy('bp_quote_clean', INTERVAL '90 days', if_not_exists => TRUE);
    END IF;

    -- bp_index_quote_daily
    IF EXISTS (
        SELECT 1 FROM timescaledb_information.hypertables
        WHERE hypertable_name = 'bp_index_quote_daily' AND NOT compression_enabled
    ) THEN
        EXECUTE 'ALTER TABLE bp_index_quote_daily SET (
            timescaledb.compress,
            timescaledb.compress_segmentby = ''symbol, source, adjust'',
            timescaledb.compress_orderby = ''trade_date DESC''
        )';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM timescaledb_information.jobs
        WHERE hypertable_name = 'bp_index_quote_daily' AND proc_name = 'policy_compression'
    ) THEN
        PERFORM add_compression_policy('bp_index_quote_daily', INTERVAL '90 days', if_not_exists => TRUE);
    END IF;

    -- bp_cffex_contract_daily
    IF EXISTS (
        SELECT 1 FROM timescaledb_information.hypertables
        WHERE hypertable_name = 'bp_cffex_contract_daily' AND NOT compression_enabled
    ) THEN
        EXECUTE 'ALTER TABLE bp_cffex_contract_daily SET (
            timescaledb.compress,
            timescaledb.compress_segmentby = ''symbol, variety'',
            timescaledb.compress_orderby = ''trade_date DESC''
        )';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM timescaledb_information.jobs
        WHERE hypertable_name = 'bp_cffex_contract_daily' AND proc_name = 'policy_compression'
    ) THEN
        PERFORM add_compression_policy('bp_cffex_contract_daily', INTERVAL '90 days', if_not_exists => TRUE);
    END IF;

    -- bp_crypto_futures_snapshot_5m
    IF EXISTS (
        SELECT 1 FROM timescaledb_information.hypertables
        WHERE hypertable_name = 'bp_crypto_futures_snapshot_5m' AND NOT compression_enabled
    ) THEN
        EXECUTE 'ALTER TABLE bp_crypto_futures_snapshot_5m SET (
            timescaledb.compress,
            timescaledb.compress_segmentby = ''contract_code, provider'',
            timescaledb.compress_orderby = ''captured_at DESC''
        )';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM timescaledb_information.jobs
        WHERE hypertable_name = 'bp_crypto_futures_snapshot_5m' AND proc_name = 'policy_compression'
    ) THEN
        PERFORM add_compression_policy('bp_crypto_futures_snapshot_5m', INTERVAL '90 days', if_not_exists => TRUE);
    END IF;
END $$;

-- 2) Covering composite indexes for fast MCP & valuation queries on 40M/34M-row tables
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_stock_quote_code_adj_date
    ON bp_stock_quote_daily (symbol, adjust, trade_date DESC);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_fund_nav_code_date
    ON bp_fund_nav_daily (fund_code, trade_date DESC);
