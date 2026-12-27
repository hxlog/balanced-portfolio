-- 96: 日频 MVI 研究证据、版本主键与严格发布边界（在 ddl/88 之后执行）。
-- 仅允许新库 bp_next 或 bp_next_*；不触碰旧 postgres 生产库。
-- 保留既有研究数据：不删除 bp_mvi_daily / bp_mvi_publication 行；
-- 对无法满足新证据链的旧批准记录做撤销（status='revoked'）而非删除。
-- 公开读取只允许 bp_mvi_published；后台研究证据永远不自动变成批准。

DO $$
BEGIN
    IF current_database() <> 'bp_next'
       AND current_database() NOT LIKE 'bp\_next\_%' ESCAPE '\' THEN
        RAISE EXCEPTION
            'ddl/96_mvi_evidence.sql 只能用于 bp_next 或 bp_next_*，当前库: %',
            current_database();
    END IF;
END $$;

BEGIN;

-- 安全解析 JSONB 有限数值：字符串、NaN、Infinity 一律返回 NULL。
CREATE OR REPLACE FUNCTION bp_mvi_json_number(v jsonb)
RETURNS numeric
LANGUAGE sql
IMMUTABLE
AS $$
    SELECT CASE
        WHEN jsonb_typeof(v) = 'number'
         AND (v #>> '{}') ~ '^-?[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?$'
        THEN (v #>> '{}')::numeric
        ELSE NULL
    END
$$;

COMMENT ON FUNCTION bp_mvi_json_number(jsonb) IS
    'MVI 发布证据：仅解析有限 JSON number，拒绝字符串/NaN/Infinity';

-- ---------------------------------------------------------------------------
-- 1) bp_mvi_daily：版本联合主键 + 证据哈希
-- ---------------------------------------------------------------------------
ALTER TABLE bp_mvi_daily
    ADD COLUMN IF NOT EXISTS validation JSONB,
    ADD COLUMN IF NOT EXISTS label_matured_at DATE,
    ADD COLUMN IF NOT EXISTS evidence_hash TEXT;

COMMENT ON COLUMN bp_mvi_daily.validation IS
    '日频 MVI 研究证据：passed/method_version/benchmark/horizon_days=252/as_of/n/rank_ic/icir/分块与 bootstrap/coverage/retrospective';
COMMENT ON COLUMN bp_mvi_daily.label_matured_at IS
    '该评分对应 +252 交易日标签的成熟日；未成熟为 NULL，不伪造';
COMMENT ON COLUMN bp_mvi_daily.evidence_hash IS
    '冻结 validation 的 SHA-256；管理员批准时 publication.evidence_hash 必须复制此值';

DO $$
DECLARE
    pk_name TEXT;
BEGIN
    SELECT c.conname
      INTO pk_name
      FROM pg_constraint c
      JOIN pg_class t ON t.oid = c.conrelid
      JOIN pg_namespace n ON n.oid = t.relnamespace
     WHERE t.relname = 'bp_mvi_daily'
       AND n.nspname = current_schema()
       AND c.contype = 'p'
     LIMIT 1;
    IF pk_name IS NOT NULL THEN
        EXECUTE format('ALTER TABLE bp_mvi_daily DROP CONSTRAINT %I', pk_name);
    END IF;
    ALTER TABLE bp_mvi_daily
        ADD CONSTRAINT bp_mvi_daily_pkey
        PRIMARY KEY (trade_date, method_version);
END $$;

CREATE INDEX IF NOT EXISTS idx_bp_mvi_daily_version_date
    ON bp_mvi_daily (method_version, trade_date DESC);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
          FROM pg_constraint
         WHERE conname = 'ck_bp_mvi_daily_evidence_hash'
           AND conrelid = 'bp_mvi_daily'::regclass
    ) THEN
        ALTER TABLE bp_mvi_daily
            ADD CONSTRAINT ck_bp_mvi_daily_evidence_hash
            CHECK (
                evidence_hash IS NULL
                OR evidence_hash ~ '^[0-9a-f]{64}$'
            ) NOT VALID;
    END IF;
END $$;

-- ---------------------------------------------------------------------------
-- 2) 审批联动：证据哈希、审批字段约束、单批准版本
-- ---------------------------------------------------------------------------
ALTER TABLE bp_mvi_publication
    ADD COLUMN IF NOT EXISTS evidence_hash TEXT;

COMMENT ON COLUMN bp_mvi_publication.evidence_hash IS
    '被批准 evidence 的 SHA-256；必须与 bp_mvi_daily.evidence_hash 一致，审批人需核对后写入';

-- 旧批准记录没有证据哈希/审批人/审批时间，无法满足严格发布边界：撤销并保留留痕。
UPDATE bp_mvi_publication
   SET status = 'revoked',
       revoked_at = COALESCE(revoked_at, now()),
       updated_at = now(),
       notes = trim(both ' ' from
           COALESCE(notes, '') ||
           ' 96: legacy approval without evidence_hash/approver revoked')
 WHERE status = 'approved'
   AND (
       evidence_hash IS NULL
       OR approved_by IS NULL
       OR btrim(approved_by) = ''
       OR approved_at IS NULL
   );

