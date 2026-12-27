-- 98: Binance USD-M 永续 BTCUSDT/ETHUSDT 日频价格与衍生品独立表
-- 幂等：可重复执行；不修改既有原始表。写入由 scripts.sync_binance_duo --apply 在验证 current_database() 后执行。
BEGIN;

CREATE TABLE IF NOT EXISTS public.bp_binance_instrument (
    symbol          text PRIMARY KEY,
    base_asset      text NOT NULL,
    quote_asset     text NOT NULL,
    market_type     text NOT NULL DEFAULT 'USD_M_PERPETUAL',
    status          text NOT NULL DEFAULT 'TRADING',
    listed_on       date NOT NULL,
    first_seen_at   timestamptz NOT NULL DEFAULT now(),
    last_seen_at    timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_bp_binance_instrument_symbol
        CHECK (symbol IN ('BTCUSDT', 'ETHUSDT')),
    CONSTRAINT ck_bp_binance_instrument_asset
        CHECK ((symbol = 'BTCUSDT' AND base_asset = 'BTC')
            OR (symbol = 'ETHUSDT' AND base_asset = 'ETH')),
    CONSTRAINT ck_bp_binance_instrument_quote
        CHECK (quote_asset = 'USDT'),
    CONSTRAINT ck_bp_binance_instrument_market
        CHECK (market_type = 'USD_M_PERPETUAL'),
    CONSTRAINT ck_bp_binance_instrument_status
        CHECK (status = 'TRADING'),
    CONSTRAINT uq_bp_binance_instrument_asset
        UNIQUE (base_asset, quote_asset, market_type)
);

COMMENT ON TABLE public.bp_binance_instrument IS
    'Binance USD-M 永续合约标的登记表（仅 BTCUSDT/ETHUSDT）';
COMMENT ON COLUMN public.bp_binance_instrument.symbol IS '交易对代码，仅允许 BTCUSDT/ETHUSDT';
COMMENT ON COLUMN public.bp_binance_instrument.base_asset IS '基础资产代码（BTC/ETH）';
COMMENT ON COLUMN public.bp_binance_instrument.quote_asset IS '计价资产，固定 USDT';
COMMENT ON COLUMN public.bp_binance_instrument.market_type IS '市场类型，固定 USD_M_PERPETUAL';
COMMENT ON COLUMN public.bp_binance_instrument.status IS '合约状态，固定 TRADING';
COMMENT ON COLUMN public.bp_binance_instrument.listed_on IS '合约上线 UTC 日期';
COMMENT ON COLUMN public.bp_binance_instrument.first_seen_at IS '首次写入数据库时间';
COMMENT ON COLUMN public.bp_binance_instrument.last_seen_at IS '最近一次观测/写入时间';

INSERT INTO public.bp_binance_instrument
    (symbol, base_asset, quote_asset, market_type, status, listed_on)
VALUES
    ('BTCUSDT', 'BTC', 'USDT', 'USD_M_PERPETUAL', 'TRADING', DATE '2019-09-08'),
    ('ETHUSDT', 'ETH', 'USDT', 'USD_M_PERPETUAL', 'TRADING', DATE '2019-11-27')
ON CONFLICT (symbol) DO NOTHING;

