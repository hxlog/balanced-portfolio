-- 90: 市场治理（仅新库 bp_next / bp_next_x / bp_test）
-- 目标环境：PostgreSQL 18 + TimescaleDB 2.28+。
-- 增量、幂等；不改写既有生产数据；不复制既有 8000 万行情历史，不对历史大表加触发器。

BEGIN;

SET LOCAL search_path = public, pg_catalog;

DO $$
BEGIN
    IF current_database() NOT IN ('bp_next', 'bp_next_x', 'bp_test') THEN
        RAISE EXCEPTION '90_market_governance.sql 仅允许在新库 bp_next/bp_next_x/bp_test 执行，当前库：%', current_database();
    END IF;
    IF current_setting('server_version_num')::integer < 180000 THEN
        RAISE EXCEPTION '90_market_governance.sql 需要 PostgreSQL 18+，当前版本：%', current_setting('server_version');
    END IF;
END $$;

CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public;

-- 1. 主数据补充列
ALTER TABLE public.bp_fund_master
    ADD COLUMN IF NOT EXISTS benchmark text;

COMMENT ON COLUMN public.bp_fund_master.benchmark IS
    '基金业绩比较基准原始说明（单位：无，文本；缺失保留 NULL，不推断）';

ALTER TABLE public.bp_etf_master
    ADD COLUMN IF NOT EXISTS listed_at date,
    ADD COLUMN IF NOT EXISTS delisted_at date;

COMMENT ON COLUMN public.bp_etf_master.listed_at IS
    'ETF 上市日期（单位：日，日期粒度）';
COMMENT ON COLUMN public.bp_etf_master.delisted_at IS
    'ETF 退市日期（单位：日，日期粒度；未退市为 NULL）';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'bp_etf_master_dates_chk'
          AND conrelid = 'public.bp_etf_master'::regclass
    ) THEN
        ALTER TABLE public.bp_etf_master
            ADD CONSTRAINT bp_etf_master_dates_chk
            CHECK (delisted_at IS NULL OR listed_at IS NULL OR delisted_at >= listed_at)
            NOT VALID;
    END IF;
END $$;

ALTER TABLE public.bp_index_master
    ADD COLUMN IF NOT EXISTS methodology_url text,
    ADD COLUMN IF NOT EXISTS methodology_summary text,
    ADD COLUMN IF NOT EXISTS methodology_checked_at timestamptz;

COMMENT ON COLUMN public.bp_index_master.methodology_url IS
    '指数编制方法说明 URL（单位：无，文本；仅允许 https:// 前缀）';
COMMENT ON COLUMN public.bp_index_master.methodology_summary IS
    '指数编制方法摘要（单位：无，文本）';
COMMENT ON COLUMN public.bp_index_master.methodology_checked_at IS
    '编制方法最近人工核对时间（单位：含时区的时间戳）';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'bp_index_master_methodology_url_https_chk'
          AND conrelid = 'public.bp_index_master'::regclass
    ) THEN
        ALTER TABLE public.bp_index_master
            ADD CONSTRAINT bp_index_master_methodology_url_https_chk
            CHECK (methodology_url IS NULL OR methodology_url ~ '^https://[^[:space:]]+$')
            NOT VALID;
    END IF;
END $$;

-- 2. 基金别名绑定
CREATE TABLE IF NOT EXISTS public.bp_fund_alias (
    alias text NOT NULL,
    fund_code text NOT NULL,
    valid_from date NOT NULL,
    valid_to date,
    source text,
    verified_at timestamptz,
    CONSTRAINT bp_fund_alias_pkey PRIMARY KEY (alias, valid_from),
    CONSTRAINT bp_fund_alias_fund_code_fkey
        FOREIGN KEY (fund_code) REFERENCES public.bp_fund_master(fund_code)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT bp_fund_alias_not_self_chk CHECK (alias <> fund_code),
    CONSTRAINT bp_fund_alias_valid_range_chk CHECK (valid_to IS NULL OR valid_to >= valid_from)
);

COMMENT ON TABLE public.bp_fund_alias IS
    '基金代码别名绑定表（单位：无，文本与日粒度日期组成的映射元数据）';
