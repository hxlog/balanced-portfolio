-- 85: Crypto Futures Total Open Interest, Top-Trader Ratios & Forward Return IC/ICIR
-- Note: bp_crypto_top_ratio_history (76,979+ rows) is NEVER truncated or altered destructively.
-- Idempotent: safe to re-run.

BEGIN;

CREATE TABLE IF NOT EXISTS bp_crypto_oi_daily (
    trade_date                DATE NOT NULL,
    asset                     TEXT NOT NULL,
    exchange                  TEXT NOT NULL DEFAULT 'binance_all',
    oi_contracts              DOUBLE PRECISION,
    oi_notional_usd           DOUBLE PRECISION,
    top_account_ratio         DOUBLE PRECISION,
    top_position_ratio        DOUBLE PRECISION,
    long_short_account_ratio  DOUBLE PRECISION,
    funding_rate_avg          DOUBLE PRECISION,
    close_price               DOUBLE PRECISION,
    source                    TEXT,
    updated_at                TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (trade_date, asset, exchange)
);

CREATE INDEX IF NOT EXISTS idx_crypto_oi_daily_asset_date
    ON bp_crypto_oi_daily (asset, trade_date DESC);

COMMENT ON TABLE bp_crypto_oi_daily IS
    'Binance 永续合约日频未平仓与大户多空比（含 asset=BINANCE_TOTAL 全市场汇总行）';

CREATE TABLE IF NOT EXISTS bp_crypto_factor_ic_daily (
    as_of        DATE NOT NULL,
    asset        TEXT NOT NULL,
    factor_name  TEXT NOT NULL,
    horizon_days INTEGER NOT NULL,
    rank_ic      DOUBLE PRECISION,
    pearson_ic   DOUBLE PRECISION,
    icir         DOUBLE PRECISION,
    t_stat       DOUBLE PRECISION,
    p_value      DOUBLE PRECISION,
    sample_n     INTEGER,
    window_days  INTEGER,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (as_of, asset, factor_name, horizon_days),
    CONSTRAINT ck_crypto_factor_ic_horizon CHECK (horizon_days > 0)
);

CREATE INDEX IF NOT EXISTS idx_crypto_factor_ic_lookup
    ON bp_crypto_factor_ic_daily (asset, horizon_days, as_of DESC);

COMMENT ON TABLE bp_crypto_factor_ic_daily IS
    '加密货币合约因子（大户多空比/OI变化/资金费率）对未来 N 日收益的因果 Rank IC / ICIR 统计';

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_proc WHERE proname = 'bp_set_updated_at') THEN
        DROP TRIGGER IF EXISTS trg_bp_crypto_oi_daily_updated_at ON bp_crypto_oi_daily;
        CREATE TRIGGER trg_bp_crypto_oi_daily_updated_at
            BEFORE UPDATE ON bp_crypto_oi_daily
            FOR EACH ROW EXECUTE FUNCTION bp_set_updated_at();

        DROP TRIGGER IF EXISTS trg_bp_crypto_factor_ic_daily_updated_at ON bp_crypto_factor_ic_daily;
        CREATE TRIGGER trg_bp_crypto_factor_ic_daily_updated_at
            BEFORE UPDATE ON bp_crypto_factor_ic_daily
            FOR EACH ROW EXECUTE FUNCTION bp_set_updated_at();
    END IF;
END $$;

COMMIT;
