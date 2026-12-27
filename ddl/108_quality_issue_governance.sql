-- 108: bp_etl_quality_issue 去重 / 自动解决机制
--
-- 背景（2026-12-27 二次审计 A7）：
--   - record_issues 每次运行都插入新行、没有任何 resolved 机制 → 累计 38,066 行、未解决 7,977 行；
--     其中绝大多数是 sanitize_bars 丢弃的非法候选行（high_lt_close / non_positive_price 等，
--     未持久化）或重复的每日 audit:* 告警；
--   - 增加 resolved_by / resolved_note 审计列；
--   - 对未解决行按 (dataset, symbol, trade_date, kind) 去重：保留最新一行、其余置为 resolved；
--   - 建部分唯一索引（NULLS NOT DISTINCT）使同一 open 问题只保留一条，配合
--     bp_etl/health.py record_issues 的 ON CONFLICT DO NOTHING 幂等写入。
--
-- 幂等：仅 bp_next / bp_next_*。

BEGIN;

DO $$
BEGIN
    IF current_database() <> 'bp_next'
       AND current_database() NOT LIKE 'bp\_next\_%' ESCAPE '\' THEN
        RAISE EXCEPTION
            'ddl/108_quality_issue_governance.sql 只能用于 bp_next 或 bp_next_*，当前库: %',
            current_database();
    END IF;
END $$;

ALTER TABLE public.bp_etl_quality_issue
    ADD COLUMN IF NOT EXISTS resolved_by TEXT,
    ADD COLUMN IF NOT EXISTS resolved_note TEXT;

COMMENT ON COLUMN public.bp_etl_quality_issue.resolved_by IS
    '解决者（auto_resolve / 管理员用户名 / 脚本名）';
COMMENT ON COLUMN public.bp_etl_quality_issue.resolved_note IS
    '解决原因（如 sanitize_dropped: 非法候选行未落库；dedupe: 被更新同键问题取代）';

-- 同键 open 问题去重：保留最新（issue_id 最大）一条，其余标 resolved
WITH ranked AS (
    SELECT issue_id,
           row_number() OVER (
               PARTITION BY dataset, symbol, trade_date, kind
               ORDER BY issue_id DESC
           ) AS rn
      FROM public.bp_etl_quality_issue
     WHERE resolved_at IS NULL
)
UPDATE public.bp_etl_quality_issue q
   SET resolved_at = now(),
       resolved_by = 'auto_resolve',
       resolved_note = 'dedupe: superseded by newer open issue with same key'
  FROM ranked r
 WHERE q.issue_id = r.issue_id
   AND r.rn > 1;

CREATE UNIQUE INDEX IF NOT EXISTS uq_bp_etl_quality_issue_open
    ON public.bp_etl_quality_issue (dataset, symbol, trade_date, kind)
    NULLS NOT DISTINCT
    WHERE resolved_at IS NULL;

INSERT INTO public.schema_migrations (version, filename, notes) VALUES
    ('108', '108_quality_issue_governance.sql', '2026-12-27 A7 质量问题去重与解决机制')
ON CONFLICT (version) DO NOTHING;

COMMIT;
