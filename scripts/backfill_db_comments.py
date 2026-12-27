# -*- coding: utf-8 -*-
"""为 bp_next 缺失列注释的表补 COMMENT ON COLUMN（数据字典式中文说明）。

背景（2026-12-27 二次审计 A7）：public 业务表约 700 列缺少列注释。本脚本读取
``pg_description`` 中缺失注释的列，按统一词表生成说明并（--apply）写入；
可用 ``--emit-sql`` 同时导出幂等 SQL（ddl/106_column_comments.sql）供复现。

安全：默认 dry-run；--apply 守卫 bp_next / bp_next_*；只写 COMMENT，不改数据/结构。
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import Optional, Sequence

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TARGET_DB = ("bp_next", "bp_next_x")

COMMON: dict[str, str] = {
    # 主键 / 关联
    "id": "自增主键",
    "portfolio_id": "组合 ID（bp_portfolio）",
    "user_id": "用户 ID（bp_user）",
    "owner_user_id": "所有者用户 ID",
    "actor_user_id": "操作者用户 ID",
    "deal_id": "场外交易 ID（bp_otc_deal）",
    "task_id": "任务 ID（bp_task）",
    "run_id": "运行 ID",
    "refresh_id": "刷新运行 ID",
    "index_code": "指数代码",
    "stock_code": "A 股股票代码（6 位）",
    "etf_code": "ETF 代码（6 位）",
    "fund_code": "基金代码（6 位）",
    "contract_code": "合约代码（如 BTCUSDT）",
    "contract_symbol": "期货合约代码",
    "symbol": "标的代码",
    "code": "代码",
    "basket_id": "篮子 ID（bp_basket）",
    "log_id": "日志 ID",
    "audit_id": "审计日志 ID",
    "client_id": "OAuth 客户端 ID",
    "token_id": "令牌 ID",
    "access_token_id": "访问令牌 ID",
    "family_id": "令牌家族 ID",
    "issue_id": "质量问题 ID",
    "history_id": "历史记录 ID",
    "config_id": "配置 ID",
    "series_code": "宏观序列代码",
    "wind_code": "Wind 代码",
    "alias_code": "别名代码",
    "canonical_code": "规范指数代码",
    "entity_id": "实体 ID",
    "entity_type": "实体类型",
    "subject_key": "主题键",
    # 时间
    "trade_date": "交易日",
    "cal_date": "日历日期",
    "as_of": "截止日",
    "as_of_date": "截止日期",
    "as_of_ts": "截止时间戳",
    "created_at": "创建时间",
    "updated_at": "更新时间",
    "captured_at": "采集/写入时间（PIT 审计）",
    "computed_at": "计算时间",
    "checked_at": "检查时间",
    "started_at": "开始时间",
    "finished_at": "结束时间",
    "expires_at": "过期时间",
    "consumed_at": "消费时间",
    "revoked_at": "撤销时间",
    "approved_at": "审批时间",
    "last_used_at": "最近使用时间",
    "last_call_at": "最近调用时间",
    "last_checked_at": "最近检查时间",
    "last_success_at": "最近成功时间",
    "last_valued_at": "最近估值时间",
    "last_sync_at": "最近同步时间",
    "priced_at": "定价时间",
    "detected_at": "检测时间",
    "created_by": "创建人",
    "updated_by": "更新人",
    "resolved_at": "解决时间",
    "next_retry_at": "下次重试时间",
    "usage_date": "用量日期",
    "stat_date": "统计日期",
    "effective_date": "生效日期",
    "effective_start_date": "有效开始日期",
    "target_trade_date": "目标交易日",
    "last_data_trade_date": "最近数据交易日",
    "last_result_trade_date": "结果对应交易日",
    "last_success_date": "最近成功日期",
    "last_trade_date": "最近交易日",
    "data_as_of_date": "数据截止日",
    "expected_trade_date": "应到交易日",
    "ts": "时间戳",
    "first_seen_at": "首次出现时间",
    "rotated_at": "轮换时间",
    "approved_by": "审批人",
    "logical_source": "逻辑来源组",
    # 行情 / 估值
    "open": "开盘价",
    "high": "最高价",
    "low": "最低价",
    "close": "收盘价",
    "volume": "成交量",
    "amount": "成交额",
    "pct_change": "日涨跌幅(%)",
    "turnover_rate": "换手率(%)",
    "turnover": "成交额/换手",
    "ret": "收益率",
    "ret_1m": "近1月收益(%)",
    "ret_3m": "近3月收益(%)",
    "ret_6m": "近6月收益(%)",
    "ret_12m": "近12月收益(%)",
    "ret_1y": "近1年收益(%)",
    "ret_2y": "近2年收益(%)",
    "ret_3y": "近3年收益(%)",
    "ret_5y": "近5年收益(%)",
    "ret_3y_ann": "近3年年化收益(%)",
    "ret_5y_ann": "近5年年化收益(%)",
    "ytd": "年初至今收益(%)",
    "nav": "单位净值",
    "acc_nav": "累计净值",
    "close_price": "收盘价/指数点位",
    "price": "价格",
    "spot_price": "现货价格",
    "futures_price": "期货价格",
    "basis": "基差（期货-现货）",
    "premium_rate": "基差/升贴水率(%)",
    "ann_premium_rate": "年化升贴水率(%)",
    "days_to_expiry": "距到期日天数",
    "contract_type": "合约类型（当月/次月/当季/下季）",
    "variety": "期货品种（IF/IH/IC/IM）",
    "pre_settle": "昨结算价",
    "settle": "结算价",
    "open_interest": "持仓量",
    "oi_close": "当日未平仓量（收盘）",
    "oi_contracts": "未平仓合约张数",
    "oi_notional_usd": "未平仓名义额（USD）",
    "top_account_ratio": "大户多空账户比",
    "top_position_ratio": "大户多空持仓比",
    "long_short_account_ratio": "全市场多空账户比",
    "funding_rate": "资金费率",
    "funding_rate_avg": "当日资金费率均值",
    "funding_time": "资金费率结算时间",
    "mark_price": "标记价格",
    "index_price": "指数价格",
    "long_short_ratio": "多空比",
    "taker_buy_sell_ratio": "主动买卖量比",
    "basis_pct": "基差率(%)",
    "exchange": "交易所",
    "asset": "资产",
    "asset_a": "资产 A",
    "asset_b": "资产 B",
    "pair_key": "资产对键",
    "method": "方法",
    "corr_3m": "3个月滚动相关系数",
    "corr_6m": "6个月滚动相关系数",
    "corr_9m": "9个月滚动相关系数",
    "corr_12m": "12个月滚动相关系数",
    "corr_matrix": "相关系数矩阵(JSON)",
    "cov_matrix": "协方差矩阵(JSON)",
    "adjust": "复权口径（bfq/hfq）",
    "source": "数据来源",
    "sources_used": "使用的来源列表",
    "provider": "数据提供方",
    "calc_src": "估值口径来源",
    "primary_src": "主口径来源",
    "primary_value": "主口径值",
    "benchmark_source": "基准来源",
    "benchmark_code": "基准代码",
    "benchmark_symbol": "基准代码",
    "benchmark_key": "基准键",
    "benchmark_nav": "基准净值",
    "bench_ret": "基准收益",
    "row_hash": "行内容哈希（去重/审计）",
    "is_primary": "是否主口径",
    "is_weekly": "是否周频标记（历史采集口径）",
    "is_backup": "是否回退源",
    "is_enabled": "是否启用",
    "is_active": "是否有效/在市",
    "is_deleted": "是否删除",
    "is_demo": "是否示例",
    "is_example": "是否示例交易",
    "is_tracked": "是否跟踪指数",
    "is_trading": "是否交易日",
    "is_eligible": "是否符合资格",
    "has_volume": "是否有成交量",
    "has_quote": "是否有行情",
    "is_lof": "是否 LOF",
    "is_feeder": "是否联接基金",
    # 估值指标
    "pe_ttm": "滚动市盈率(TTM)",
    "pb": "市净率",
    "pe_static": "静态市盈率",
    "dividend_yield_ttm": "近12个月股息率(%)",
    "dividend_yield_lyr": "上年度股息率(%)",
    "erp": "股权风险溢价(%)",
    "roe_ttm": "净资产收益率TTM(%)",
    "roa_ttm": "总资产收益率TTM(%)",
    "bond10y": "10年国债收益率(%)",
    "pe_percentile": "PE分位(%)",
    "pb_percentile": "PB分位(%)",
    "dividend_percentile": "股息率分位(%)",
    "erp_percentile": "ERP分位(%)",
    "pct": "分位值(%)",
    "mean": "均值",
    "sd": "标准差",
    "p20": "20 分位值",
    "p50": "50 分位值",
    "p80": "80 分位值",
    "min_value": "区间最小值",
    "max_value": "区间最大值",
    "sample_size": "样本数",
    "window_key": "窗口键（1y/3y/5y/10y/all）",
    "metric": "指标",
    "value": "值",
    "unit": "单位",
    "level": "水平",
    "pe_basis": "PE 口径说明",
    "pb_basis": "PB 口径说明",
    "div_basis": "股息口径说明",
    "level_pe": "PE 等级",
    "level_pb": "PB 等级",
    "level_dividend": "股息率等级",
    "cheap_score": "便宜度评分",
    "pe_equal": "PE 等权值",
    "pe_median": "PE 中位数",
    "pb_equal": "PB 等权值",
    "pb_median": "PB 中位数",
    "pct_pe": "PE 分位(%)",
    "pct_pb": "PB 分位(%)",
    "max_deviation": "最大偏离",
    "threshold": "阈值",
    "rank": "排名",
    "ratio": "比率",
    "rel_diff": "相对差异",
    "check_src": "校验来源",
    "check_value": "校验值",
    "valuation_score": "估值分（0=便宜,100=昂贵）",
    "risk_score": "风险分（0=安全,100=过热）",
    "mvi": "市场估值指数（机会方向，高分=机会强）",
    "regime": "市场状态",
    "factors": "因子明细(JSON)",
    "weights": "权重(JSON)",
    "quadrant": "象限",
    "quadrant_weights": "象限权重(JSON)",
    "target_weights": "目标权重(JSON)",
    "prev_weights": "上期权重",
    "weight": "权重",
    "max_weight": "单资产权重上限",
    "lookback_days": "回看交易日数",
    "window_days": "窗口天数",
    "horizon_days": "前瞻期限（天）",
    "factor_name": "因子名",
    "rank_ic": "Spearman Rank IC",
    "pearson_ic": "Pearson IC",
    "icir": "ICIR（IC 均值/标准差）",
    "t_stat": "t 统计量",
    "p_value": "p 值",
    "sample_n": "样本数",
    "validation": "验证证据(JSON)",
    "evidence_hash": "证据哈希（SHA-256）",
    "method_version": "方法版本",
    "ic_val_1y": "估值分 1 年 IC",
    "ic_risk_1y": "风险分 1 年 IC",
    "ic_mvi_1y": "MVI 1 年 IC",
    "icir_1y": "MVI 1 年 ICIR",
    # 组合 / 篮子 / OTC
    "name": "名称",
    "description": "描述",
    "asset_class": "资产类别",
    "category": "分类",
    "market": "市场",
    "board": "板块",
    "short_name": "简称",
    "publisher": "发布商",
    "index_type": "指数类型",
    "base_date": "基日",
    "base_point": "基点",
    "intro": "简介",
    "income_method": "收益处理方式",
    "weight_method": "加权方式",
    "status": "状态",
    "error": "错误信息",
    "last_error": "最近错误信息",
    "errors": "错误列表",
    "result": "结果(JSON)",
    "result_version": "结果版本号",
    "result_updated_at": "结果更新时间",
    "last_run_params": "回测时参数快照(JSON)",
    "last_run_id": "最近运行 ID",
    "last_task_id": "最近任务 ID",
    "last_status": "最近状态",
    "last_greeks": "最新希腊值(JSON)",
    "last_price": "最新价格",
    "last_present_notional": "最新现值",
    "current_pnl": "当前盈亏",
    "product_type": "产品类型",
    "engine": "定价引擎",
    "underlying_symbol": "挂钩标的",
    "underlying_source": "挂钩标的来源",
    "fee_rate": "费率",
    "risk_free_rate": "无风险利率",
    "rebalance_band": "再平衡阈值（绝对值）",
    "slippage_rate": "滑点率",
    "stamp_duty_rate": "印花税率",
    "max_dd_1y": "近1年最大回撤(%)",
    "ann_vol_1y": "近1年年化波动(%)",
    "tracking_error_1y": "近1年跟踪误差(%)",
    "info_ratio_1y": "近1年信息比率",
    "n_obs": "观测数",
    "delta": "Delta 希腊值",
    "contributions": "归因贡献(JSON)",
    "risk_factors": "风险因子(JSON)",
    "terms": "合约条款(JSON)",
    # 任务 / ETL / 质量
    "args_summary": "参数摘要",
    "progress_current": "当前进度",
    "progress_total": "总进度",
    "progress_message": "进度消息",
    "latency_ms": "延迟(ms)",
    "p95_latency_ms": "P95 延迟(ms)",
    "avg_latency_ms": "平均延迟(ms)",
    "attempts": "尝试次数",
    "ok": "是否成功",
    "failed": "是否失败",
    "error_code": "错误码",
    "rows": "行数",
    "rows_written": "写入行数",
    "wave": "波次",
    "channel": "通道",
    "tool_name": "工具名",
    "request_hash": "请求哈希",
    "resource": "资源",
    "action": "操作",
    "scope": "范围",
    "detail": "详情(JSON)",
    "payload": "负载(JSON)",
    "dataset": "数据集",
    "kind": "类型",
    "severity": "严重度",
    "reason": "原因",
    "note": "备注",
    "notes": "说明",
    "key": "键",
    "state": "状态",
    "clean_rows": "清洗行数",
    "raw_rows": "原始行数",
    "last_raw_date": "最近原始行情日期",
    "last_clean_date": "最近清洗行情日期",
    "last_probe_ms": "最近探测耗时(ms)",
    "lag_trading_days": "滞后交易日数",
    "achieved_coverage": "达成覆盖率",
    "target_coverage": "目标覆盖率",
    "coverage_today": "今日覆盖率",
    "banned_count": "熔断次数",
    "duration_ms": "耗时(ms)",
    "resources": "资源",
    "tool": "工具名",
    "client_name": "OAuth 客户端名称",
    "grant_types": "授权类型",
    "redirect_uris": "回调地址列表",
    "redirect_uri": "回调地址",
    "token_endpoint_auth_method": "令牌端点认证方式",
    "code_challenge": "PKCE code_challenge",
    "code_hash": "授权码哈希",
    "requested_scope": "请求权限范围",
    "approved_scope": "批准权限范围",
    "response_type": "响应类型",
    "state": "状态/防重放 state",
    "nonce": "OIDC nonce",
    # 鉴权 / 用户
    "email": "邮箱",
    "password_hash": "密码哈希",
    "role": "角色",
    "totp_enabled": "是否启用 TOTP",
    "totp_secret": "TOTP 密钥",
    "github_id": "GitHub 用户 ID",
    "login": "GitHub 登录名",
    "avatar_url": "头像 URL",
    "html_url": "主页 URL",
    "public_repos": "公开仓库数",
    "github_created_at": "GitHub 注册时间",
    "recent_public_events": "近期公开活动",
    "eligibility_reason": "资格校验说明",
    "token_hash": "令牌哈希",
    "token_prefix": "令牌前缀",
    "revoked": "是否已撤销",
    "session_hash": "会话哈希",
    "browser_hash": "浏览器指纹哈希",
    "display_name": "显示名称",
    "portfolio_limit": "组合数量上限（NULL=无限）",
    "can_manage_assets": "是否可管理资产",
    "risk_grade": "风险等级",
    "manager": "基金经理",
    "fund_type": "基金类型",
    "management_fee": "管理费率",
    "custody_fee": "托管费率",
    "established_date": "成立日期",
    "fund_scale": "基金规模（亿元）",
    "benchmark": "业绩比较基准",
    "fund_scale_as_of": "规模截止日",
    "catalog_captured_at": "目录采集时间",
    "profile_captured_at": "详情采集时间",
    "company_name": "基金公司",
    "is_etf": "是否 ETF",
    "is_delisted": "是否退市",
    "listed_at": "上市日期",
    "delisted_at": "退市日期",
    "aum": "规模（元）",
    "aum_sum": "合计规模（元）",
    "fund_count": "基金数",
    "zone": "时区",
    "label": "标签",
    "labels": "标签(JSON)",
    "sort_order": "排序序号",
    "display_order": "展示顺序",
    "path": "路径",
    "raw": "原始内容(JSON)",
    "data_as_of": "数据截止日",
    "prev_validation": "上次验证证据",
    "metrics": "指标快照(JSON)",
    "last_date": "最近一条数据日期",
    "first_date": "首条数据日期",
    "base_asset": "基础资产（如 BTC）",
    "quote_asset": "计价资产（如 USDT）",
    "quote_volume": "成交额（计价资产）",
    "akshare_func": "旧版 akshare 函数名（兼容字段，现直连 HTTP）",
    "symbol_hint": "代码书写提示",
    "high_all": "历史最高点位",
    "close_52w_ago": "52 周前收盘点位",
    "change_pct": "日涨跌幅(%)",
    "change_52w_pct": "52 周涨跌幅(%)",
    "position_52w_pct": "52 周区间位置(%)",
    "price_trade_date": "对应价格交易日",
    "used_count": "已使用次数",
    "start_date": "数据起始日期（首拉成功回写）",
    "celery_id": "Celery 任务 ID",
    "task_type": "任务类型",
}

# 表级覆盖（列名同名但语义不同时使用）
TABLE_OVERRIDES: dict[tuple[str, str], str] = {
    ("bp_crypto_top_ratio_history", "ts"): "采集时间戳（高频，UTC）",
    ("bp_task", "state"): "任务状态（pending/running/done/error）",
    ("bp_task", "method"): "任务方法/类型",
    ("bp_etl_quality_issue", "kind"): "问题类型（audit:* / scale_mismatch 等）",
    ("bp_etl_quality_issue", "detail"): "问题详情(JSON)",
    ("bp_etl_quality_issue", "reason"): "问题原因",
    ("bp_clients", "redirect_uris"): "OAuth 客户端回调地址列表",
    ("bp_oauth_authorization_code", "state"): "OAuth state（防重放，一次性）",
    ("bp_mvi_daily", "factors"): "因子明细(JSON：估值/风险分项)",
    ("bp_mvi_daily", "weights"): "MA 周期与权重配置(JSON)",
    ("bp_macro_observation", "value"): "观测值",
}


def connect_pg():
    import psycopg  # noqa: PLC0415

    from bp_ingest.config import load_config  # noqa: PLC0415

    return psycopg.connect(load_config().db.conninfo())


def ensure_target(conn) -> str:
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        row = cur.fetchone()
    db = str(row[0]) if row else ""
    if db not in TARGET_DB:
        raise RuntimeError(f"refusing to run on database={db!r}, target={'/'.join(TARGET_DB)}")
    return db


def _quote_literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def fetch_missing(conn) -> list[tuple[str, str, str]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod)
              FROM pg_class c
              JOIN pg_namespace n ON n.oid = c.relnamespace
              JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
             WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
               AND c.relname NOT LIKE '%%_bak_20261227'
               AND col_description(c.oid, a.attnum) IS NULL
             ORDER BY c.relname, a.attnum
            """
        )
        return [(str(r[0]), str(r[1]), str(r[2])) for r in cur.fetchall()]