-- 若历史存在多个已批准版本，只保留最新一个，其余撤销（不删除）。
WITH ranked AS (
    SELECT method_version,
           row_number() OVER (
               ORDER BY approved_at DESC NULLS LAST, updated_at DESC
           ) AS rn
      FROM bp_mvi_publication
     WHERE status = 'approved'
)
UPDATE bp_mvi_publication p
   SET status = 'revoked',
       revoked_at = COALESCE(p.revoked_at, now()),
       updated_at = now(),
       notes = trim(both ' ' from
           COALESCE(p.notes, '') ||
           ' 96: duplicate approved MVI version revoked')
  FROM ranked r
 WHERE p.method_version = r.method_version
   AND r.rn > 1;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
          FROM pg_constraint
         WHERE conname = 'ck_bp_mvi_publication_approved_link'
           AND conrelid = 'bp_mvi_publication'::regclass
    ) THEN
        ALTER TABLE bp_mvi_publication
            ADD CONSTRAINT ck_bp_mvi_publication_approved_link
            CHECK (
                status <> 'approved'
                OR (
                    approved_by IS NOT NULL
                    AND btrim(approved_by) <> ''
                    AND approved_at IS NOT NULL
                    AND revoked_at IS NULL
                    AND evidence_hash IS NOT NULL
                    AND evidence_hash ~ '^[0-9a-f]{64}$'
                )
            ) NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1
          FROM pg_constraint
         WHERE conname = 'ck_bp_mvi_publication_revoked_at'
           AND conrelid = 'bp_mvi_publication'::regclass
    ) THEN
        ALTER TABLE bp_mvi_publication
            ADD CONSTRAINT ck_bp_mvi_publication_revoked_at
            CHECK (
                status <> 'revoked'
                OR revoked_at IS NOT NULL
            ) NOT VALID;
    END IF;
END $$;

-- 同一时刻最多一个已批准方法版本。
CREATE UNIQUE INDEX IF NOT EXISTS uq_bp_mvi_publication_single_approved
    ON bp_mvi_publication (status)
    WHERE status = 'approved';

-- ---------------------------------------------------------------------------
-- 3) 后台研究证据存放（即使没有发布、没有日行也保留证据）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bp_mvi_research_evidence (
    method_version TEXT NOT NULL,
    as_of          DATE NOT NULL,
    evidence_hash  TEXT NOT NULL,
    validation     JSONB NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (method_version, as_of, evidence_hash),
    CONSTRAINT ck_bp_mvi_research_evidence_hash
        CHECK (evidence_hash ~ '^[0-9a-f]{64}$')
);

COMMENT ON TABLE bp_mvi_research_evidence IS
    '仅管理端/后台读取的 MVI 研究证据；公开视图不读取本表，也绝不兜底';

