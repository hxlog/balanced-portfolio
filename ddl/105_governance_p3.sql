-- 105: 表治理 P3 —— 迁移台账 / 视图 security_invoker / FK 补齐 / 表注释
--
-- 对应 2026-12-27 二次审计 A7：
--   1) schema_migrations 迁移台账（本库已按序应用 51–104；01–50 为 schema.sql 合并基线）；
--   2) 4 个视图缺 security_invoker（ads.binance_duo_daily / ads.macro_history /
--      ads.macro_latest / bp_crypto_ic_published）→ 全部设置为 security_invoker=true；
--   3) bp_fund_nav_conflict 由 Timescale 自动传播出 54 个指向 chunk 表的外键（_timescaledb_internal._hyper_*）
--      → 删除 chunk 级外键，仅保留 fund_code → bp_fund_master 外键；
--   4) 为加密核心表补齐缺失外键（孤儿预检均为 0）：bp_crypto_funding_history /
--      bp_crypto_top_ratio_history .contract_code → bp_crypto_contract（NOT VALID + VALIDATE）。
--      bp_stock_quote_daily / bp_etf_quote_daily 已启用 columnstore，TimescaleDB 2.28.3 不支持
--      在其上 ADD FOREIGN KEY，故不补（孤儿查询 0，审计说明）；
--   5) 23 张无表注释的表补 COMMENT ON TABLE。
--
-- 幂等：仅 bp_next / bp_next_*。

BEGIN;

DO $$
BEGIN
    IF current_database() <> 'bp_next'
       AND current_database() NOT LIKE 'bp\_next\_%' ESCAPE '\' THEN
        RAISE EXCEPTION
            'ddl/105_governance_p3.sql 只能用于 bp_next 或 bp_next_*，当前库: %',
            current_database();
    END IF;
END $$;

-- 1) 迁移台账
CREATE TABLE IF NOT EXISTS public.schema_migrations (
    version      TEXT PRIMARY KEY,
    filename     TEXT NOT NULL,
    applied_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    checksum     TEXT,
    notes        TEXT
);
COMMENT ON TABLE public.schema_migrations IS
    '数据库迁移台账：01–50 合并于 schema.sql；51+ 每人按编号应用（deploy/deploy.sh 不跑迁移）';
COMMENT ON COLUMN public.schema_migrations.version IS '迁移编号（文件名数字前缀）';
COMMENT ON COLUMN public.schema_migrations.filename IS '迁移文件名';
COMMENT ON COLUMN public.schema_migrations.applied_at IS '记录写入时间';
COMMENT ON COLUMN public.schema_migrations.checksum IS '文件 SHA-256（可选）';
COMMENT ON COLUMN public.schema_migrations.notes IS '备注（如 baseline/二次审计补录）';