COMMENT ON COLUMN public.bp_fund_alias.alias IS
    '基金别名/旧代码（单位：无，文本；不得等于 fund_code）';
COMMENT ON COLUMN public.bp_fund_alias.fund_code IS
    '规范基金代码（单位：无，文本；外键指向 bp_fund_master.fund_code）';
COMMENT ON COLUMN public.bp_fund_alias.valid_from IS
    '别名生效日期（单位：日，日期粒度；与 alias 组成主键）';
COMMENT ON COLUMN public.bp_fund_alias.valid_to IS
    '别名失效日期（单位：日，日期粒度；NULL 表示未失效）';
COMMENT ON COLUMN public.bp_fund_alias.source IS
    '别名来源说明（单位：无，文本）';
COMMENT ON COLUMN public.bp_fund_alias.verified_at IS
    '别名人工确认时间（单位：含时区的时间戳；非空范围受排他约束保护）';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'bp_fund_alias_confirmed_no_overlap'
          AND conrelid = 'public.bp_fund_alias'::regclass
    ) THEN
        ALTER TABLE public.bp_fund_alias
            ADD CONSTRAINT bp_fund_alias_confirmed_no_overlap
            EXCLUDE USING gist (
                alias WITH =,
                (daterange(valid_from, valid_to, '[]')) WITH &&
            )
            WHERE (verified_at IS NOT NULL);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS bp_fund_alias_fund_code_idx
    ON public.bp_fund_alias (fund_code, valid_from, valid_to)
    WHERE verified_at IS NOT NULL;

-- 3. 观测证据与并发安全去重
CREATE TABLE IF NOT EXISTS public.bp_etl_observation (
    dataset text NOT NULL,
    symbol text NOT NULL,
    source text NOT NULL,
    effective_date date NOT NULL,
    observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    published_at timestamptz,
    run_id bigint,
    CONSTRAINT bp_etl_observation_pkey
        PRIMARY KEY (dataset, symbol, source, effective_date, observed_at),
    CONSTRAINT bp_etl_observation_run_fkey
        FOREIGN KEY (run_id) REFERENCES public.bp_etl_run(run_id)
        ON UPDATE RESTRICT ON DELETE SET NULL
);

COMMENT ON TABLE public.bp_etl_observation IS
    'ETL 观测证据表（单位：无；仅存差异、fund_return 日变更、宏观发布与修订，不复制全量历史行情）';
COMMENT ON COLUMN public.bp_etl_observation.dataset IS
    '逻辑数据集名称（单位：无，文本；如 fund_return/macro_print）';
COMMENT ON COLUMN public.bp_etl_observation.symbol IS
    '标的或指标代码（单位：无，文本）';
COMMENT ON COLUMN public.bp_etl_observation.source IS
    '来源标识（单位：无，文本；与 bp_source_policy 对应）';
COMMENT ON COLUMN public.bp_etl_observation.effective_date IS
    '业务生效日期（单位：日，日期粒度）';
COMMENT ON COLUMN public.bp_etl_observation.observed_at IS
    '本系统观测到该版本的时间（单位：含时区的时间戳；默认 clock_timestamp()）';
COMMENT ON COLUMN public.bp_etl_observation.payload IS
    '证据或变更内容（单位：无，JSONB；仅存差异/变更/修订，不复制全量历史）';
COMMENT ON COLUMN public.bp_etl_observation.published_at IS
    '来源公开发布时间（单位：含时区的时间戳；未发布为 NULL）';
COMMENT ON COLUMN public.bp_etl_observation.run_id IS
    '关联 ETL 运行编号（单位：无，bigint；可空）';

CREATE TABLE IF NOT EXISTS public.bp_etl_observation_head (
    dataset text NOT NULL,
    symbol text NOT NULL,
    source text NOT NULL,
    effective_date date NOT NULL,
    last_observed_at timestamptz NOT NULL,
    last_payload jsonb NOT NULL,
    last_published_at timestamptz,
    last_run_id bigint,
    last_was_dedup boolean NOT NULL DEFAULT FALSE,
    CONSTRAINT bp_etl_observation_head_pkey
        PRIMARY KEY (dataset, symbol, source, effective_date)
);