-- ---------------------------------------------------------------------------
-- 4) 严格公开视图：只返回当前唯一已批准、证据完整且方向/强度达标的版本
-- ---------------------------------------------------------------------------
CREATE OR REPLACE VIEW bp_mvi_published AS
SELECT d.trade_date,
       d.mvi,
       d.valuation_score,
       d.risk_score,
       d.regime,
       d.method_version,
       p.validation
  FROM bp_mvi_daily d
  JOIN bp_mvi_publication p
    ON p.method_version = d.method_version
 WHERE d.trade_date <= CURRENT_DATE
   -- 锁定版本与审批状态
   AND p.method_version = 'mvi_daily_v1'
   AND p.status = 'approved'
   AND p.revoked_at IS NULL
   AND p.approved_by IS NOT NULL
   AND btrim(p.approved_by) <> ''
   AND p.approved_at IS NOT NULL
   AND p.approved_at <= now()
   -- 审批与日表证据必须完全联动
   AND p.evidence_hash IS NOT NULL
   AND d.evidence_hash IS NOT NULL
   AND p.evidence_hash = d.evidence_hash
   AND p.validation = d.validation
   -- 严格布尔，不接受字符串 'true'
   AND jsonb_typeof(p.validation -> 'passed') = 'boolean'
   AND (p.validation ->> 'passed') = 'true'
   AND jsonb_typeof(p.validation -> 'retrospective') = 'boolean'
   AND (p.validation ->> 'retrospective') = 'false'
   AND jsonb_typeof(p.validation -> 'pit_complete') = 'boolean'
   AND (p.validation ->> 'pit_complete') = 'true'
   AND jsonb_typeof(p.validation -> 'legacy_weekly_labels_used') = 'boolean'
   AND (p.validation ->> 'legacy_weekly_labels_used') = 'false'
   -- 方法、基准、标签来源、期限与日期
   AND jsonb_typeof(p.validation -> 'method_version') = 'string'
   AND (p.validation ->> 'method_version') = d.method_version
   AND jsonb_typeof(p.validation -> 'benchmark') = 'string'
   AND (p.validation ->> 'benchmark') = '000985'
   AND jsonb_typeof(p.validation -> 'label_source') = 'string'
   AND (p.validation ->> 'label_source') =
       'bp_index_quote_daily:000985:bfq:+252_trading_sessions'
   AND jsonb_typeof(p.validation -> 'horizon_days') = 'number'
   AND bp_mvi_json_number(p.validation -> 'horizon_days') = 252
   AND jsonb_typeof(p.validation -> 'as_of') = 'string'
   AND (p.validation ->> 'as_of') ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
   AND (p.validation ->> 'as_of') <= to_char(now(), 'YYYY-MM-DD')
   AND (p.validation ->> 'as_of') >= d.trade_date::text
   -- 最小样本与科学阈值（与 bp_api/quant/mvi_daily.py 注册阈值一致）
   AND bp_mvi_json_number(p.validation -> 'n') >= 252
   AND bp_mvi_json_number(p.validation -> 'blocks') >= 4
   AND bp_mvi_json_number(p.validation -> 'block_sign_consistency')
       BETWEEN 0.75 AND 1
   AND bp_mvi_json_number(p.validation -> 'rank_ic') BETWEEN 0.05 AND 1
   AND bp_mvi_json_number(p.validation -> 'mvi_rank_ic') BETWEEN 0.05 AND 1
   AND bp_mvi_json_number(p.validation -> 'val_rank_ic')
       BETWEEN -1 AND -0.05
   AND bp_mvi_json_number(p.validation -> 'risk_rank_ic')
       BETWEEN -1 AND -0.05
   AND bp_mvi_json_number(p.validation -> 'icir') >= 0.15
   AND bp_mvi_json_number(p.validation -> 'mvi_icir') >= 0.15
   AND bp_mvi_json_number(p.validation -> 'val_icir') <= -0.15
   AND bp_mvi_json_number(p.validation -> 'risk_icir') <= -0.15
   -- 区块 bootstrap 区间必须有限并排除错误方向
   AND jsonb_typeof(p.validation -> 'bootstrap') = 'object'
   AND bp_mvi_json_number(p.validation -> 'bootstrap' -> 'samples') >= 500
   AND bp_mvi_json_number(p.validation -> 'bootstrap' -> 'mvi_mean_ic_lo') > 0
   AND bp_mvi_json_number(p.validation -> 'bootstrap' -> 'mvi_mean_ic_hi')
       >= bp_mvi_json_number(p.validation -> 'bootstrap' -> 'mvi_mean_ic_lo')
   AND bp_mvi_json_number(p.validation -> 'bootstrap' -> 'valuation_mean_ic_hi') < 0
   AND bp_mvi_json_number(p.validation -> 'bootstrap' -> 'risk_mean_ic_hi') < 0
   AND bp_mvi_json_number(p.validation -> 'bootstrap' -> 'mvi_icir_lo') > 0
   AND bp_mvi_json_number(p.validation -> 'bootstrap' -> 'valuation_icir_hi') < 0
   AND bp_mvi_json_number(p.validation -> 'bootstrap' -> 'risk_icir_hi') < 0
   -- 独立非重叠复核
   AND jsonb_typeof(p.validation -> 'nonoverlap') = 'object'
   AND bp_mvi_json_number(p.validation -> 'nonoverlap' -> 'n') >= 4
   AND bp_mvi_json_number(p.validation -> 'nonoverlap' -> 'mvi_rank_ic') >= 0.02
   AND bp_mvi_json_number(p.validation -> 'nonoverlap' -> 'valuation_rank_ic')
       <= -0.02
   AND bp_mvi_json_number(p.validation -> 'nonoverlap' -> 'risk_rank_ic')
       <= -0.02
   -- 覆盖率、四个宽基齐全、足够活跃交易日
   AND jsonb_typeof(p.validation -> 'coverage') = 'object'
   AND bp_mvi_json_number(p.validation -> 'coverage' -> 'active_days') >= 252
   AND bp_mvi_json_number(p.validation -> 'coverage' -> 'valuation_coverage') >= 0.80
   AND bp_mvi_json_number(p.validation -> 'coverage' -> 'risk_coverage') >= 0.80
   AND bp_mvi_json_number(p.validation -> 'coverage' -> 'mvi_coverage') >= 0.80
   AND bp_mvi_json_number(p.validation -> 'coverage' -> 'benchmark_coverage') >= 0.80
   AND bp_mvi_json_number(p.validation -> 'coverage' -> 'valuation_indices') = 4
   AND bp_mvi_json_number(p.validation -> 'coverage' -> 'risk_indices') = 4;

COMMENT ON VIEW bp_mvi_published IS
    '唯一公开 MVI 视图：只返回当前唯一已批准、证据哈希一致、严格布尔通过、方向/强度/覆盖率/非重叠/Bootstrap 均达标的锁定版本；旧周频版本与未审批研究证据永不兜底';

COMMIT;
