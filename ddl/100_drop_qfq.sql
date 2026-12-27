-- 100: 彻底删除 qfq（前复权）—— 代码/枚举/数据/元数据表全部清零
--
-- 背景（2026-12-27 产品拍板）：
--   产品与数据层只保留 bfq（不复权）/ hfq（后复权），qfq 不再提供任何入口。
--   ddl/76 曾把 qfq 标记为「逻辑停用、历史行只读保留」；本迁移改为彻底删除：
--     1) 行情表 adjust='qfq' 行（bp_stock_quote_daily / bp_etf_quote_daily /
--        bp_index_quote_daily / bp_quote_clean）物理清理；
--     2) ETL/覆盖元数据中的 qfq 行清理（bp_etl_backlog / bp_etl_dataset_state /
--        bp_etl_run / bp_asset_coverage）；
--     3) bp_index_config.adjust / adjust_modes 与 bp_stock_master.adjust_modes
--        去除 qfq，默认值与约束收敛到 bfq/hfq；
--     4) 删除本地 qfq 流水线元数据表 bp_qfq_state / bp_qfq_anchor（先删子表）。
--
-- 备份（生产 bp_next 于 2026-12-27 执行前完成）：
--   - 行情行：/root/qfq_backup_20261227/{bp_stock_quote_daily,bp_etf_quote_daily,bp_index_quote_daily}_qfq.csv.gz
--     （psql COPY ... TO STDOUT，会话 SET timescaledb.enable_bulk_decompression = off）
--   - 元数据备份表（CREATE TABLE (LIKE) + INSERT ... SELECT）：
--     bp_qfq_state_bak_20261227 / bp_qfq_anchor_bak_20261227 /
--     bp_asset_coverage_qfq_bak_20261227 / bp_etl_dataset_state_qfq_bak_20261227 /
--     bp_etl_backlog_qfq_bak_20261227 / bp_etl_run_qfq_bak_20261227 /
--     bp_index_config_qfq_bak_20261227 / bp_stock_master_qfq_bak_20261227
--
-- 幂等：可重复执行（DELETE/UPDATE 在清理后为 no-op；DROP TABLE IF EXISTS 安全）。
-- 仅在 bp_next / bp_next_* 库执行。
-- 注意：压缩 chunk 上大范围 DML 需在同一事务内放开解压上限（TimescaleDB 2.28.3）。

BEGIN;

DO $$
BEGIN
    IF current_database() <> 'bp_next'
       AND current_database() NOT LIKE 'bp\_next\_%' ESCAPE '\' THEN
        RAISE EXCEPTION
            'ddl/100_drop_qfq.sql 只能用于 bp_next 或 bp_next_*，当前库: %',
            current_database();
    END IF;
END $$;

SET LOCAL timescaledb.max_tuples_decompressed_per_dml_transaction = 0;

-- 1) ETL / 覆盖元数据清理
DELETE FROM public.bp_etl_backlog WHERE adjust = 'qfq';
DELETE FROM public.bp_etl_dataset_state WHERE adjust = 'qfq';
DELETE FROM public.bp_etl_run WHERE detail->>'adjust' = 'qfq';
DELETE FROM public.bp_asset_coverage WHERE adjust = 'qfq';

-- 2) 配置 / 主数据口径收敛
UPDATE public.bp_index_config
SET adjust_modes = array_remove(COALESCE(adjust_modes, ARRAY[]::text[]), 'qfq'),
    updated_at = now()
WHERE 'qfq' = ANY(COALESCE(adjust_modes, ARRAY[]::text[]));

UPDATE public.bp_index_config
SET adjust = 'bfq',
    updated_at = now()
WHERE adjust = 'qfq';

-- bp_stock_master 含 5 位港股代码（历史 NOT VALID 约束不校验存量行，但 UPDATE 会触发重检）；
-- 临时摘下 NOT VALID 的 code 约束，完成 adjust_modes 清理后原样恢复（仍为 NOT VALID）。
ALTER TABLE public.bp_stock_master DROP CONSTRAINT IF EXISTS bp_stock_master_code_chk;
UPDATE public.bp_stock_master
SET adjust_modes = array_remove(COALESCE(adjust_modes, ARRAY[]::text[]), 'qfq'),
    updated_at = now()
WHERE 'qfq' = ANY(COALESCE(adjust_modes, ARRAY[]::text[]));
ALTER TABLE public.bp_stock_master
    ADD CONSTRAINT bp_stock_master_code_chk CHECK (stock_code ~ '^[0-9]{6}$') NOT VALID;

ALTER TABLE public.bp_stock_master
    ALTER COLUMN adjust_modes SET DEFAULT ARRAY['bfq', 'hfq']::text[];

COMMENT ON COLUMN public.bp_stock_master.adjust_modes
    IS '可用复权模式列表（单位：无，文本数组；默认包含 bfq/hfq 两口径）';
COMMENT ON COLUMN public.bp_index_config.adjust_modes
    IS '抓取口径（bfq/hfq；qfq 已于 100 号迁移彻底删除）';

-- 3) 行情 / 清洗表 qfq 行清理
DELETE FROM public.bp_stock_quote_daily WHERE adjust = 'qfq';
DELETE FROM public.bp_etf_quote_daily WHERE adjust = 'qfq';
DELETE FROM public.bp_index_quote_daily WHERE adjust = 'qfq';
DELETE FROM public.bp_quote_clean WHERE adjust = 'qfq';

-- 4) CHECK 约束收敛到 bfq/hfq（幂等：先删后建）
ALTER TABLE public.bp_index_config DROP CONSTRAINT IF EXISTS ck_config_adjust;
ALTER TABLE public.bp_index_config
    ADD CONSTRAINT ck_config_adjust CHECK (adjust = ANY (ARRAY['bfq'::text, 'hfq'::text]));
ALTER TABLE public.bp_index_config DROP CONSTRAINT IF EXISTS ck_config_adjust_modes;
ALTER TABLE public.bp_index_config
    ADD CONSTRAINT ck_config_adjust_modes CHECK (adjust_modes <@ ARRAY['bfq'::text, 'hfq'::text]);

ALTER TABLE public.bp_portfolio_asset DROP CONSTRAINT IF EXISTS ck_asset_adjust;
ALTER TABLE public.bp_portfolio_asset
    ADD CONSTRAINT ck_asset_adjust CHECK (adjust = ANY (ARRAY['bfq'::text, 'hfq'::text]));

ALTER TABLE public.bp_index_quote_daily DROP CONSTRAINT IF EXISTS ck_quote_adjust;
ALTER TABLE public.bp_index_quote_daily
    ADD CONSTRAINT ck_quote_adjust CHECK (adjust = ANY (ARRAY['bfq'::text, 'hfq'::text]));

ALTER TABLE public.bp_quote_clean DROP CONSTRAINT IF EXISTS ck_clean_adjust;
ALTER TABLE public.bp_quote_clean
    ADD CONSTRAINT ck_clean_adjust CHECK (adjust = ANY (ARRAY['bfq'::text, 'hfq'::text]));

-- 5) 删除本地 qfq 锚点 / 状态表（先子表再父表）
DROP TABLE IF EXISTS public.bp_qfq_state;
DROP TABLE IF EXISTS public.bp_qfq_anchor;

COMMIT;