COMMENT ON TABLE public.bp_etl_observation_head IS
    'ETL 观测序列去重头表（单位：无；内部并发安全状态，仅保留每个序列最新版本摘要）';
COMMENT ON COLUMN public.bp_etl_observation_head.dataset IS
    '逻辑数据集名称（单位：无，文本；去重头键）';
COMMENT ON COLUMN public.bp_etl_observation_head.symbol IS
    '标的或指标代码（单位：无，文本；去重头键）';
COMMENT ON COLUMN public.bp_etl_observation_head.source IS
    '来源标识（单位：无，文本；去重头键）';
COMMENT ON COLUMN public.bp_etl_observation_head.effective_date IS
    '业务生效日期（单位：日，日期粒度；去重头键）';
COMMENT ON COLUMN public.bp_etl_observation_head.last_observed_at IS
    '最近一次被接受的观测时间（单位：含时区的时间戳）';
COMMENT ON COLUMN public.bp_etl_observation_head.last_payload IS
    '最近一次被接受的 payload 摘要（单位：无，JSONB）';
COMMENT ON COLUMN public.bp_etl_observation_head.last_published_at IS
    '最近一次被接受的公开时间（单位：含时区的时间戳；可为 NULL）';
COMMENT ON COLUMN public.bp_etl_observation_head.last_run_id IS
    '最近一次被接受的运行编号（单位：无，bigint；可为 NULL）';
COMMENT ON COLUMN public.bp_etl_observation_head.last_was_dedup IS
    '最近一次插入尝试是否被去重（单位：无，布尔值；内部状态）';

CREATE OR REPLACE FUNCTION public.bp_etl_observation_dedup()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
    v_was_dedup boolean;
BEGIN
    INSERT INTO public.bp_etl_observation_head AS h (
        dataset, symbol, source, effective_date,
        last_observed_at, last_payload, last_published_at, last_run_id, last_was_dedup
    )
    VALUES (
        NEW.dataset, NEW.symbol, NEW.source, NEW.effective_date,
        NEW.observed_at, NEW.payload, NEW.published_at, NEW.run_id, FALSE
    )
    ON CONFLICT (dataset, symbol, source, effective_date)
    DO UPDATE SET
        last_observed_at = CASE
            WHEN EXCLUDED.last_observed_at >= h.last_observed_at
            THEN EXCLUDED.last_observed_at
            ELSE h.last_observed_at
        END,
        last_payload = CASE
            WHEN EXCLUDED.last_observed_at >= h.last_observed_at
            THEN EXCLUDED.last_payload
            ELSE h.last_payload
        END,
        last_published_at = CASE
            WHEN EXCLUDED.last_observed_at >= h.last_observed_at
            THEN EXCLUDED.last_published_at
            ELSE h.last_published_at
        END,
        last_run_id = CASE
            WHEN EXCLUDED.last_observed_at >= h.last_observed_at
            THEN EXCLUDED.last_run_id
            ELSE h.last_run_id
        END,
        last_was_dedup = CASE
            WHEN EXCLUDED.last_observed_at >= h.last_observed_at
            THEN (
                h.last_payload IS NOT DISTINCT FROM EXCLUDED.last_payload
                AND h.last_published_at IS NOT DISTINCT FROM EXCLUDED.last_published_at
            )
            ELSE FALSE
        END
    RETURNING last_was_dedup INTO v_was_dedup;

    IF v_was_dedup THEN
        RETURN NULL;
    END IF;
    RETURN NEW;
END;
$$;

COMMENT ON FUNCTION public.bp_etl_observation_dedup() IS
    'bp_etl_observation BEFORE INSERT 去重触发器函数（单位：无；按序列头原子比较 payload/published_at，保留 A->B->A 修订）';

DROP TRIGGER IF EXISTS trg_bp_etl_observation_dedup ON public.bp_etl_observation;
CREATE TRIGGER trg_bp_etl_observation_dedup
    BEFORE INSERT ON public.bp_etl_observation
    FOR EACH ROW
    EXECUTE FUNCTION public.bp_etl_observation_dedup();

