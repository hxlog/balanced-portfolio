-- 95: 跟踪误差对齐证据（仅 bp_next / bp_next_x）
-- 目标：不可变历史证据表 + ads 最新已审阅视图，隔离旧版未审阅 TE。
BEGIN;

SET LOCAL search_path = public, pg_catalog;

DO $$
BEGIN
    IF current_database() NOT IN ('bp_next', 'bp_next_x') THEN
        RAISE EXCEPTION '95_tracking_evidence.sql 仅允许在 bp_next/bp_next_x 执行，当前库：%', current_database();
    END IF;
END $$;

CREATE SCHEMA IF NOT EXISTS ads;

CREATE TABLE IF NOT EXISTS public.bp_tracking_evidence (
    evidence_id          bigint GENERATED ALWAYS AS IDENTITY,
    fund_code            text NOT NULL,
    as_of_date           date NOT NULL,
    actual_start_date    date,
    actual_end_date      date,
    benchmark_code       text,
    benchmark_basis      text NOT NULL,
    benchmark_source     text NOT NULL,
    fund_return_source   text NOT NULL,
    method_version       text NOT NULL,
    version              text NOT NULL,
    denominator_sample   integer NOT NULL,
    n_obs                integer NOT NULL,
    missing_status       text NOT NULL,
    reason               text,
    tracking_error_1y    numeric(12,4),
    info_ratio_1y        numeric(12,4),
    ann_vol_1y           numeric(12,4),
    is_vetted            boolean NOT NULL DEFAULT TRUE,
    created_at           timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT bp_tracking_evidence_pkey PRIMARY KEY (evidence_id),
    CONSTRAINT bp_tracking_evidence_ver_uq UNIQUE (fund_code, as_of_date, version),
    CONSTRAINT bp_tracking_evidence_basis_chk
        CHECK (benchmark_basis IN ('contract_benchmark','close_index')),
    CONSTRAINT bp_tracking_evidence_sample_chk
        CHECK (denominator_sample >= 0 AND n_obs >= 0)
);

COMMENT ON TABLE public.bp_tracking_evidence IS
    '跟踪误差不可变历史证据表（单位：无；每行保存一次对齐重算的证据与缺失状态，禁止更新删除）';
COMMENT ON COLUMN public.bp_tracking_evidence.evidence_id IS
    '证据代理主键（单位：无，bigint 标识；由数据库生成）';
COMMENT ON COLUMN public.bp_tracking_evidence.fund_code IS
    '规范基金代码（单位：无，bare 6 位文本；已验证别名归并后的代码）';
COMMENT ON COLUMN public.bp_tracking_evidence.as_of_date IS
    '匹配截止日（单位：日，日期粒度；成功时为最后匹配区间结束日，失败时为请求截止日）';
COMMENT ON COLUMN public.bp_tracking_evidence.actual_start_date IS
    '实际对齐区间开始日（单位：日，日期粒度；缺失为 NULL）';
COMMENT ON COLUMN public.bp_tracking_evidence.actual_end_date IS
    '实际对齐区间结束日（单位：日，日期粒度；缺失为 NULL）';
COMMENT ON COLUMN public.bp_tracking_evidence.benchmark_code IS
    '基准指数代码（单位：无，文本；如 931743）';
COMMENT ON COLUMN public.bp_tracking_evidence.benchmark_basis IS
    '基准口径（单位：无，文本枚举；contract_benchmark=合同基准，close_index=计算收盘指数）';
COMMENT ON COLUMN public.bp_tracking_evidence.benchmark_source IS
    '基准行情来源（单位：无，文本；仅 csindex_perf，缺失为 missing）';
COMMENT ON COLUMN public.bp_tracking_evidence.fund_return_source IS
    '基金收益来源（单位：无，文本；如 em_lsjz）';
COMMENT ON COLUMN public.bp_tracking_evidence.method_version IS
    '计算方法版本（单位：无，文本；用于区分口径升级）';
COMMENT ON COLUMN public.bp_tracking_evidence.version IS
    '证据版本摘要（单位：无，文本；由输入与结果计算的稳定哈希）';
COMMENT ON COLUMN public.bp_tracking_evidence.denominator_sample IS
    'TE 分母样本数（单位：个，匹配收益区间数；用于审计样本量）';
COMMENT ON COLUMN public.bp_tracking_evidence.n_obs IS
    '对齐观测数（单位：个，双日期匹配后的收益区间数）';
COMMENT ON COLUMN public.bp_tracking_evidence.missing_status IS
    '缺失状态（单位：无，文本；ok 或具体缺失原因码）';
COMMENT ON COLUMN public.bp_tracking_evidence.reason IS
    '缺失或不可计算原因说明（单位：无，文本；ok 时为 NULL）';
COMMENT ON COLUMN public.bp_tracking_evidence.tracking_error_1y IS
    '年化跟踪误差（单位：百分数点；仅 ok 时公布，缺失为 NULL）';
