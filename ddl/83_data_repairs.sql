-- 83: Targeted data repairs, index alias/retirement, 2027 CN trading calendar,
-- portfolio defaults, and mutual fund benchmark column.
-- Idempotent: safe to re-run against live PostgreSQL 18 / TimescaleDB.

BEGIN;

-- ---------------------------------------------------------------------
-- 1) Purge poisoned cn_index_em quotes (90.* Eastmoney board vs 2.* CSI)
--    a) Explicit corrupted index codes
--    b) Any symbol where >= 50% of overlapping dates with csindex_perf /
--       cni_index deviate > 30% (entire series is wrong board)
--    c) Individual overlapping dates deviating > 30% from csindex_perf / cni_index
-- ---------------------------------------------------------------------
CREATE TEMP TABLE _bad_em_symbols ON COMMIT DROP AS
SELECT a.symbol
FROM bp_index_quote_daily a
JOIN bp_index_quote_daily b
  ON a.symbol = b.symbol
 AND a.trade_date = b.trade_date
 AND a.adjust = b.adjust
WHERE a.source = 'cn_index_em'
  AND b.source IN ('csindex_perf', 'cni_index')
GROUP BY a.symbol
HAVING (
    count(*) FILTER (WHERE abs(a.close - b.close) / NULLIF(b.close, 0) > 0.30)::float
    / NULLIF(count(*), 0)
) >= 0.50;

INSERT INTO _bad_em_symbols (symbol)
VALUES ('931743'), ('931790'), ('930914'), ('932456'), ('980030'), ('980017')
ON CONFLICT DO NOTHING;

-- Purge entire cn_index_em series for systematically wrong symbols
DELETE FROM bp_index_quote_daily q
WHERE q.source = 'cn_index_em'
  AND q.symbol IN (SELECT DISTINCT symbol FROM _bad_em_symbols);

-- Purge any remaining single-day cn_index_em outliers deviating > 30%
WITH outlier_rows AS (
    SELECT DISTINCT a.symbol, a.trade_date, a.adjust
    FROM bp_index_quote_daily a
    JOIN bp_index_quote_daily b
      ON a.symbol = b.symbol
     AND a.trade_date = b.trade_date
     AND a.adjust = b.adjust
    WHERE a.source = 'cn_index_em'
      AND b.source IN ('csindex_perf', 'cni_index')
      AND abs(a.close - b.close) / NULLIF(b.close, 0) > 0.30
)
DELETE FROM bp_index_quote_daily q
USING outlier_rows o
WHERE q.source = 'cn_index_em'
  AND q.symbol = o.symbol
  AND q.trade_date = o.trade_date
  AND q.adjust = o.adjust;

-- Purge corrupted cn_index_em rows from bp_quote_clean as well
DELETE FROM bp_quote_clean qc
WHERE qc.source = 'cn_index_em'
  AND qc.symbol IN (SELECT DISTINCT symbol FROM _bad_em_symbols);

-- Delete corrupt bp_fund_risk rows with tracking_error_1y > 30 so M2 recomputes cleanly
DELETE FROM bp_fund_risk
WHERE tracking_error_1y > 30;