CREATE OR REPLACE FUNCTION public.bp_etl_observation_insert(
    p_dataset text,
    p_symbol text,
    p_source text,
    p_effective_date date,
    p_payload jsonb,
    p_published_at timestamptz DEFAULT NULL,
    p_run_id bigint DEFAULT NULL,
    p_observed_at timestamptz DEFAULT NULL
)
RETURNS integer
LANGUAGE plpgsql
AS $$
DECLARE
    v_inserted integer;
BEGIN
    INSERT INTO public.bp_etl_observation (
        dataset, symbol, source, effective_date,
        observed_at, payload, published_at, run_id
    )
    VALUES (
        p_dataset, p_symbol, p_source, p_effective_date,
        COALESCE(p_observed_at, clock_timestamp()),
        COALESCE(p_payload, '{}'::jsonb),
        p_published_at,
        p_run_id
    )
    RETURNING 1 INTO v_inserted;

    RETURN COALESCE(v_inserted, 0);
END;
$$;

COMMENT ON FUNCTION public.bp_etl_observation_insert(text, text, text, date, jsonb, timestamptz, bigint, timestamptz) IS
    '安全写入观测版本函数（单位：返回行数，行；事务并发下自动跳过相邻重复版本）';

CREATE OR REPLACE FUNCTION public.bp_etl_observation_asof(
    p_dataset text,
    p_symbol text,
    p_source text,
    p_effective_date date,
    p_as_of timestamptz
)
RETURNS TABLE (
    dataset text,
    symbol text,
    source text,
    effective_date date,
    observed_at timestamptz,
    payload jsonb,
    published_at timestamptz,
    run_id bigint
)
LANGUAGE sql
STABLE
SECURITY INVOKER
AS $$
    SELECT o.dataset, o.symbol, o.source, o.effective_date,
           o.observed_at, o.payload, o.published_at, o.run_id
    FROM public.bp_etl_observation AS o
    WHERE o.dataset = p_dataset
      AND o.symbol = p_symbol
      AND o.source = p_source
      AND o.effective_date = p_effective_date
      AND o.observed_at <= p_as_of
      AND (o.published_at IS NULL OR o.published_at <= p_as_of)
    ORDER BY o.observed_at DESC
    LIMIT 1
$$;

COMMENT ON FUNCTION public.bp_etl_observation_asof(text, text, text, date, timestamptz) IS
    '按 as_of 时点查询可见观测版本函数（单位：无；过滤 observed_at 与 published_at 晚于 as_of 的行）';

CREATE INDEX IF NOT EXISTS bp_etl_observation_pit_idx
    ON public.bp_etl_observation (dataset, symbol, source, effective_date, observed_at DESC)
    INCLUDE (published_at);

CREATE INDEX IF NOT EXISTS bp_etl_observation_run_idx
    ON public.bp_etl_observation (run_id)
    WHERE run_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS bp_etl_observation_dataset_freshness_idx
    ON public.bp_etl_observation (dataset, source, observed_at DESC)
    INCLUDE (effective_date, published_at);

INSERT INTO public.bp_etl_observation_head (
    dataset, symbol, source, effective_date,
    last_observed_at, last_payload, last_published_at, last_run_id, last_was_dedup
)
SELECT DISTINCT ON (o.dataset, o.symbol, o.source, o.effective_date)
       o.dataset, o.symbol, o.source, o.effective_date,
       o.observed_at, o.payload, o.published_at, o.run_id, FALSE
FROM public.bp_etl_observation AS o
ORDER BY o.dataset, o.symbol, o.source, o.effective_date, o.observed_at DESC
ON CONFLICT (dataset, symbol, source, effective_date) DO NOTHING;

-- 4. 来源使用政策（默认拒绝，不预置任何授权）
CREATE TABLE IF NOT EXISTS public.bp_source_policy (
    dataset text NOT NULL,
    source text NOT NULL,
    allow_web boolean NOT NULL DEFAULT FALSE,
    allow_mcp boolean NOT NULL DEFAULT FALSE,
    source_url text,
    reviewed_at timestamptz,
    notes text,
    CONSTRAINT bp_source_policy_pkey PRIMARY KEY (dataset, source)
);

