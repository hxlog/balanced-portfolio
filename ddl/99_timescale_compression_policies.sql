-- 99: TimescaleDB 压缩治理 —— 恢复压缩策略（compress_after=30 天）并让活跃 chunk 保持未压缩
--
-- 背景（2026-12-27 数据层审计 P1）：
--   1) ddl/87 曾声明过 90 天压缩策略，但 bp_next 的 timescaledb_information.jobs 中
--      没有任何 policy_compression 作业；所有 chunk（含当前活跃 chunk）都是带外手动
--      compress_chunk 压掉的。没有策略意味着新 chunk 永远不会再被自动压缩，而活跃
--      chunk 被压住后，独立 UPDATE（如修正 pct_change 的 `UPDATE ... WHERE symbol=...`
--      —— 命中 (source, adjust) 整段解压 539,780 行）会触发
--      timescaledb.max_tuples_decompressed_per_dml_transaction=100000 报错。
--   2) 本迁移把「活跃 + 30 天内关闭的 chunk 未压缩、更旧的 chunk 压缩」固化为策略：
--        · compress_after = 30 days，大于 ETL 自动重放窗口（BP_ETL_REPLAY_MAX_DAYS=15），
--          保证任何自动重放/补洞落在未压缩 chunk（INSERT ... ON CONFLICT DO UPDATE 与
--          按过滤条件的 UPDATE/DELETE 都不需要解压）；
--        · 策略每小时跑一次，7 张超表的首次运行时间错开 2 分钟（timescaledb 后台
--          worker 上限为 4，避免同刻争抢）；
--        · 注意 compress_after 可以小于 chunk_time_interval（已在 2.28.3 验证）：策略按
--          range_end < now() - compress_after 选 chunk，因此活跃 chunk 永远不压，
--          关闭后的 chunk 满 30 天才压。
--   3) TimescaleDB 2.28.3 已知缺陷规避（升级到 2.29.2+ 前）：
--        · CREATE TABLE AS SELECT * 扫 columnstore chunk 会 SIGSEGV
--          (timescale/timescaledb#10655/#10585)：备份/迁移请用
--          `SET timescaledb.enable_bulk_decompression = off` 或
--          `CREATE TABLE t (LIKE ...); INSERT INTO t SELECT ...`；
--        · CVE-2026-70635（文本字典解压越界读）/ CVE-2026-70633（逆序扫描）影响 <=2.29.1。
--
-- 幂等：可重复执行（策略按表重建、chunk 状态幂等收敛）。仅在 bp_next / bp_next_* 库执行。
-- 建议用 psql 自动提交执行（apply_migration.py 的单事务同样可用，但大 chunk 解压耗时较长）。

DO $$
DECLARE
    spec RECORD;
    chunk_row RECORD;
    v_job_id INT;
    v_offset_min INT := 2;
    v_cutoff TIMESTAMPTZ := now() - INTERVAL '30 days';
BEGIN
    IF current_database() <> 'bp_next'
       AND current_database() NOT LIKE 'bp\_next\_%' ESCAPE '\' THEN
        RAISE EXCEPTION
            'ddl/99_timescale_compression_policies.sql 只能用于 bp_next 或 bp_next_*，当前库: %',
            current_database();
    END IF;

    FOR spec IN
        SELECT * FROM (VALUES
            ('bp_stock_quote_daily',           '30 days'),
            ('bp_etf_quote_daily',             '30 days'),
            ('bp_fund_nav_daily',              '30 days'),
            ('bp_index_quote_daily',           '30 days'),
            ('bp_quote_clean',                 '30 days'),
            ('bp_cffex_contract_daily',        '30 days'),
            ('bp_crypto_futures_snapshot_5m',  '30 days')
        ) AS t(tbl, compress_after)
    LOOP
        IF to_regclass(format('public.%I', spec.tbl)) IS NULL THEN
            RAISE NOTICE 'skip missing table %', spec.tbl;
            CONTINUE;
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM timescaledb_information.hypertables
            WHERE hypertable_schema = 'public' AND hypertable_name = spec.tbl
        ) THEN
            RAISE NOTICE 'skip non-hypertable %', spec.tbl;
            CONTINUE;
        END IF;

        -- 0) 压缩开关兜底（segmentby/orderby 由 87/89 设好，这里不改写）
        IF EXISTS (
            SELECT 1 FROM timescaledb_information.hypertables
            WHERE hypertable_name = spec.tbl AND NOT compression_enabled
        ) THEN
            EXECUTE format('ALTER TABLE public.%I SET (timescaledb.compress)', spec.tbl);
        END IF;

        -- 1) 规范化压缩策略：每表恰好一个，compress_after 按表、每小时跑、首次运行错峰
        FOR v_job_id IN
            SELECT job_id FROM timescaledb_information.jobs
            WHERE hypertable_name = spec.tbl AND proc_name = 'policy_compression'
        LOOP
            PERFORM remove_compression_policy(spec.tbl::regclass, if_exists => TRUE);
        END LOOP;
        PERFORM add_compression_policy(
            spec.tbl::regclass,
            compress_after => spec.compress_after::interval,
            schedule_interval => INTERVAL '1 hour',
            initial_start => date_trunc('minute', now()) + make_interval(mins => v_offset_min),
            if_not_exists => TRUE
        );
        v_offset_min := v_offset_min + 2;

        -- 2) 解压近期 chunk（活跃 chunk + 关闭未满 30 天的 chunk）
        FOR chunk_row IN
            SELECT format('%I.%I', chunk_schema, chunk_name)::regclass AS rel, chunk_name
            FROM timescaledb_information.chunks
            WHERE hypertable_name = spec.tbl
              AND is_compressed
              AND range_end > v_cutoff
            ORDER BY range_start
        LOOP
            PERFORM decompress_chunk(chunk_row.rel, if_compressed => TRUE);
            RAISE NOTICE '%: decompressed recent chunk %', spec.tbl, chunk_row.chunk_name;
        END LOOP;

        -- 3) 压缩已过宽限期的 chunk（幂等：已压缩的跳过）
        FOR chunk_row IN
            SELECT format('%I.%I', chunk_schema, chunk_name)::regclass AS rel, chunk_name
            FROM timescaledb_information.chunks
            WHERE hypertable_name = spec.tbl
              AND NOT is_compressed
              AND range_end <= v_cutoff
            ORDER BY range_start
        LOOP
            PERFORM compress_chunk(chunk_row.rel, if_not_compressed => TRUE);
            RAISE NOTICE '%: compressed old chunk %', spec.tbl, chunk_row.chunk_name;
        END LOOP;
    END LOOP;
END $$;