INSERT INTO public.schema_migrations (version, filename, notes) VALUES
    ('51', '51_quote_adjust_dimension.sql', '补录：2026-12-27 二次审计台账'),
    ('52', '52_index_valuation_domain.sql', '补录：2026-12-27 二次审计台账'),
    ('53', '53_quote_adjust_pk.sql', '补录：2026-12-27 二次审计台账'),
    ('54', '54_market_valuation_macro.sql', '补录：2026-12-27 二次审计台账'),
    ('55', '55_constituents_funds_quality.sql', '补录：2026-12-27 二次审计台账'),
    ('56', '56_api_tokens.sql', '补录：2026-12-27 二次审计台账'),
    ('57', '57_crypto_futures.sql', '补录：2026-12-27 二次审计台账'),
    ('58', '58_stock_assets.sql', '补录：2026-12-27 二次审计台账'),
    ('59', '59_crypto_provider.sql', '补录：2026-12-27 二次审计台账'),
    ('60', '60_csindex_perf_source.sql', '补录：2026-12-27 二次审计台账'),
    ('61', '61_xueqiu_index_source.sql', '补录：2026-12-27 二次审计台账'),
    ('62', '62_index_industry.sql', '补录：2026-12-27 二次审计台账'),
    ('63', '63_percentile_windows.sql', '补录：2026-12-27 二次审计台账'),
    ('64', '64_index_quote_extremes.sql', '补录：2026-12-27 二次审计台账'),
    ('65', '65_index_fund_scale.sql', '补录：2026-12-27 二次审计台账'),
    ('66', '66_fund_details_health.sql', '补录：2026-12-27 二次审计台账'),
    ('67', '67_market_valuation_index.sql', '补录：2026-12-27 二次审计台账'),
    ('68', '68_fund_nav_risk.sql', '补录：2026-12-27 二次审计台账'),
    ('69', '69_crypto_smart_money.sql', '补录：2026-12-27 二次审计台账'),
    ('70', '70_basket.sql', '补录：2026-12-27 二次审计台账'),
    ('71', '71_stock_quotes.sql', '补录：2026-12-27 二次审计台账'),
    ('72', '72_asset_coverage.sql', '补录：2026-12-27 二次审计台账'),
    ('73', '73_etf_quotes.sql', '补录：2026-12-27 二次审计台账'),
    ('74', '74_sgd_fx.sql', '补录：2026-12-27 二次审计台账'),
    ('75', '75_etl_health.sql', '补录：2026-12-27 二次审计台账'),
    ('76', '76_drop_qfq.sql', '补录：2026-12-27 二次审计台账'),
    ('77', '77_etl_asset_bridge.sql', '补录：2026-12-27 二次审计台账'),
    ('78', '78_basket_demo.sql', '补录：2026-12-27 二次审计台账'),
    ('79', '79_data_freshness.sql', '补录：2026-12-27 二次审计台账'),
    ('80', '80_valuation_latest.sql', '补录：2026-12-27 二次审计台账'),
    ('81', '81_valuation_latest_roe.sql', '补录：2026-12-27 二次审计台账'),
    ('82', '82_market_data_audit.sql', '补录：2026-12-27 二次审计台账'),
    ('83', '83_data_repairs.sql', '补录：2026-12-27 二次审计台账'),
    ('84', '84_admin_settings_and_mvi.sql', '补录：2026-12-27 二次审计台账'),
    ('85', '85_crypto_oi_and_ic.sql', '补录：2026-12-27 二次审计台账'),
    ('86', '86_github_mcp.sql', '补录：2026-12-27 二次审计台账'),
    ('87', '87_timescale_compression.sql', '补录：2026-12-27 二次审计台账'),
    ('88', '88_governance_publication.sql', '补录：2026-12-27 二次审计台账'),
    ('89', '89_timescale_large_tables.sql', '补录：2026-12-27 二次审计台账'),
    ('90', '90_market_governance.sql', '补录：2026-12-27 二次审计台账'),
    ('92', '92_mcp_quota.sql', '补录：2026-12-27 二次审计台账（91 号不存在）'),
    ('93', '93_mcp_authorization.sql', '补录：2026-12-27 二次审计台账'),
    ('94', '94_macro_curves.sql', '补录：2026-12-27 二次审计台账'),
    ('95', '95_tracking_evidence.sql', '补录：2026-12-27 二次审计台账'),
    ('96', '96_mvi_evidence.sql', '补录：2026-12-27 二次审计台账'),
    ('97', '97_fund_catalog.sql', '补录：2026-12-27 二次审计台账'),
    ('98', '98_binance_duo.sql', '补录：2026-12-27 二次审计台账'),
    ('99', '99_timescale_compression_policies.sql', '2026-12-27 数据层审计 P1 应用'),
    ('100', '100_drop_qfq.sql', '2026-12-27 qfq 彻底删除'),
    ('101', '101_fund_tracking_latest_order.sql', '2026-12-27 A2 视图排序修正'),
    ('102', '102_mcp_source_onboarding.sql', '2026-12-27 A1 v3 源与来源政策'),
    ('103', '103_missing_etf_master.sql', '2026-12-27 A2 补 14 只 ETF 主数据'),
    ('104', '104_mvi_v2_published.sql', '2026-12-27 A6 MVI v2 发布视图')
ON CONFLICT (version) DO NOTHING;

-- 2) 视图 security_invoker
DO $$
DECLARE
    vw TEXT;
BEGIN
    FOREACH vw IN ARRAY ARRAY[
        'ads.binance_duo_daily',
        'ads.macro_history',
        'ads.macro_latest',
        'public.bp_crypto_ic_published'
    ]
    LOOP
        IF to_regclass(vw) IS NOT NULL THEN
            EXECUTE format('ALTER VIEW %s SET (security_invoker = true)', vw);
        END IF;
    END LOOP;
END $$;

-- 3) 删除指向超表 bp_fund_nav_daily 的外键（Timescale 会把它传播成 54 个 chunk 级继承约束，
--    导致后续 chunk 压缩/归档失败）；DROP 父约束会级联移除继承子约束，保留 fund_code → bp_fund_master。
DO $$
DECLARE
    rec RECORD;
    dropped INT := 0;
BEGIN
    FOR rec IN
        SELECT conname
          FROM pg_constraint
         WHERE conrelid = 'public.bp_fund_nav_conflict'::regclass
           AND contype = 'f'
           AND conparentid = 0
           AND pg_get_constraintdef(oid) LIKE '%REFERENCES bp_fund_nav_daily%'
    LOOP
        EXECUTE format('ALTER TABLE public.bp_fund_nav_conflict DROP CONSTRAINT %I', rec.conname);
        dropped := dropped + 1;
    END LOOP;
    RAISE NOTICE 'dropped % hypertable-referencing FK(s) on bp_fund_nav_conflict', dropped;