COMMENT ON TABLE public.bp_source_policy IS
    '来源使用政策表（单位：无；默认拒绝，不预设任何数据权利）';
COMMENT ON COLUMN public.bp_source_policy.dataset IS
    '逻辑数据集名称（单位：无，文本）';
COMMENT ON COLUMN public.bp_source_policy.source IS
    '来源标识（单位：无，文本）';
COMMENT ON COLUMN public.bp_source_policy.allow_web IS
    '是否允许网页方式访问（单位：无，布尔值；默认 FALSE，拒绝）';
COMMENT ON COLUMN public.bp_source_policy.allow_mcp IS
    '是否允许 MCP 方式访问（单位：无，布尔值；默认 FALSE，拒绝）';
COMMENT ON COLUMN public.bp_source_policy.source_url IS
    '来源说明 URL（单位：无，文本；不代表授权）';
COMMENT ON COLUMN public.bp_source_policy.reviewed_at IS
    '政策人工复核时间（单位：含时区的时间戳；未复核为 NULL）';
COMMENT ON COLUMN public.bp_source_policy.notes IS
    '政策备注（单位：无，文本）';

-- 5. 逻辑 schema 与只读 security_invoker 视图
CREATE SCHEMA IF NOT EXISTS ods;
CREATE SCHEMA IF NOT EXISTS dwd;
CREATE SCHEMA IF NOT EXISTS ads;

COMMENT ON SCHEMA ods IS
    'ODS 逻辑模式：观测证据视图（单位：无，只读）';
COMMENT ON SCHEMA dwd IS
    'DWD 逻辑模式：修订窗口视图（单位：无，未校验）';
COMMENT ON SCHEMA ads IS
    'ADS 逻辑模式：数据集新鲜度聚合视图（单位：无，仅分组证据）';

CREATE OR REPLACE VIEW ods.bp_etl_observation
WITH (security_invoker = true)
AS
SELECT o.dataset,
       o.symbol,
       o.source,
       o.effective_date,
       o.observed_at,
       o.payload,
       o.published_at,
       o.run_id
FROM public.bp_etl_observation AS o
CROSS JOIN (SELECT 1 AS readonly_guard) AS ro;

ALTER VIEW ods.bp_etl_observation SET (security_invoker = true);
REVOKE INSERT, UPDATE, DELETE ON ods.bp_etl_observation FROM PUBLIC;

COMMENT ON VIEW ods.bp_etl_observation IS
    'ODS 观测证据只读视图（单位：无；security_invoker，仅读取 public.bp_etl_observation）';
COMMENT ON COLUMN ods.bp_etl_observation.dataset IS '逻辑数据集名称（单位：无，文本）';
COMMENT ON COLUMN ods.bp_etl_observation.symbol IS '标的或指标代码（单位：无，文本）';
COMMENT ON COLUMN ods.bp_etl_observation.source IS '来源标识（单位：无，文本）';
COMMENT ON COLUMN ods.bp_etl_observation.effective_date IS '业务生效日期（单位：日，日期粒度）';
COMMENT ON COLUMN ods.bp_etl_observation.observed_at IS '观测时间（单位：含时区的时间戳）';
COMMENT ON COLUMN ods.bp_etl_observation.payload IS '观测内容（单位：无，JSONB）';
COMMENT ON COLUMN ods.bp_etl_observation.published_at IS '公开时间（单位：含时区的时间戳；可空）';
COMMENT ON COLUMN ods.bp_etl_observation.run_id IS 'ETL 运行编号（单位：无，bigint；可空）';

