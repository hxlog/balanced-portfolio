-- 104: 日频 MVI v2 发布边界（达标即自动公开；用户 2026-12-27 对齐决定）
--
-- 背景：
--   - v1（mvi_daily_v1）从未产出可用日频分数：平安估值系列 is_weekly 标记与 captured_at 回填导致
--     retrospective 门禁永不通过，且 ERP 负值被「值必须>0」过滤使估值分全空；
--   - 用户批准：日频 MVI「样本外检验达标即自动公开」（阈值/样本外冻结写死代码+测试；达标写
--     bp_mvi_publication(status='approved') 并由 bp_mvi_published 公开；不达标只显示研究状态）。
--   - 方法版本升级为 mvi_daily_v2（bp_api/quant/mvi_daily_v2.py）：
--       估值分 = 四个宽基 csindex_perf PE TTM 的 756 日滚动分位均值（0 便宜 / 100 昂贵）；
--       风险分 = 250 日乖离率分位与 120 日涨幅分位等权（0 冷清 / 100 过热）；
--       机会 MVI = 0.70*(100-估值分) + 0.30*(100-风险分)。
--   - 本迁移仅替换 bp_mvi_published 严格视图（公开读取唯一入口）并收敛到 v2 阈值：
--       估值分 block-mean IC ≤ -0.25；风险分 ≤ -0.15；风险分对未来最大回撤 ≥ +0.20；
--       机会 MVI ≥ +0.35 且块 ICIR ≥ 0.70、t 检验 p < 0.01；块符号一致性 ≥ 0.75；
--       区块 bootstrap 方向正确；早期/近期两段稳定性；覆盖率 ≥ 0.80。
--     PIT 披露口径：v2 特征逐日因果（lookahead_free=true），但历史估值/行情 captured_at 为批量
--     回填时间（pit_basis='vendor_backfilled_history'，pit_complete=false），不声称实时 PIT 完整。
--
-- 幂等：CREATE OR REPLACE VIEW（列与 ddl/96 一致）。仅 bp_next / bp_next_*。

BEGIN;

DO $$
BEGIN
    IF current_database() <> 'bp_next'
       AND current_database() NOT LIKE 'bp\_next\_%' ESCAPE '\' THEN
        RAISE EXCEPTION
            'ddl/104_mvi_v2_published.sql 只能用于 bp_next 或 bp_next_*，当前库: %',
            current_database();
    END IF;
END $$;

CREATE OR REPLACE VIEW bp_mvi_published
WITH (security_invoker = true)
AS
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
   -- 锁定版本（v2）与审批状态
   AND p.method_version = 'mvi_daily_v2'
   AND p.status = 'approved'
   AND p.revoked_at IS NULL
   AND p.approved_by IS NOT NULL
   AND btrim(p.approved_by) <> ''
   AND p.approved_at IS NOT NULL
   AND p.approved_at <= now()
   -- 审批与日表证据完全联动
   AND p.evidence_hash IS NOT NULL
   AND d.evidence_hash IS NOT NULL
   AND p.evidence_hash = d.evidence_hash
   AND p.validation = d.validation
   -- 严格布尔
   AND jsonb_typeof(p.validation -> 'passed') = 'boolean'
   AND (p.validation ->> 'passed') = 'true'
   AND jsonb_typeof(p.validation -> 'lookahead_free') = 'boolean'
   AND (p.validation ->> 'lookahead_free') = 'true'
   AND jsonb_typeof(p.validation -> 'legacy_weekly_labels_used') = 'boolean'
   AND (p.validation ->> 'legacy_weekly_labels_used') = 'false'
   AND jsonb_typeof(p.validation -> 'pit_basis') = 'string'
   AND (p.validation ->> 'pit_basis') = 'vendor_backfilled_history'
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
   -- 最小样本与科学阈值（KPI，与 bp_api/quant/mvi_daily_v2.py THRESHOLDS 同步）
   AND bp_mvi_json_number(p.validation -> 'n') >= 252
   AND bp_mvi_json_number(p.validation -> 'blocks') >= 4
   AND bp_mvi_json_number(p.validation -> 'block_sign_consistency') BETWEEN 0.75 AND 1
   AND bp_mvi_json_number(p.validation -> 'val_rank_ic') BETWEEN -1 AND -0.25
   AND bp_mvi_json_number(p.validation -> 'risk_rank_ic') BETWEEN -1 AND -0.15
   AND bp_mvi_json_number(p.validation -> 'risk_mdd_rank_ic') BETWEEN 0.20 AND 1
   AND bp_mvi_json_number(p.validation -> 'mvi_rank_ic') BETWEEN 0.35 AND 1
   AND bp_mvi_json_number(p.validation -> 'rank_ic') BETWEEN 0.35 AND 1
   AND bp_mvi_json_number(p.validation -> 'val_icir') <= -0.15
   AND bp_mvi_json_number(p.validation -> 'risk_icir') <= -0.15
   AND bp_mvi_json_number(p.validation -> 'mvi_icir') >= 0.70
   AND bp_mvi_json_number(p.validation -> 'icir') >= 0.70
   AND bp_mvi_json_number(p.validation -> 'p_value') >= 0
   AND bp_mvi_json_number(p.validation -> 'p_value') < 0.01
   AND bp_mvi_json_number(p.validation -> 'mvi_t_stat') >= 0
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
   -- 早期 / 近期两段稳定性
   AND jsonb_typeof(p.validation -> 'stability') = 'object'
   AND bp_mvi_json_number(p.validation -> 'stability' -> 'early' -> 'blocks') >= 2
   AND bp_mvi_json_number(p.validation -> 'stability' -> 'recent' -> 'blocks') >= 2
   AND bp_mvi_json_number(p.validation -> 'stability' -> 'early' -> 'valuation_mean_ic') < 0
   AND bp_mvi_json_number(p.validation -> 'stability' -> 'early' -> 'risk_mean_ic') < 0
   AND bp_mvi_json_number(p.validation -> 'stability' -> 'early' -> 'mvi_mean_ic') > 0
   AND bp_mvi_json_number(p.validation -> 'stability' -> 'early' -> 'risk_mdd_mean_ic') > 0
   AND bp_mvi_json_number(p.validation -> 'stability' -> 'recent' -> 'valuation_mean_ic') <= -0.15
   AND bp_mvi_json_number(p.validation -> 'stability' -> 'recent' -> 'risk_mean_ic') <= -0.15
   AND bp_mvi_json_number(p.validation -> 'stability' -> 'recent' -> 'mvi_mean_ic') >= 0.20
   AND bp_mvi_json_number(p.validation -> 'stability' -> 'recent' -> 'risk_mdd_mean_ic') > 0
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
    '唯一公开 MVI 视图（v2）：只返回当前唯一已批准、证据哈希一致、严格布尔通过且满足 KPI 阈值（IC/ICIR/p<0.01/最大回撤/稳定性/覆盖率）的 mvi_daily_v2 版本；旧周频版本、v1 与未审批研究证据永不兜底';

COMMIT;