END $$;

-- 4) 补齐外键（孤儿预检均为 0）
--    说明：TimescaleDB 2.28.3 不支持在已启用 columnstore 的超表上 ADD FOREIGN KEY
--    （报 operation not supported on hypertables that have columnstore enabled），
--    因此 bp_stock_quote_daily / bp_etf_quote_daily 无法补 FK；其引用完整性由二次审计
--    的孤儿查询（0）与上述清理规则保障，详见 docs/audit 二次审计。
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_crypto_funding_contract' AND conrelid = 'public.bp_crypto_funding_history'::regclass) THEN
        ALTER TABLE public.bp_crypto_funding_history
            ADD CONSTRAINT fk_crypto_funding_contract
            FOREIGN KEY (contract_code) REFERENCES public.bp_crypto_contract(contract_code) NOT VALID;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_crypto_top_ratio_contract' AND conrelid = 'public.bp_crypto_top_ratio_history'::regclass) THEN
        ALTER TABLE public.bp_crypto_top_ratio_history
            ADD CONSTRAINT fk_crypto_top_ratio_contract
            FOREIGN KEY (contract_code) REFERENCES public.bp_crypto_contract(contract_code) NOT VALID;
    END IF;
END $$;

ALTER TABLE public.bp_crypto_funding_history VALIDATE CONSTRAINT fk_crypto_funding_contract;
ALTER TABLE public.bp_crypto_top_ratio_history VALIDATE CONSTRAINT fk_crypto_top_ratio_contract;

-- 5) 表注释（无注释的 23 张业务表）
COMMENT ON TABLE public.bp_asset_data_status IS '每个配置资产的原始/清洗行情覆盖与最近同步状态（raw_rows/clean_rows 仅由 with_count=True 校准）';
COMMENT ON TABLE public.bp_audit_log IS '管理端/鉴权关键操作审计日志';
COMMENT ON TABLE public.bp_backtest_coverage IS '组合回测覆盖判定（quant/coverage.py 落库：covered_at_start / first_covered_date 等）';
COMMENT ON TABLE public.bp_crypto_corr_daily IS '加密货币滚动相关性日频（4 方法 × 4 窗口 × 4 资产对）';
COMMENT ON TABLE public.bp_crypto_funding_history IS 'Binance 永续合约资金费率历史（8h 事件长表）';
COMMENT ON TABLE public.bp_crypto_meta IS '加密货币看板元数据键值（最近计算时间等）';
COMMENT ON TABLE public.bp_crypto_price_daily IS '加密货币日收盘价（用于相关性/对照）';
COMMENT ON TABLE public.bp_crypto_top_ratio_history IS 'Binance 大户多空账户/持仓比高频历史（只追加，禁止截断）';
COMMENT ON TABLE public.bp_data_quality_log IS '数据质量检查日志';
COMMENT ON TABLE public.bp_data_refresh_run IS '数据刷新运行记录';
COMMENT ON TABLE public.bp_index_constituent IS '指数成分股快照';
COMMENT ON TABLE public.bp_index_master IS '指数主数据（代码/名称/市场/类型/发布商/状态/别名归属）';
COMMENT ON TABLE public.bp_index_percentile IS '指数估值分位（metric × window_key × as_of_date × calc_src）';
COMMENT ON TABLE public.bp_index_quote_extremes IS '指数行情极值（52 周高低等）';
COMMENT ON TABLE public.bp_index_tracker_fund IS '指数-跟踪基金日频快照（AUM 等；跟踪误差基准来源）';
COMMENT ON TABLE public.bp_index_valuation_daily IS '指数估值日频明细（多源 calc_src，is_primary 主口径）';
COMMENT ON TABLE public.bp_index_valuation_series IS '指数估值序列（日频/周频，含 captured_at 供 PIT 审计）';
COMMENT ON TABLE public.bp_macro_series IS '宏观序列定义/目录（旧版）';
COMMENT ON TABLE public.bp_market_valuation_daily IS '全市场估值快照（旧链）';
COMMENT ON TABLE public.bp_portfolio_update_state IS '组合 T-1 自动更新状态（enqueue_ready 巡检）';
COMMENT ON TABLE public.bp_task IS '异步任务队列（回测/ingest/定价等，状态机 pending→running→done/error）';
COMMENT ON TABLE public.bp_user IS '普通用户表（portfolio_limit 等）';
COMMENT ON TABLE public.bp_user_favorite_index IS '用户收藏指数';

COMMIT;
