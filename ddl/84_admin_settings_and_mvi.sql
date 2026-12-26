-- 84: Admin Global Settings (default_risk_free_rate = 1.5%) & Daily MVI Table (bp_mvi_daily)
-- Note: bp_market_valuation_daily (ddl/54) is preserved untouched for board-level PE/PB.
--       bp_market_valuation_index (ddl/67) is preserved for backward compatibility.
-- Idempotent: safe to re-run.

BEGIN;

CREATE TABLE IF NOT EXISTS bp_admin_settings (
    key         TEXT PRIMARY KEY,
    value       JSONB NOT NULL,
    description TEXT,
    updated_by  BIGINT REFERENCES bp_user(user_id) ON DELETE SET NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE bp_admin_settings IS '全站管理员全局配置（如默认无风险利率）';

INSERT INTO bp_admin_settings (key, value, description)
VALUES (
    'default_risk_free_rate',
    '{"rate": 0.015}'::jsonb,
    '默认无风险利率（年化，如 0.015 = 1.5%）'
)
ON CONFLICT (key) DO NOTHING;

CREATE TABLE IF NOT EXISTS bp_mvi_daily (
    trade_date      DATE PRIMARY KEY,
    mvi             NUMERIC(6,2) NOT NULL,
    valuation_score NUMERIC(6,2),
    risk_score      NUMERIC(6,2),
    regime          TEXT NOT NULL,
    factors         JSONB,
    weights         JSONB,
    ic_val_1y       NUMERIC(8,4),
    ic_risk_1y      NUMERIC(8,4),
    ic_mvi_1y       NUMERIC(8,4),
    icir_1y         NUMERIC(8,4),
    lookback_days   INTEGER,
    method_version  TEXT NOT NULL DEFAULT 'v2_daily',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_bp_mvi_daily_range CHECK (mvi >= 0 AND mvi <= 100),
    CONSTRAINT ck_bp_mvi_daily_val   CHECK (valuation_score IS NULL OR (valuation_score >= 0 AND valuation_score <= 100)),
    CONSTRAINT ck_bp_mvi_daily_risk  CHECK (risk_score IS NULL OR (risk_score >= 0 AND risk_score <= 100))
);

CREATE INDEX IF NOT EXISTS idx_bp_mvi_daily_date ON bp_mvi_daily (trade_date DESC);

COMMENT ON TABLE bp_mvi_daily IS
    '日频市场估值指数 MVI（0=极度低估/最左，100=极度高估/最右）+ 估值分/风险分 + 滚动 1Y Rank IC/ICIR';

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_proc WHERE proname = 'bp_set_updated_at') THEN
        DROP TRIGGER IF EXISTS trg_bp_admin_settings_updated_at ON bp_admin_settings;
        CREATE TRIGGER trg_bp_admin_settings_updated_at
            BEFORE UPDATE ON bp_admin_settings
            FOR EACH ROW EXECUTE FUNCTION bp_set_updated_at();

        DROP TRIGGER IF EXISTS trg_bp_mvi_daily_updated_at ON bp_mvi_daily;
        CREATE TRIGGER trg_bp_mvi_daily_updated_at
            BEFORE UPDATE ON bp_mvi_daily
            FOR EACH ROW EXECUTE FUNCTION bp_set_updated_at();
    END IF;
END $$;

COMMIT;