CREATE OR REPLACE VIEW dwd.bp_etl_observation_revision
WITH (security_invoker = true)
AS
WITH base AS (
    SELECT o.dataset,
           o.symbol,
           o.source,
           o.effective_date,
           o.observed_at,
           o.payload,
           o.published_at,
           o.run_id,
           GREATEST(o.observed_at, COALESCE(o.published_at, o.observed_at)) AS available_from
    FROM public.bp_etl_observation AS o
),
windowed AS (
    SELECT b.dataset,
           b.symbol,
           b.source,
           b.effective_date,
           b.observed_at,
           b.payload,
           b.published_at,
           b.run_id,
           b.available_from,
           LEAD(b.available_from) OVER (
               PARTITION BY b.dataset, b.symbol, b.source, b.effective_date
               ORDER BY b.available_from,
                        b.observed_at,
                        b.published_at NULLS FIRST,
                        b.run_id NULLS FIRST
           ) AS available_to
    FROM base AS b
)
SELECT w.dataset,
       w.symbol,
       w.source,
       w.effective_date,
       w.observed_at,
       w.payload,
       w.published_at,
       w.run_id,
       w.available_from,
       w.available_to,
       (w.available_to IS NULL) AS is_current
FROM windowed AS w;

ALTER VIEW dwd.bp_etl_observation_revision SET (security_invoker = true);
REVOKE INSERT, UPDATE, DELETE ON dwd.bp_etl_observation_revision FROM PUBLIC;

COMMENT ON VIEW dwd.bp_etl_observation_revision IS
    'DWD 修订窗口只读视图（单位：无；available_from=max(observed_at,published_at) 后按来源 lead，未校验）';
COMMENT ON COLUMN dwd.bp_etl_observation_revision.dataset IS '逻辑数据集名称（单位：无，文本）';
COMMENT ON COLUMN dwd.bp_etl_observation_revision.symbol IS '标的或指标代码（单位：无，文本）';
COMMENT ON COLUMN dwd.bp_etl_observation_revision.source IS '来源标识（单位：无，文本）';
COMMENT ON COLUMN dwd.bp_etl_observation_revision.effective_date IS '业务生效日期（单位：日，日期粒度）';
COMMENT ON COLUMN dwd.bp_etl_observation_revision.observed_at IS '观测时间（单位：含时区的时间戳）';
COMMENT ON COLUMN dwd.bp_etl_observation_revision.payload IS '观测内容（单位：无，JSONB）';
COMMENT ON COLUMN dwd.bp_etl_observation_revision.published_at IS '公开时间（单位：含时区的时间戳；可空）';
COMMENT ON COLUMN dwd.bp_etl_observation_revision.run_id IS 'ETL 运行编号（单位：无，bigint；可空）';
COMMENT ON COLUMN dwd.bp_etl_observation_revision.available_from IS '版本可用起始时间（单位：含时区的时间戳；observed_at 与 published_at 的最大值）';
COMMENT ON COLUMN dwd.bp_etl_observation_revision.available_to IS '版本可用结束时间（单位：含时区的时间戳；同来源同序列下一版本的 available_from，NULL 表示当前最新）';
COMMENT ON COLUMN dwd.bp_etl_observation_revision.is_current IS '是否为当前最新版本（单位：无，布尔值）';

CREATE OR REPLACE VIEW ads.bp_dataset_freshness
WITH (security_invoker = true)
AS
SELECT o.dataset,
       count(*) AS observation_count,
       count(DISTINCT o.source) AS source_count,
       min(o.observed_at) AS first_observed_at,
       max(o.observed_at) AS last_observed_at,
       min(o.effective_date) AS min_effective_date,
       max(o.effective_date) AS max_effective_date,
       max(o.published_at) AS last_published_at,
       max(o.run_id) AS latest_run_id,
       count(*) FILTER (WHERE o.published_at IS NULL) AS unpublished_count
FROM public.bp_etl_observation AS o
GROUP BY o.dataset;

ALTER VIEW ads.bp_dataset_freshness SET (security_invoker = true);
REVOKE INSERT, UPDATE, DELETE ON ads.bp_dataset_freshness FROM PUBLIC;

COMMENT ON VIEW ads.bp_dataset_freshness IS
    'ADS 数据集新鲜度只读聚合视图（单位：无；仅按 dataset 分组统计，不暴露逐行证据）';
