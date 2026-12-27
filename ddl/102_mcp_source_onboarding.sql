-- 102: MCP / 公开 API 数据源与来源政策对齐（v3 行情源入册 + bp_source_policy 补齐）
--
-- 背景（2026-12-27 数据层审计 A1）：
--   1) bp_data_source 只有旧链 source（stock_sina/etf_tx/...）与 etl_a_stock/etl_hk_stock/etl_etf
--      桥接行，缺 bp_etl 实际写入 bp_stock_quote_daily / bp_etf_quote_daily / bp_fund_nav_daily 的
--      v3 source（tencent_qt / sina_kline / tencent_kline / em_kline(:anchored) / sina_hk_kline
--      / tencent_hk_kline(:ratio) / sina_hk_kline:anchored / sina_etf_kline(:factor) /
--      tencent_etf_kline(:ratio) / em_rankhandler / em_lsjz / em_pingzhongdata）。
--      MCP 行情查询 `JOIN bp_data_source` 会把这些行全部过滤掉 → 股票/ETF/基金净值工具空结果。
--   2) bp_source_policy 仅有 macro_rates 8 行，其余数据集默认拒绝 → 14 个 MCP 工具中 13 个不可用，
--      /crypto DuoBoard 也被 binance_duo 策略拦截、/cffex 指数来源回退静态白名单。
--
-- 口径：
--   · 只补「数据源元数据 + 已复核来源政策」，不改动任何行情行。
--   · is_backup 沿用 bp_etl/registry.py 的锚定源/回退源划分（锚定源 false；回退与派生源
--     :anchored / :ratio / :factor 为 true，logical_source 指向 etl_* / bp_fund_nav 逻辑组）。
--     注意 MCP 查询只看 is_enabled + 显式 policy + 源优先级，不再用 is_backup 排除回退源：
--     v3 的 bfq/hfq 历史按区间落在不同 source（如 600519 bfq: sina_kline →2026-11-13、
--     tencent_qt 2026-11-16→），排除回退/历史源会直接丢历史。
--   · allow_web=TRUE：均为站点已公开展示的公开市场数据（/cffex、/crypto DuoBoard、公开 API）。
--   · allow_mcp：MCP 工具覆盖的数据集 TRUE；binance_duo 仅站点展示、MCP 暂不暴露加密（FALSE）。
--   · 显式排除 cn_index_xueqiu（不在 index_quote 政策内）与全部旧链股票/ETF source。
--   · macro_rates 8 行已存在，本迁移不触碰。
--
-- 幂等：bp_data_source 按 code upsert；bp_source_policy 按 (dataset, source) upsert，
-- reviewed_at 仅在已有值为空时写入。仅 bp_next / bp_next_*。

BEGIN;

DO $$
BEGIN
    IF current_database() <> 'bp_next'
       AND current_database() NOT LIKE 'bp\_next\_%' ESCAPE '\' THEN
        RAISE EXCEPTION
            'ddl/102_mcp_source_onboarding.sql 只能用于 bp_next 或 bp_next_*，当前库: %',
            current_database();
    END IF;
END $$;