CREATE TABLE IF NOT EXISTS public.bp_binance_day (
    symbol                    text NOT NULL,
    trade_date                date NOT NULL,
    open_price                numeric,
    high_price                numeric,
    low_price                 numeric,
    close                     numeric,
    volume_base               numeric,
    quote_volume_usdt         numeric,
    taker_buy_base            numeric,
    taker_sell_base           numeric,
    taker_buy_quote_usdt      numeric,
    taker_ratio               numeric,
    oi_units                  numeric,
    oi_usdt                   numeric,
    global_accounts           numeric,
    top_accounts              numeric,
    top_positions             numeric,
    funding_rate              numeric,
    metrics_at                timestamptz,
    metrics_first_at          timestamptz,
    metrics_last_at           timestamptz,
    samples                   integer,
    expected_samples          integer,
    gap_count                 integer,
    metrics_taker_vol_ratio   numeric,
    complete                  boolean NOT NULL DEFAULT false,
    source                    text NOT NULL,
    metrics_source            text,
    klines_source             text,
    funding_source            text,
    metrics_sha256            text,
    klines_sha256             text,
    record_revision           integer NOT NULL DEFAULT 1,
    observed_at               timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_bp_binance_day PRIMARY KEY (symbol, trade_date),
    CONSTRAINT fk_bp_binance_day_symbol
        FOREIGN KEY (symbol) REFERENCES public.bp_binance_instrument(symbol)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT ck_bp_binance_day_symbol
        CHECK (symbol IN ('BTCUSDT', 'ETHUSDT')),
    CONSTRAINT ck_bp_binance_day_date
        CHECK (trade_date >= DATE '2019-01-01'),
    CONSTRAINT ck_bp_binance_day_prices CHECK (
        (open_price IS NULL OR open_price > 0)
        AND (high_price IS NULL OR high_price > 0)
        AND (low_price IS NULL OR low_price > 0)
        AND (close IS NULL OR close > 0)
    ),
    CONSTRAINT ck_bp_binance_day_volumes CHECK (
        (volume_base IS NULL OR volume_base >= 0)
        AND (quote_volume_usdt IS NULL OR quote_volume_usdt >= 0)
        AND (taker_buy_base IS NULL OR taker_buy_base >= 0)
        AND (taker_sell_base IS NULL OR taker_sell_base >= 0)
        AND (taker_buy_quote_usdt IS NULL OR taker_buy_quote_usdt >= 0)
        AND (taker_ratio IS NULL OR taker_ratio >= 0)
    ),
    CONSTRAINT ck_bp_binance_day_derivatives CHECK (
        (oi_units IS NULL OR oi_units >= 0)
        AND (oi_usdt IS NULL OR oi_usdt >= 0)
        AND (global_accounts IS NULL OR global_accounts >= 0)
        AND (top_accounts IS NULL OR top_accounts >= 0)
        AND (top_positions IS NULL OR top_positions >= 0)
        AND (metrics_taker_vol_ratio IS NULL OR metrics_taker_vol_ratio >= 0)
    ),
    CONSTRAINT ck_bp_binance_day_sample_scope CHECK (
        (samples IS NULL OR samples >= 0)
        AND (expected_samples IS NULL OR expected_samples > 0)
        AND (gap_count IS NULL OR gap_count >= 0)
        AND record_revision > 0
    ),
    CONSTRAINT ck_bp_binance_day_source
        CHECK (length(btrim(source)) > 0),
    CONSTRAINT ck_bp_binance_day_complete CHECK (
        complete IS FALSE OR (
            close IS NOT NULL
            AND taker_ratio IS NOT NULL
            AND oi_units IS NOT NULL
            AND oi_usdt IS NOT NULL
            AND global_accounts IS NOT NULL
            AND top_accounts IS NOT NULL
            AND top_positions IS NOT NULL
            AND metrics_at IS NOT NULL
            AND samples = 288
            AND expected_samples = 288
            AND gap_count = 0
            AND (metrics_at AT TIME ZONE 'UTC')::time = TIME '23:55:00'
        )
    )
);

CREATE INDEX IF NOT EXISTS ix_bp_binance_day_trade_date
    ON public.bp_binance_day (trade_date);

COMMENT ON TABLE public.bp_binance_day IS
    'Binance USD-M 永续 BTCUSDT/ETHUSDT 日频价格与衍生品观测表；缺失写 NULL，不补零、不估算';