COMMENT ON COLUMN ads.bp_dataset_freshness.dataset IS '逻辑数据集名称（单位：无，文本）';
COMMENT ON COLUMN ads.bp_dataset_freshness.observation_count IS '观测记录数（单位：行）';
COMMENT ON COLUMN ads.bp_dataset_freshness.source_count IS '不同来源数（单位：个）';
COMMENT ON COLUMN ads.bp_dataset_freshness.first_observed_at IS '最早观测时间（单位：含时区的时间戳）';
COMMENT ON COLUMN ads.bp_dataset_freshness.last_observed_at IS '最新观测时间（单位：含时区的时间戳）';
COMMENT ON COLUMN ads.bp_dataset_freshness.min_effective_date IS '最小业务生效日期（单位：日，日期粒度）';
COMMENT ON COLUMN ads.bp_dataset_freshness.max_effective_date IS '最大业务生效日期（单位：日，日期粒度）';
COMMENT ON COLUMN ads.bp_dataset_freshness.last_published_at IS '最新公开时间（单位：含时区的时间戳；可空）';
COMMENT ON COLUMN ads.bp_dataset_freshness.latest_run_id IS '最新 ETL 运行编号（单位：无，bigint；可空）';
COMMENT ON COLUMN ads.bp_dataset_freshness.unpublished_count IS '未标记公开时间的记录数（单位：行）';

-- 6. 紧凑物理血缘元数据
CREATE TABLE IF NOT EXISTS public.bp_dataset_lineage (
    lineage_id bigint GENERATED ALWAYS AS IDENTITY,
    dataset text NOT NULL,
    source_schema text NOT NULL,
    source_table text NOT NULL,
    target_schema text,
    target_table text,
    relation_kind text NOT NULL,
    method_version text NOT NULL,
    notes text,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT bp_dataset_lineage_pkey PRIMARY KEY (lineage_id),
    CONSTRAINT bp_dataset_lineage_target_pair_chk
        CHECK ((target_schema IS NULL) = (target_table IS NULL)),
    CONSTRAINT bp_dataset_lineage_relation_kind_chk
        CHECK (relation_kind IN (
            'source_physical',
            'quote_to_clean',
            'nav_to_clean',
            'clean_to_valuation',
            'clean_to_tracking'
        ))
);

COMMENT ON TABLE public.bp_dataset_lineage IS
    '数据集物理血缘元数据表（单位：无；记录源 schema/table、下游关系与方法版本）';
COMMENT ON COLUMN public.bp_dataset_lineage.lineage_id IS
    '血缘记录代理主键（单位：无，bigint 标识）';
COMMENT ON COLUMN public.bp_dataset_lineage.dataset IS
    '逻辑数据集名称（单位：无，文本）';
COMMENT ON COLUMN public.bp_dataset_lineage.source_schema IS
    '源物理 schema 名（单位：无，文本标识）';
COMMENT ON COLUMN public.bp_dataset_lineage.source_table IS
    '源物理表名（单位：无，文本标识）';
COMMENT ON COLUMN public.bp_dataset_lineage.target_schema IS
    '目标物理 schema 名（单位：无，文本标识；源物理条目可为 NULL）';
COMMENT ON COLUMN public.bp_dataset_lineage.target_table IS
    '目标物理表名（单位：无，文本标识；源物理条目可为 NULL）';
COMMENT ON COLUMN public.bp_dataset_lineage.relation_kind IS
    '关系类型（单位：无，文本枚举；如 quote_to_clean/nav_to_clean/clean_to_valuation/clean_to_tracking）';
COMMENT ON COLUMN public.bp_dataset_lineage.method_version IS
    '加工方法版本（单位：无，文本；用于区分同一关系的不同方法）';
COMMENT ON COLUMN public.bp_dataset_lineage.notes IS
    '血缘备注（单位：无，文本）';
COMMENT ON COLUMN public.bp_dataset_lineage.created_at IS
    '元数据写入时间（单位：含时区的时间戳）';

CREATE UNIQUE INDEX IF NOT EXISTS bp_dataset_lineage_natural_uq
    ON public.bp_dataset_lineage (
        dataset, source_schema, source_table,
        target_schema, target_table, relation_kind, method_version
    )
    NULLS NOT DISTINCT;

CREATE INDEX IF NOT EXISTS bp_dataset_lineage_dataset_idx
    ON public.bp_dataset_lineage (dataset, relation_kind, method_version);

COMMIT;