-- 1) v3 行情源入册（bp_etl 写入的真实 source 名）
INSERT INTO public.bp_data_source (
    code, description, akshare_func, asset_class, has_volume, supports_date_range,
    symbol_hint, is_enabled, vendor, logical_source, is_backup, is_addable
) VALUES
    -- A 股（dataset a_stock）
    ('tencent_qt', '腾讯实时行情批量快照（A股/ETF 不复权，bp_etl a_stock/etf bfq 锚定源）', '', 'stock', true, false, '600036', true, '腾讯', 'etl_a_stock', false, false),
    ('sina_kline', '新浪 A 股日线（bp_etl a_stock hfq 锚定源；bfq 历史区间）', '', 'stock', true, true, '600036', true, '新浪', 'etl_a_stock', false, false),
    ('tencent_kline', '腾讯 A 股/ETF K 线（bp_etl bfq 回退源）', '', 'stock', true, true, '600036', true, '腾讯', 'etl_a_stock', true, false),
    ('em_kline', '东方财富 K 线（bp_etl 回退源，经 relay 通道）', '', 'stock', true, true, '600036', true, '东方财富', 'etl_a_stock', true, false),
    ('em_kline:anchored', '东方财富 K 线重锚到锚定源基准（bp_etl fallback anchored）', '', 'stock', true, true, '600036', true, '东方财富', 'etl_a_stock', true, false),
    -- 港股（dataset hk_stock）
    ('sina_hk_kline', '新浪港股日线（bp_etl hk_stock bfq 锚定源）', '', 'stock', true, true, '00700', true, '新浪', 'etl_hk_stock', false, false),
    ('tencent_hk_kline', '腾讯港股 K 线（bp_etl hk_stock hfq 锚定源；bfq 长历史）', '', 'stock', true, true, '00700', true, '腾讯', 'etl_hk_stock', false, false),
    ('sina_hk_kline:anchored', '新浪港股 hfq 重锚到腾讯锚定基准（bp_etl）', '', 'stock', true, true, '00700', true, '新浪', 'etl_hk_stock', true, false),
    ('tencent_hk_kline:ratio', '腾讯港股 hfq/bfq 比值外推（bp_etl，锚定同基准）', '', 'stock', true, true, '00700', true, '腾讯', 'etl_hk_stock', true, false),
    -- 场内基金（dataset etf）
    ('sina_fund_list', '新浪基金列表（bp_etf_master 主数据源）', '', 'etf', false, false, '510300', true, '新浪', 'etl_etf', false, false),
    ('tencent_etf_kline', '腾讯 ETF/LOF K 线（bp_etl etf hfq 锚定源）', '', 'etf', true, true, '510300', true, '腾讯', 'etl_etf', false, false),
    ('sina_etf_kline', '新浪 ETF/LOF 日线（bp_etl etf bfq 历史区间）', '', 'etf', true, true, '510300', true, '新浪', 'etl_etf', false, false),
    ('sina_etf_kline:factor', '新浪 ETF 复权因子 × 锚定比例（bp_etl etf hfq 回退源）', '', 'etf', true, true, '510300', true, '新浪', 'etl_etf', true, false),
    ('tencent_etf_kline:ratio', '腾讯 ETF hfq/bfq 比值外推（bp_etl etf hfq 回退源）', '', 'etf', true, true, '510300', true, '腾讯', 'etl_etf', true, false),
    -- 公募基金净值（dataset fund_nav）
    ('em_rankhandler', '东方财富基金净值排行（bp_etl fund_nav 锚定源）', '', 'fund', false, true, '000001', true, '东方财富', 'bp_fund_nav', false, false),
    ('em_lsjz', '东方财富基金历史净值（bp_etl fund_nav 回退/历史源）', '', 'fund', false, true, '000001', true, '东方财富', 'bp_fund_nav', true, false),
    ('em_pingzhongdata', '东方财富基金 pingzhongdata 历史净值（旧链历史源）', '', 'fund', false, true, '000001', true, '东方财富', 'bp_fund_nav', true, false)
ON CONFLICT (code) DO UPDATE SET
    description = EXCLUDED.description,
    akshare_func = EXCLUDED.akshare_func,
    asset_class = EXCLUDED.asset_class,
    has_volume = EXCLUDED.has_volume,
    supports_date_range = EXCLUDED.supports_date_range,
    symbol_hint = EXCLUDED.symbol_hint,
    is_enabled = EXCLUDED.is_enabled,
    vendor = EXCLUDED.vendor,
    logical_source = EXCLUDED.logical_source,
    is_backup = EXCLUDED.is_backup,
    is_addable = EXCLUDED.is_addable,
    updated_at = now();