def build_statements(missing: list[tuple[str, str, str]]) -> tuple[list[str], list[str]]:
    sqls: list[str] = []
    unmapped: list[str] = []
    for table, col, dtype in missing:
        text = TABLE_OVERRIDES.get((table, col)) or COMMON.get(col)
        if not text:
            unmapped.append(f"{table}.{col}")
            continue
        sqls.append(
            f"COMMENT ON COLUMN public.{table}.{col} IS {_quote_literal(text)};"
        )
    return sqls, unmapped


def run(args: argparse.Namespace) -> int:
    conn = connect_pg()
    try:
        db = ensure_target(conn) if args.apply else "dry-run"
        missing = fetch_missing(conn)
        sqls, unmapped = build_statements(missing)
        print(
            f"[comments] db={db} missing={len(missing)} comments={len(sqls)} unmapped={len(unmapped)} apply={bool(args.apply)}",
            flush=True,
        )
        if unmapped:
            print("unmapped sample:", ", ".join(unmapped[:30]), flush=True)
        if args.emit_sql:
            header = (
                "-- 106: 列注释回填（由 scripts/backfill_db_comments.py --emit-sql 生成；幂等）\n"
                "-- 仅 bp_next / bp_next_*；COMMENT ON COLUMN 不影响数据。\n\nBEGIN;\n\n"
            )
            with open(args.emit_sql, "w", encoding="utf-8") as fh:
                fh.write(header + "\n".join(sqls) + "\n\nCOMMIT;\n")
            print(f"wrote {len(sqls)} statements to {args.emit_sql}", flush=True)
        if args.apply and sqls:
            with conn.cursor() as cur:
                for stmt in sqls:
                    cur.execute(stmt)
            conn.commit()
            print("applied", flush=True)
        return 0
    finally:
        conn.close()


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Backfill missing column comments on bp_next")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--emit-sql", default=None, help="写出幂等 SQL 文件路径")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
