-- 101: 修正 ads.fund_tracking_latest 的「最新已审阅」判定顺序
--
-- 背景（2026-12-27 生产实测）：ddl/95 的视图按
--   ORDER BY fund_code, as_of_date DESC, created_at DESC, evidence_id DESC
-- 取每只基金的最新一行。但 bp_tracking_evidence.as_of_date 的口径是
-- 「成功时为最后匹配区间结束日（如 2026-12-25），失败时为请求截止日（如 2026-12-27）」：
-- 先失败（as_of_date=12-27）后成功（as_of_date=12-25）的同一只基金，失败的旧证据
-- 反而被当成「最新」→ 视图把已恢复的 TE 继续标成 missing_*（run4/run5 实测：证据表
-- ok=435，视图只显示 ok=256）。
-- 改为按写入时序取最新证据（created_at DESC, evidence_id DESC；证据表不可变、只追加）：
-- 同一基金后写入的成功证据覆盖此前失败证据，反之亦然。
--
-- 幂等：CREATE OR REPLACE VIEW；列与 ddl/95 完全一致（仅 latest CTE 的 ORDER BY 变化）。
-- 仅 bp_next / bp_next_*。

BEGIN;

DO $$
BEGIN
    IF current_database() <> 'bp_next'
       AND current_database() NOT LIKE 'bp\_next\_%' ESCAPE '\' THEN
        RAISE EXCEPTION
            'ddl/101_fund_tracking_latest_order.sql 只能用于 bp_next 或 bp_next_*，当前库: %',
            current_database();
    END IF;
END $$;

CREATE OR REPLACE VIEW ads.fund_tracking_latest
WITH (security_invoker = true)
AS
WITH latest AS (
    SELECT DISTINCT ON (e.fund_code)
           e.*
    FROM public.bp_tracking_evidence AS e
    WHERE e.is_vetted
    ORDER BY e.fund_code, e.created_at DESC, e.evidence_id DESC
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
    'ADS 最新已审阅基金跟踪误差视图（单位：无；取 bp_tracking_evidence 写入时序最新的已审阅行——成功证据可在后续重算后覆盖先前失败证据）';

COMMIT;
