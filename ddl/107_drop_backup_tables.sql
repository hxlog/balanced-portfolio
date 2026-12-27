-- 107: 清理 2026-12-27 修复期备份表（验证完成后 DROP）+ 补录 106 迁移台账
--
-- 前提核验（2026-12-27 二次审计）：
--   - qfq 数据大表备份 CSV 已落盘服务器 /root/qfq_backup_20261227/
--     （bp_stock_quote_daily_qfq.csv.gz 427MB / bp_etf_quote_daily_qfq.csv.gz 52MB /
--      bp_index_quote_daily_qfq.csv.gz 1.1MB），qfq 删除已由 ddl/100 完成且全站清零；
--   - 雪球错位重抓 489,314 行（311 symbols，0 周末）与 csindex 伪行/980001 撞号清理已复核；
--   - 下列 11 张 *_bak_20261227 表仅为修复期临时备份，不含运行期依赖。
--
-- 幂等：DROP TABLE IF EXISTS。仅 bp_next / bp_next_*。

BEGIN;

DO $$
BEGIN
    IF current_database() <> 'bp_next'
       AND current_database() NOT LIKE 'bp\_next\_%' ESCAPE '\' THEN
        RAISE EXCEPTION
            'ddl/107_drop_backup_tables.sql 只能用于 bp_next 或 bp_next_*，当前库: %',
            current_database();
    END IF;
END $$;

DROP TABLE IF EXISTS public.bp_index_quote_xq_bak_20261227;
DROP TABLE IF EXISTS public.bp_index_quote_csidx_wknd_bak_20261227;
DROP TABLE IF EXISTS public.bp_index_quote_csidx_980001_bak_20261227;
DROP TABLE IF EXISTS public.bp_asset_coverage_qfq_bak_20261227;
DROP TABLE IF EXISTS public.bp_etl_backlog_qfq_bak_20261227;
DROP TABLE IF EXISTS public.bp_etl_dataset_state_qfq_bak_20261227;
DROP TABLE IF EXISTS public.bp_etl_run_qfq_bak_20261227;
DROP TABLE IF EXISTS public.bp_index_config_qfq_bak_20261227;
DROP TABLE IF EXISTS public.bp_qfq_anchor_bak_20261227;
DROP TABLE IF EXISTS public.bp_qfq_state_bak_20261227;
DROP TABLE IF EXISTS public.bp_stock_master_qfq_bak_20261227;

INSERT INTO public.schema_migrations (version, filename, notes) VALUES
    ('106', '106_column_comments.sql', '2026-12-27 A7 列注释回填（scripts/backfill_db_comments.py --emit-sql 生成；709 列）'),
    ('107', '107_drop_backup_tables.sql', '2026-12-27 A7 清理 11 张修复期备份表')
ON CONFLICT (version) DO NOTHING;

COMMIT;
