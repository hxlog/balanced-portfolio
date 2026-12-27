-- 88: Explicit publication boundary for daily MVI and crypto factor research.
-- Additive only; safe on an existing database and on a clean bp_next target.
-- Public readers use bp_mvi_published / bp_crypto_ic_published, never research tables directly.

BEGIN;

ALTER TABLE bp_mvi_daily
    ADD COLUMN IF NOT EXISTS validation JSONB,
    ADD COLUMN IF NOT EXISTS label_matured_at DATE;

COMMENT ON COLUMN bp_mvi_daily.validation IS
    '样本外检验证据：passed/method_version/benchmark/horizon_days=252/as_of/n/rank_ic/icir（以及可选分块置信区间）';
COMMENT ON COLUMN bp_mvi_daily.label_matured_at IS
    '该评分对应标签完全成熟、可用于检验的日期；研究表行不得被视为已发布';

CREATE TABLE IF NOT EXISTS bp_mvi_publication (
    method_version TEXT PRIMARY KEY,
    validation     JSONB NOT NULL,
    status         TEXT NOT NULL DEFAULT 'research'
                   CHECK (status IN ('research', 'approved', 'revoked')),
    approved_by    TEXT,
    approved_at    TIMESTAMPTZ,
    revoked_at     TIMESTAMPTZ,
    notes          TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE bp_mvi_publication IS
    'MVI 方法版本的发布审批记录；只有 status=approved 且 validation.passed=true 的版本可被公开读取';

CREATE OR REPLACE VIEW bp_mvi_published AS
SELECT d.trade_date,
       d.mvi,
       d.valuation_score,
       d.risk_score,
       d.regime,
       d.method_version,
       p.validation
  FROM bp_mvi_daily d
  JOIN bp_mvi_publication p USING (method_version)
 WHERE p.status = 'approved'
   AND p.validation->>'passed' = 'true'
   AND p.validation->>'method_version' = d.method_version;

COMMENT ON VIEW bp_mvi_published IS
    '唯一公开 MVI 视图：未过检验、未审批或已撤销的方法版本一律不返回';

ALTER TABLE bp_crypto_oi_daily
    ADD COLUMN IF NOT EXISTS contracts_covered INTEGER,
    ADD COLUMN IF NOT EXISTS contracts_total INTEGER,
    ADD COLUMN IF NOT EXISTS coverage_ratio DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS method_version TEXT;

COMMENT ON COLUMN bp_crypto_oi_daily.contracts_covered IS
    '汇总时点实际纳入的 USDT 永续合约数；BINANCE_TOTAL 必须同时记录分母';
COMMENT ON COLUMN bp_crypto_oi_daily.contracts_total IS
    '汇总时点可列举的 Binance USDT 永续合约总数';
COMMENT ON COLUMN bp_crypto_oi_daily.coverage_ratio IS
    'contracts_covered / contracts_total，仅用于披露覆盖程度，不得用 0 填缺口';

ALTER TABLE bp_crypto_factor_ic_daily
    ADD COLUMN IF NOT EXISTS label_matured_at DATE,
    ADD COLUMN IF NOT EXISTS is_published BOOLEAN NOT NULL DEFAULT FALSE;

COMMENT ON COLUMN bp_crypto_factor_ic_daily.label_matured_at IS
    '前瞻收益标签成熟日；只有已成熟的标签可进入 IC/ICIR';
COMMENT ON COLUMN bp_crypto_factor_ic_daily.is_published IS
    '通过研究复核并允许在公开看板展示；默认 FALSE';

CREATE OR REPLACE VIEW bp_crypto_ic_published AS
SELECT as_of,
       asset,
       factor_name,
       horizon_days,
       rank_ic,
       pearson_ic,
       icir,
       t_stat,
       p_value,
       sample_n,
       window_days,
       label_matured_at,
       updated_at
  FROM bp_crypto_factor_ic_daily
 WHERE is_published = TRUE
   AND label_matured_at IS NOT NULL
   AND label_matured_at <= CURRENT_DATE;

COMMENT ON VIEW bp_crypto_ic_published IS
    '公开加密因子检验视图：仅发布已复核且标签已成熟的 IC/ICIR';

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_proc WHERE proname = 'bp_set_updated_at') THEN
        DROP TRIGGER IF EXISTS trg_bp_mvi_publication_updated_at ON bp_mvi_publication;
        CREATE TRIGGER trg_bp_mvi_publication_updated_at
            BEFORE UPDATE ON bp_mvi_publication
            FOR EACH ROW EXECUTE FUNCTION bp_set_updated_at();
    END IF;
END $$;

COMMIT;