COMMENT ON COLUMN public.bp_binance_day.symbol IS '交易对代码（BTCUSDT/ETHUSDT）';
COMMENT ON COLUMN public.bp_binance_day.trade_date IS 'UTC 交易日';
COMMENT ON COLUMN public.bp_binance_day.open_price IS 'UTC 日线开盘价';
COMMENT ON COLUMN public.bp_binance_day.high_price IS 'UTC 日线最高价';
COMMENT ON COLUMN public.bp_binance_day.low_price IS 'UTC 日线最低价';
COMMENT ON COLUMN public.bp_binance_day.close IS 'UTC 日线收盘价（仅完整日线）';
COMMENT ON COLUMN public.bp_binance_day.volume_base IS 'UTC 日线基础资产成交量（币本位，非 USDT）';
COMMENT ON COLUMN public.bp_binance_day.quote_volume_usdt IS 'UTC 日线 USDT 成交额';
COMMENT ON COLUMN public.bp_binance_day.taker_buy_base IS 'UTC 日线主动买入基础资产量（币本位）';
COMMENT ON COLUMN public.bp_binance_day.taker_sell_base IS 'UTC 日线主动卖出基础资产量（total - taker_buy_base）';
COMMENT ON COLUMN public.bp_binance_day.taker_buy_quote_usdt IS 'UTC 日线主动买入 USDT 成交额';
COMMENT ON COLUMN public.bp_binance_day.taker_ratio IS '完整日主动买入/卖出基础资产量比 = taker_buy_base / (total - taker_buy_base)；分母<=0 时 NULL';
COMMENT ON COLUMN public.bp_binance_day.oi_units IS '所选时点未平仓合约基础资产量（币本位，不可跨币种加总）';
COMMENT ON COLUMN public.bp_binance_day.oi_usdt IS '所选时点未平仓合约 USDT 名义价值';
COMMENT ON COLUMN public.bp_binance_day.global_accounts IS '全市场账户多空比（count_long_short_ratio）';
COMMENT ON COLUMN public.bp_binance_day.top_accounts IS '大户账户多空比（count_toptrader_long_short_ratio）';
COMMENT ON COLUMN public.bp_binance_day.top_positions IS '大户持仓多空比（sum_toptrader_long_short_ratio）';
COMMENT ON COLUMN public.bp_binance_day.funding_rate IS '可选：UTC 当日资金费率均值；无观测为 NULL，不补零';
COMMENT ON COLUMN public.bp_binance_day.metrics_at IS '所选最后一个核心字段完整的 5 分钟 UTC 时点（完整日应为 23:55:00）';
COMMENT ON COLUMN public.bp_binance_day.metrics_first_at IS '当日原始 5 分钟观测最早时点';
COMMENT ON COLUMN public.bp_binance_day.metrics_last_at IS '当日原始 5 分钟观测最晚时点';
COMMENT ON COLUMN public.bp_binance_day.samples IS '当日原始 5 分钟样本数（288 为完整）';
COMMENT ON COLUMN public.bp_binance_day.expected_samples IS '完整 UTC 日应有时点数（固定 288）';
COMMENT ON COLUMN public.bp_binance_day.gap_count IS '5 分钟时点缺口数 = max(0, expected_samples - samples)';
COMMENT ON COLUMN public.bp_binance_day.metrics_taker_vol_ratio IS 'metrics 最后 5 分钟主动买卖量比（瞬时值，不作完整日 taker_ratio）';
COMMENT ON COLUMN public.bp_binance_day.complete IS '是否完整日（价格、完整日 taker、核心 metrics 均有效且 23:55 无缺口）';
COMMENT ON COLUMN public.bp_binance_day.source IS '组合来源标识，例如 metrics_archive+klines_monthly_archive';
COMMENT ON COLUMN public.bp_binance_day.metrics_source IS '衍生品指标来源：archive/rest';
COMMENT ON COLUMN public.bp_binance_day.klines_source IS '价格与成交来源：monthly_archive/daily_archive/fapi_klines';
COMMENT ON COLUMN public.bp_binance_day.funding_source IS '资金费率来源（可选）';
COMMENT ON COLUMN public.bp_binance_day.metrics_sha256 IS 'metrics 原始响应或 REST 各端点响应哈希的组合 SHA-256';
COMMENT ON COLUMN public.bp_binance_day.klines_sha256 IS 'K 线原始 zip/JSON 响应体 SHA-256';
COMMENT ON COLUMN public.bp_binance_day.record_revision IS '记录修订号，冲突更新且内容变化时递增，幂等重放不变';
COMMENT ON COLUMN public.bp_binance_day.observed_at IS '数据源观测时间（来自缓存 captured_at 或本次抓取）';

CREATE SCHEMA IF NOT EXISTS ads;

CREATE OR REPLACE VIEW ads.binance_duo_daily AS
SELECT
    trade_date,
    COUNT(*)::integer AS instrument_count,
    TRUE AS complete,
    SUM(oi_usdt) AS total_oi_usdt,
    SUM(quote_volume_usdt) AS total_quote_volume_usdt,
    SUM(taker_buy_quote_usdt) AS total_taker_buy_quote_usdt
FROM public.bp_binance_day
WHERE symbol IN ('BTCUSDT', 'ETHUSDT')
GROUP BY trade_date
HAVING COUNT(*) = 2 AND BOOL_AND(complete);

COMMENT ON VIEW ads.binance_duo_daily IS
    'BTCUSDT/ETHUSDT 日对齐 USDT 汇总视图；仅两标的当日 complete=true 才输出，且不汇总币本位数量';
COMMENT ON COLUMN ads.binance_duo_daily.trade_date IS 'UTC 交易日';
COMMENT ON COLUMN ads.binance_duo_daily.instrument_count IS '当日完整标的数（固定 2）';
COMMENT ON COLUMN ads.binance_duo_daily.complete IS '两标的当日均完整时为 true（视图仅输出 true 行）';
COMMENT ON COLUMN ads.binance_duo_daily.total_oi_usdt IS '两标的未平仓 USDT 名义价值合计';
COMMENT ON COLUMN ads.binance_duo_daily.total_quote_volume_usdt IS '两标的 USDT 成交额合计';
COMMENT ON COLUMN ads.binance_duo_daily.total_taker_buy_quote_usdt IS '两标的主动买入 USDT 成交额合计';

COMMIT;
