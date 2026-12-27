-- 89: Put the three large quote/NAV tables into TimescaleDB and make compression
-- actually runnable. This migration refuses to convert a non-empty plain table:
-- import into a new bp_next target must create these hypertables BEFORE loading rows.
-- Apply with psql/autocommit (not wrapped in a single transaction).

DO $$
DECLARE
    spec RECORD;
    is_ht BOOLEAN;
    has_rows BOOLEAN;
BEGIN
    FOR spec IN
        SELECT *
        FROM (VALUES
            ('bp_stock_quote_daily',          'trade_date', 'source, adjust', 'symbol, trade_date DESC',       '180 days'),
            ('bp_fund_nav_daily',             'trade_date', 'source',         'fund_code, trade_date DESC',    '180 days'),
            ('bp_etf_quote_daily',            'trade_date', 'source, adjust', 'etf_code, trade_date DESC',     '180 days'),
            ('bp_index_quote_daily',          'trade_date', 'source, adjust', 'trade_date DESC, symbol',       '365 days'),
            ('bp_quote_clean',                'trade_date', 'source, adjust', 'trade_date DESC, symbol',       '365 days'),
            ('bp_cffex_contract_daily',       'trade_date', 'symbol, variety', 'trade_date DESC',              '365 days'),
            ('bp_crypto_futures_snapshot_5m', 'captured_at','contract_code, provider','captured_at DESC',       '30 days')
        ) AS t(tbl, time_col, seg, ord, chunk_interval)
    LOOP
        IF to_regclass(format('public.%I', spec.tbl)) IS NULL THEN
            RAISE NOTICE 'skip missing table %', spec.tbl;
            CONTINUE;
        END IF;

        SELECT EXISTS (
            SELECT 1 FROM timescaledb_information.hypertables
            WHERE hypertable_schema = 'public' AND hypertable_name = spec.tbl
        ) INTO is_ht;

        EXECUTE format('SELECT EXISTS (SELECT 1 FROM public.%I)', spec.tbl) INTO has_rows;

        IF NOT is_ht THEN
            IF has_rows THEN
                RAISE EXCEPTION
                    'refusing to convert non-empty plain table %: create it as a hypertable on the empty bp_next target before import',
                    spec.tbl;
            END IF;
            EXECUTE format(
                'SELECT create_hypertable(%L, %L, chunk_time_interval => INTERVAL %L, if_not_exists => TRUE)',
                'public.' || spec.tbl, spec.time_col, spec.chunk_interval
            );
        ELSIF NOT has_rows THEN
            EXECUTE format(
                'SELECT set_chunk_time_interval(%L::regclass, INTERVAL %L)',
                'public.' || spec.tbl, spec.chunk_interval
            );
        END IF;

        EXECUTE format(
            'ALTER TABLE public.%I SET (timescaledb.compress, timescaledb.compress_segmentby = %L, timescaledb.compress_orderby = %L)',
            spec.tbl, spec.seg, spec.ord
        );
    END LOOP;
END $$;

-- Compression policies are intentionally not installed or re-enabled here.
-- Enable any compression policy explicitly, per hypertable, after initial migration.

-- Covering indexes for the two main access patterns. On a hypertable the parent index
-- is inherited by every chunk created afterwards.
CREATE INDEX IF NOT EXISTS idx_stock_quote_code_adj_date
    ON bp_stock_quote_daily (symbol, adjust, trade_date DESC);
CREATE INDEX IF NOT EXISTS idx_stock_quote_trade_date_adjust_symbol
    ON bp_stock_quote_daily (trade_date, adjust, symbol);
CREATE INDEX IF NOT EXISTS idx_fund_nav_code_date
    ON bp_fund_nav_daily (fund_code, trade_date DESC);
CREATE INDEX IF NOT EXISTS idx_fund_nav_trade_date
    ON bp_fund_nav_daily (trade_date, fund_code);
