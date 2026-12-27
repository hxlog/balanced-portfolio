-- ============================================================================
-- 109_dataset_lineage_seed.sql
-- 数据集物理血缘元数据种子（bp_dataset_lineage，ddl/90 建表，此前为空表）。
-- 供 /data-dictionary 的「数据血缘」区块与治理审计读取；幂等（唯一索引 ON CONFLICT DO NOTHING）。
-- 仅允许在 bp_next / bp_next_* 库执行。
-- ============================================================================

BEGIN;

DO $$
BEGIN
    IF current_database() <> 'bp_next'
       AND current_database() NOT LIKE 'bp\_next\_%' ESCAPE '\' THEN
        RAISE EXCEPTION
            'ddl/109_dataset_lineage_seed.sql 只能用于 bp_next 或 bp_next_*，当前库: %',
            current_database();
    END IF;
END $$;

INSERT INTO public.bp_dataset_lineage (
    dataset, source_schema, source_table, target_schema, target_table,
    relation_kind, method_version, notes
) VALUES
    ('a_stock', 'public', 'bp_stock_quote_daily', NULL, NULL, 'source_physical', 'etl_v3',
     'A 股日线行情（tencent_qt / sina_kline；bfq 与 hfq）'),
    ('a_stock', 'public', 'bp_stock_quote_daily', 'public', 'bp_quote_clean', 'quote_to_clean', 'clean_v3',
     '回测主口径 hfq；清洗面板：交易日历对齐、内部缺口线性插值、收益率重算'),
    ('hk_stock', 'public', 'bp_stock_quote_daily', NULL, NULL, 'source_physical', 'etl_v3',
     '港股日线（sina_hk_kline / tencent_hk_kline）'),
    ('hk_stock', 'public', 'bp_stock_quote_daily', 'public', 'bp_quote_clean', 'quote_to_clean', 'clean_v3',
     '按当日 fx_sina 折算人民币后写入 bp_quote_clean（审计列 fx_rate）'),
    ('etf', 'public', 'bp_etf_quote_daily', NULL, NULL, 'source_physical', 'etl_v3',
     '场内 ETF 日线（tencent_qt / tencent_kline / sina_etf_kline 及 :factor/:ratio 派生源）'),
    ('etf', 'public', 'bp_etf_quote_daily', 'public', 'bp_quote_clean', 'quote_to_clean', 'clean_v3',
     '回测用 hfq 口径，与 a_stock 共用同一清洗层'),
    ('fund_nav', 'public', 'bp_fund_nav_daily', NULL, NULL, 'source_physical', 'etl_v3',
     '公募基金净值（em_rankhandler / em_lsjz）'),
    ('fund_nav', 'public', 'bp_fund_nav_daily', 'public', 'bp_quote_clean', 'nav_to_clean', 'clean_v3',
     '进入回测资产池的基金净值'),
    ('index_quotes', 'public', 'bp_index_quote_daily', NULL, NULL, 'source_physical', 'legacy_multi',
     '指数点位（csindex_perf / cni_index / cn_index_em / cn_index_sina / cn_index_tx，bfq 原币）'),
    ('index_valuation', 'public', 'bp_index_valuation_daily', NULL, NULL, 'source_physical', 'valuation_v1',
     '指数估值日频明细（多源 calc_src，is_primary 主口径；分位见 bp_index_percentile）'),
    ('index_valuation', 'public', 'bp_index_quote_daily', 'public', 'bp_index_valuation_daily', 'clean_to_valuation', 'valuation_v1',
     '指数点位同口径对齐（同日收盘）'),
    ('mvi_daily', 'public', 'bp_index_valuation_daily', 'public', 'bp_mvi_daily', 'clean_to_valuation', 'mvi_daily_v2',
     '4 只宽基 PE(TTM) 756 日滚动分位均值 + 250 日乖离/120 日涨幅风险分 → 机会 MVI；门禁达标写 bp_mvi_publication（公开只读 bp_mvi_published）'),
    ('fund_tracking', 'public', 'bp_fund_nav_daily', 'ads', 'fund_tracking_latest', 'clean_to_tracking', 'tracking_v1',
     '基金净值 vs 比较基准 → 跟踪误差证据（bp_tracking_evidence → ads.fund_tracking_latest 已审阅视图）'),
    ('cffex', 'public', 'bp_cffex_contract_daily', NULL, NULL, 'source_physical', 'cffex_zip',
     '中金所股指期货日线（官网 ZIP/XML；基差见 bp_cffex_premium_daily）'),
    ('crypto_oi', 'public', 'bp_binance_day', NULL, NULL, 'source_physical', 'crypto_oi_daily_v1',
     'Binance Vision 日频 metrics/klines（USD-M 永续，UTC 完整日）'),
    ('crypto_oi', 'public', 'bp_binance_day', 'public', 'bp_crypto_oi_daily', 'clean_to_valuation', 'crypto_oi_daily_v1',
     'BTC/ETH 日频 OI 与大户多空比；BINANCE_TOTAL 来自 snapshot_5m 日终（>=22:00 UTC）名义额求和'),
    ('crypto_factor_ic', 'public', 'bp_crypto_oi_daily', 'public', 'bp_crypto_factor_ic_daily', 'clean_to_valuation', 'crypto_oi_daily_v1',
     '非重叠 3/7/14/30 UTC 日前瞻 Rank IC / ICIR 研究表；公开读取仅经 bp_crypto_ic_published'),
    ('macro_rates', 'public', 'bp_macro_observation', NULL, NULL, 'source_physical', 'macro_v1',
     '宏观利率/利差版本化观测（PIT）；公开只读 ads.macro_latest / ads.macro_history 并按 bp_source_policy 过滤')
ON CONFLICT (dataset, source_schema, source_table, target_schema, target_table, relation_kind, method_version)
DO NOTHING;

INSERT INTO public.schema_migrations (version, filename, notes)
VALUES ('109', '109_dataset_lineage_seed.sql', '血缘元数据种子（/data-dictionary）')
ON CONFLICT (version) DO NOTHING;

COMMIT;