COMMENT ON COLUMN public.bp_tracking_evidence.info_ratio_1y IS
    '年化信息比率（单位：无，比率；仅 ok 时公布，缺失为 NULL）';
COMMENT ON COLUMN public.bp_tracking_evidence.ann_vol_1y IS
    '基金年化波动率（单位：百分数点；按对齐收益样本计算）';
COMMENT ON COLUMN public.bp_tracking_evidence.is_vetted IS
    '是否已审阅（单位：无，布尔值；TRUE 表示可作为公开来源）';
COMMENT ON COLUMN public.bp_tracking_evidence.created_at IS
    '证据写入时间（单位：含时区的时间戳）';

CREATE INDEX IF NOT EXISTS bp_tracking_evidence_latest_idx
    ON public.bp_tracking_evidence (fund_code, as_of_date DESC, created_at DESC, evidence_id DESC)
    WHERE is_vetted;

CREATE INDEX IF NOT EXISTS bp_tracking_evidence_bench_idx
    ON public.bp_tracking_evidence (benchmark_code, as_of_date DESC);

CREATE OR REPLACE FUNCTION public.bp_tracking_evidence_immutable()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'bp_tracking_evidence 不可变：禁止 % 历史证据', TG_OP;
END;
$$;

COMMENT ON FUNCTION public.bp_tracking_evidence_immutable() IS
    '跟踪误差证据不可变触发器函数（单位：无；阻止 UPDATE/DELETE，保证历史审计）';

DROP TRIGGER IF EXISTS trg_bp_tracking_evidence_immutable ON public.bp_tracking_evidence;
CREATE TRIGGER trg_bp_tracking_evidence_immutable
    BEFORE UPDATE OR DELETE ON public.bp_tracking_evidence
    FOR EACH ROW
    EXECUTE FUNCTION public.bp_tracking_evidence_immutable();

CREATE OR REPLACE VIEW ads.fund_tracking_latest
WITH (security_invoker = true)
AS
WITH latest AS (
    SELECT DISTINCT ON (e.fund_code)
           e.*
    FROM public.bp_tracking_evidence AS e
    WHERE e.is_vetted
    ORDER BY e.fund_code, e.as_of_date DESC, e.created_at DESC, e.evidence_id DESC
)
SELECT e.fund_code,
       e.as_of_date,
       e.actual_start_date,
       e.actual_end_date,
       e.benchmark_code,
       e.benchmark_basis,
       e.benchmark_source,
       e.denominator_sample,
       e.n_obs,
       e.missing_status,
       e.reason,
       CASE WHEN e.missing_status = 'ok' THEN e.tracking_error_1y ELSE NULL END AS tracking_error_1y,
       CASE WHEN e.missing_status = 'ok' THEN e.info_ratio_1y ELSE NULL END AS info_ratio_1y,
       e.ann_vol_1y AS fund_ann_vol_1y,
       e.version,
       r.ret_1y,
       r.ret_3y_ann,
       r.ret_5y_ann,
       r.ytd,
       r.max_dd_1y,
       r.updated_at AS risk_updated_at
FROM latest AS e
LEFT JOIN public.bp_fund_risk AS r
  ON r.fund_code = e.fund_code
 AND r.as_of = e.as_of_date;

ALTER VIEW ads.fund_tracking_latest SET (security_invoker = true);
REVOKE INSERT, UPDATE, DELETE ON ads.fund_tracking_latest FROM PUBLIC;

COMMENT ON VIEW ads.fund_tracking_latest IS
    'ADS 最新已审阅基金跟踪误差视图（单位：无；只取 bp_tracking_evidence 已审阅最新行，不读取旧版未审阅 TE）';
COMMENT ON COLUMN ads.fund_tracking_latest.fund_code IS
    '规范基金代码（单位：无，bare 6 位文本）';
COMMENT ON COLUMN ads.fund_tracking_latest.as_of_date IS
    '证据匹配截止日（单位：日，日期粒度）';
COMMENT ON COLUMN ads.fund_tracking_latest.tracking_error_1y IS
    '公开年化跟踪误差（单位：百分数点；缺失状态时返回 NULL，不回落旧值）';
COMMENT ON COLUMN ads.fund_tracking_latest.missing_status IS
    '缺失状态（单位：无，文本；ok 或缺失原因码）';
COMMENT ON COLUMN ads.fund_tracking_latest.reason IS
    '缺失原因说明（单位：无，文本）';

CREATE OR REPLACE FUNCTION ads.fund_tracking_latest_by_id(p_fund_code text)
RETURNS SETOF ads.fund_tracking_latest
LANGUAGE sql
STABLE
SECURITY INVOKER
AS $$
    SELECT *
    FROM ads.fund_tracking_latest
    WHERE fund_code = p_fund_code
$$;

COMMENT ON FUNCTION ads.fund_tracking_latest_by_id(text) IS
    '按基金代码查询最新已审阅跟踪误差（单位：无；只返回 ads.fund_tracking_latest 已审阅证据）';

COMMIT;