-- ---------------------------------------------------------------------
-- 2) Index alias mapping & permanently unavailable index retirement
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bp_index_alias (
    alias_code     TEXT PRIMARY KEY,
    canonical_code TEXT NOT NULL REFERENCES bp_index_master(index_code) ON DELETE CASCADE,
    exchange       TEXT,
    note           TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE bp_index_alias IS '指数跨市场/双编码规范化映射表（alias_code -> canonical_code）';

INSERT INTO bp_index_alias (alias_code, canonical_code, exchange, note)
VALUES
    ('399300',     '000300',   'SZ',     '沪深300深交所代码映射上交所主代码'),
    ('399905',     '000905',   'SZ',     '中证500深交所代码映射上交所主代码'),
    ('399852',     '000852',   'SZ',     '中证1000深交所代码映射上交所主代码'),
    ('399985',     '000985',   'SZ',     '中证全指深交所代码映射上交所主代码'),
    ('SAIBOVESPA', 'IBOVESPA', 'GLOBAL', '巴西IBOVESPA指数重复代码映射')
ON CONFLICT (alias_code) DO UPDATE SET
    canonical_code = EXCLUDED.canonical_code,
    exchange       = EXCLUDED.exchange,
    note           = EXCLUDED.note;

ALTER TABLE bp_index_master
    ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'active';

ALTER TABLE bp_index_master DROP CONSTRAINT IF EXISTS ck_index_master_status;
ALTER TABLE bp_index_master ADD CONSTRAINT ck_index_master_status
    CHECK (status IN ('active', 'retired', 'suspended'));

WITH retired_codes(code) AS (
    VALUES
        ('721638'), ('SGASIATECP'), ('SGEMASIAUP'), ('SGESHAU'),
        ('FIGPCSP006'), ('HSBBAC'), ('FAG'), ('FIMCI'),
        ('CZC000201'), ('DCEDCESMFI'), ('FI888888'), ('FIGPCCH003'),
        ('FIWISAUNT'), ('INESC'), ('SPGOGUP'), ('TPX'), ('VN30')
)
UPDATE bp_index_master m
SET is_active  = FALSE,
    is_tracked = FALSE,
    status     = 'retired',
    updated_at = now()
FROM retired_codes r
WHERE m.index_code = r.code;

WITH retired_codes(code) AS (
    VALUES
        ('721638'), ('SGASIATECP'), ('SGEMASIAUP'), ('SGESHAU'),
        ('FIGPCSP006'), ('HSBBAC'), ('FAG'), ('FIMCI'),
        ('CZC000201'), ('DCEDCESMFI'), ('FI888888'), ('FIGPCCH003'),
        ('FIWISAUNT'), ('INESC'), ('SPGOGUP'), ('TPX'), ('VN30')
)
UPDATE bp_index_config c
SET is_deleted    = 1,
    is_selectable = FALSE,
    updated_at    = now()
FROM retired_codes r
WHERE c.symbol = r.code;

WITH retired_codes(code) AS (
    VALUES
        ('721638'), ('SGASIATECP'), ('SGEMASIAUP'), ('SGESHAU'),
        ('FIGPCSP006'), ('HSBBAC'), ('FAG'), ('FIMCI'),
        ('CZC000201'), ('DCEDCESMFI'), ('FI888888'), ('FIGPCCH003'),
        ('FIWISAUNT'), ('INESC'), ('SPGOGUP'), ('TPX'), ('VN30')
)
UPDATE bp_index_quote_health h
SET status     = 'retired',
    checked_at = now()
FROM retired_codes r
WHERE h.symbol = r.code;

-- ---------------------------------------------------------------------
-- 3) Fix 2027 China A-Share Trading Calendar (国办发明电〔2026〕10号)
--    19 holiday weekdays:
--      元旦: 01-01
--      春节: 02-05 (除夕), 02-08..02-12
--      清明: 04-05
--      劳动节: 05-03..05-05
--      端午: 06-09
--      中秋: 09-15
--      国庆: 10-01, 10-04..10-07
--    Makeup weekends (01-31, 02-14, 05-08, 09-26, 10-09) remain non-trading.
-- ---------------------------------------------------------------------
INSERT INTO bp_trading_calendar (market, cal_date, is_trading, confidence, note)
SELECT
    'CN',
    gs::date,
    CASE
        WHEN EXTRACT(ISODOW FROM gs)::int >= 6 THEN FALSE
        WHEN gs::date = ANY (ARRAY[
            DATE '2027-01-01',
            DATE '2027-02-05',
            DATE '2027-02-08', DATE '2027-02-09', DATE '2027-02-10',
            DATE '2027-02-11', DATE '2027-02-12',
            DATE '2027-04-05',
            DATE '2027-05-03', DATE '2027-05-04', DATE '2027-05-05',
            DATE '2027-06-09',
            DATE '2027-09-15',
            DATE '2027-10-01',
            DATE '2027-10-04', DATE '2027-10-05', DATE '2027-10-06', DATE '2027-10-07'
        ]) THEN FALSE
        ELSE TRUE
    END,
    'official',
    '国办发明电〔2026〕10号'
FROM generate_series(DATE '2027-01-01', DATE '2027-12-31', INTERVAL '1 day') AS gs
ON CONFLICT (market, cal_date) DO UPDATE SET
    is_trading = EXCLUDED.is_trading,
    confidence = EXCLUDED.confidence,
    note       = EXCLUDED.note,
    updated_at = now();

-- ---------------------------------------------------------------------
-- 4) Reset stuck portfolios (25, 26, 27, 44) & set default risk_free_rate = 0.015
-- ---------------------------------------------------------------------
UPDATE bp_portfolio
SET status     = 'error',
    error      = '迁移重置卡死任务，请重算',
    updated_at = now()
WHERE portfolio_id IN (25, 26, 27, 44)
  AND status = 'running';

ALTER TABLE bp_portfolio
    ALTER COLUMN risk_free_rate SET DEFAULT 0.015000;

-- Restore qfq availability on etl_a_stock config rows (bp_quote_clean stays hfq)
UPDATE bp_index_config
SET adjust_modes = ARRAY['bfq', 'qfq', 'hfq']::TEXT[],
    updated_at   = now()
WHERE source = 'etl_a_stock'
  AND is_deleted = 0
  AND NOT ('qfq' = ANY(adjust_modes));

COMMENT ON COLUMN bp_index_config.adjust_modes IS
    '抓取口径（A股个股支持 bfq/qfq/hfq；回测与清洗默认 hfq）';

-- ---------------------------------------------------------------------
-- 5) Mutual fund benchmark column
-- ---------------------------------------------------------------------
ALTER TABLE bp_fund_master
    ADD COLUMN IF NOT EXISTS benchmark TEXT;

COMMENT ON COLUMN bp_fund_master.benchmark IS '基金业绩比较基准';

COMMIT;
