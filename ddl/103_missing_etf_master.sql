-- 103: 补齐 bp_fund_master 缺失的 14 只 ETF 主数据
--
-- 背景（2026-12-27 数据层审计 A2）：
--   bp_index_tracker_fund 登记了 14 只跟踪基金（SH526020/SH526080/SH560430/SH561270/SH561860/
--   SH562210/SH562630/SH562690/SH588490/SH589610/SH589910/SZ158088/SZ158091/SZ158110），
--   但 bp_fund_master 无裸码记录 → seed_fund_aliases 无法建立别名，基金检索/净值/TE 关联缺失。
--   其中 13 只在 bp_etf_master（新浪基金列表）已有官方名称；589910 不在 bp_etf_master
--   （东财 FundMNBasicInformation / 新浪 hq 均为「科创半导体ETF易方达」，对应中证 950125）。
--
-- 幂等：按 fund_code upsert，仅补名称与 is_etf；不改动已有行的其他字段。仅 bp_next / bp_next_*。

BEGIN;

DO $$
BEGIN
    IF current_database() <> 'bp_next'
       AND current_database() NOT LIKE 'bp\_next\_%' ESCAPE '\' THEN
        RAISE EXCEPTION
            'ddl/103_missing_etf_master.sql 只能用于 bp_next 或 bp_next_*，当前库: %',
            current_database();
    END IF;
END $$;

INSERT INTO public.bp_fund_master (fund_code, name, is_etf)
SELECT right(etf_code, 6), name, true
FROM public.bp_etf_master
WHERE etf_code IN (
    '526020', '526080', '560430', '561270', '561860', '562210', '562630',
    '562690', '588490', '589610', '158088', '158091', '158110'
)
ON CONFLICT (fund_code) DO UPDATE SET
    name = EXCLUDED.name,
    is_etf = true,
    updated_at = now();

INSERT INTO public.bp_fund_master (fund_code, name, is_etf)
VALUES ('589910', '科创半导体ETF易方达', true)
ON CONFLICT (fund_code) DO UPDATE SET
    name = EXCLUDED.name,
    is_etf = true,
    updated_at = now();

COMMIT;