-- 2) 来源政策（web/MCP 精确 dataset/source 键；默认拒绝）
INSERT INTO public.bp_source_policy (dataset, source, allow_web, allow_mcp, reviewed_at, notes) VALUES
    ('stock_master', 'bp_stock_master', true, true, now(), 'A 股主数据（bp_stock_master）'),
    ('stock_quote', 'tencent_qt', true, true, now(), 'A 股不复权实时批量（bfq 锚定源）'),
    ('stock_quote', 'sina_kline', true, true, now(), 'A 股新浪日线（hfq 锚定源 + bfq 历史）'),
    ('stock_quote', 'tencent_kline', true, true, now(), 'A 股腾讯 K 线（bfq 回退/历史）'),
    ('stock_quote', 'em_kline', true, true, now(), 'A 股东方财富 K 线（回退源）'),
    ('stock_quote', 'em_kline:anchored', true, true, now(), 'A 股东方财富 K 线重锚（回退源）'),
    ('stock_quote', 'sina_hk_kline', true, true, now(), '港股新浪日线（bfq 锚定源）'),
    ('stock_quote', 'tencent_hk_kline', true, true, now(), '港股腾讯 K 线（hfq 锚定源）'),
    ('stock_quote', 'tencent_hk_kline:ratio', true, true, now(), '港股腾讯 hfq 比值外推（回退源）'),
    ('stock_quote', 'sina_hk_kline:anchored', true, true, now(), '港股新浪 hfq 重锚（回退源）'),
    ('etf_master', 'sina_fund_list', true, true, now(), 'ETF/LOF 主数据（新浪基金列表）'),
    ('etf_quote', 'tencent_qt', true, true, now(), 'ETF 不复权实时批量（bfq 锚定源）'),
    ('etf_quote', 'tencent_etf_kline', true, true, now(), 'ETF 腾讯 K 线（hfq 锚定源）'),
    ('etf_quote', 'sina_etf_kline', true, true, now(), 'ETF 新浪日线（bfq 历史）'),
    ('etf_quote', 'sina_etf_kline:factor', true, true, now(), 'ETF 新浪复权因子（hfq 回退源）'),
    ('etf_quote', 'tencent_etf_kline:ratio', true, true, now(), 'ETF 腾讯 hfq 比值外推（回退源）'),
    ('etf_quote', 'em_kline', true, true, now(), 'ETF 东方财富 K 线（回退源）'),
    ('fund_master', 'bp_fund_master', true, true, now(), '公募基金主数据（bp_fund_master）'),
    ('fund_nav', 'em_rankhandler', true, true, now(), '基金净值排行（日更锚定源）'),
    ('fund_nav', 'em_lsjz', true, true, now(), '基金历史净值（回退/历史源）'),
    ('fund_nav', 'em_pingzhongdata', true, true, now(), '基金 pingzhongdata 历史净值（旧链历史源）'),
    ('fund_performance', 'bp_fund_performance', true, true, now(), '基金阶段业绩（bp_fund_performance）'),
    ('fund_tracking', 'csindex_perf', true, true, now(), '跟踪误差证据（ads.fund_tracking_latest，中证基准）'),
    ('index_master', 'bp_index_master', true, true, now(), '指数主数据（bp_index_master）'),
    ('index_quote', 'csindex_perf', true, true, now(), '中证官网指数日线（首选）'),
    ('index_quote', 'cni_index', true, true, now(), '国证指数官网日线'),
    ('index_quote', 'cn_index_em', true, true, now(), '东财指数日线'),
    ('index_quote', 'cn_index_sina', true, true, now(), '新浪指数日线（长历史）'),
    ('index_quote', 'cn_index_tx', true, true, now(), '腾讯指数日线（短历史）'),
    ('index_valuation', 'pingan_index', true, true, now(), '平安证券指数估值（bp_index_valuation_latest.calc_src）'),
    ('index_valuation', 'csindex_value', true, true, now(), '中证官网估值文件（calc_src）'),
    ('index_valuation', 'csindex_perf', true, true, now(), '中证行情派生估值序列（calc_src）'),
    ('cffex_futures', 'cffex', true, true, now(), '中金所股指期货日行情'),
    ('cffex_basis', 'cffex', true, true, now(), '中金所股指期货基差（期货 + 挂钩指数同交易日）'),
    ('mvi_published', 'bp_mvi_published', true, true, now(), '日频 MVI 已审批发布视图（门禁通过才写入）'),
    ('binance_duo', 'binance_vision', true, false, now(), 'Binance Vision 日频 metrics（/crypto DuoBoard；MCP 暂不暴露加密）')
ON CONFLICT (dataset, source) DO UPDATE SET
    allow_web = EXCLUDED.allow_web,
    allow_mcp = EXCLUDED.allow_mcp,
    reviewed_at = COALESCE(public.bp_source_policy.reviewed_at, EXCLUDED.reviewed_at),
    notes = EXCLUDED.notes;

COMMIT;
