"""质量门：OHLC 合规、覆盖率、行数、交叉源一致性、hfq/bfq 比率漂移、新鲜度。

设计 §8。原则：任何不达标都必须落 bp_etl_quality_issue（可视化/可审计），
但"未追平"不终止流程（orchestrator 继续无限追赶）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from typing import Iterable, Sequence

from bp_etl.adapters.base import Bar, NavRow

DEFAULT_TOLERANCES = {"bfq": 0.001, "hfq": 0.003}  # 收盘差 / 收益率差


@dataclass(frozen=True)
class QualityIssue:
    dataset: str
    kind: str  # ohlc / coverage / row_delta / cross_source / ratio_drift / freshness / future
    severity: str  # info / warn / error
    symbol: str | None = None
    trade_date: date | None = None
    detail: dict = field(default_factory=dict)


@dataclass
class QualityReport:
    ok: bool
    coverage: float
    issues: list[QualityIssue] = field(default_factory=list)

    @property
    def errors(self) -> list[QualityIssue]:
        return [issue for issue in self.issues if issue.severity == "error"]


def sanitize_bars(
    dataset: str, bars: Sequence[Bar], *, today: date | None = None
) -> tuple[list[Bar], list[QualityIssue]]:
    """过滤非法行并记录 issue：OHLC 完整性、负量、未来日期。"""
    today = today or date.today()
    good: list[Bar] = []
    issues: list[QualityIssue] = []
    for bar in bars:
        reason: str | None = None
        values = {key: getattr(bar, key) for key in ("open", "high", "low", "close", "volume", "amount", "pct_change")}
        if bar.trade_date > today:
            reason = "future_date"
        elif any(v is not None and not math.isfinite(v) for v in values.values()):
            reason = "nonfinite"
        elif not bar.close or bar.close <= 0:
            reason = "close_non_positive"
        elif bar.volume is not None and bar.volume < 0:
            reason = "negative_volume"
        elif bar.amount is not None and bar.amount < 0:
            reason = "negative_amount"
        else:
            ohlc = [value for value in (bar.open, bar.high, bar.low) if value is not None]
            if bar.low is not None and bar.high is not None and bar.low > bar.high:
                reason = "low_gt_high"
            elif bar.low is not None and bar.low > bar.close:
                reason = "low_gt_close"
            elif bar.high is not None and bar.high < bar.close:
                reason = "high_lt_close"
            elif bar.open is not None and bar.low is not None and bar.open < bar.low:
                reason = "low_gt_open"
            elif bar.open is not None and bar.high is not None and bar.open > bar.high:
                reason = "high_lt_open"
            elif ohlc and min(ohlc) <= 0:
                reason = "non_positive_price"
        if reason is None:
            good.append(bar)
        else:
            issues.append(
                QualityIssue(
                    dataset=dataset, kind=reason, severity="error",
                    symbol=bar.symbol, trade_date=bar.trade_date,
                    detail={
                        **{k: v if v is None or math.isfinite(v) else str(v) for k, v in values.items()},
                        "adjust": bar.adjust, "source": bar.source,
                    },
                )
            )
    return good, issues


def sanitize_navs(
    rows: Sequence[NavRow], trade_date: date, codes: Sequence[str],
) -> tuple[list[NavRow], list[QualityIssue]]:
    """一个份额和净值日只发布一条无争议的观测。不得用价格或前值补缺。"""
    eligible = set(codes)
    good: dict[str, NavRow] = {}
    disputed: set[str] = set()
    issues: list[QualityIssue] = []
    for row in rows:
        code = row.fund_code
        reason = None
        previous = good.get(code)
        if row.trade_date != trade_date or code not in eligible:
            reason = "unexpected_nav"
        elif not row.nav or not math.isfinite(row.nav) or row.nav <= 0 or (
            row.acc_nav is not None and (not math.isfinite(row.acc_nav) or row.acc_nav <= 0)
        ):
            reason = "invalid_nav"
        elif previous and (
            previous.nav != row.nav or
            any(a is not None and b is not None and a != b for a, b in (
                (previous.acc_nav, row.acc_nav), (previous.growth_pct, row.growth_pct),
                (previous.distribution, row.distribution),
            ))
        ):
            reason = "conflicting_nav"
            disputed.add(code)
            good.pop(code)
        elif code not in disputed and (not previous or row.source == "em_lsjz"):
            good[code] = row
        if reason:
            issues.append(QualityIssue(
                "fund_nav", reason, "error", code, row.trade_date,
                {"source": row.source, "nav": str(row.nav), "acc_nav": str(row.acc_nav),
                 "previous": str(previous) if previous else None},
            ))
    return list(good.values()), issues


def evaluate(
    dataset: str,
    trade_date: date,
    adjust: str,
    bars: Sequence[Bar],
    expected_count: int,
    *,
    coverage_min: float,
    previous_count: int | None = None,
    row_delta_floor: float = 0.98,
) -> QualityReport:
    """单 (dataset, adjust) 单日覆盖率/行数门。bars 应已 sanitize。"""
    issues: list[QualityIssue] = []
    symbols = {bar.symbol for bar in bars if bar.trade_date == trade_date}
    coverage = (len(symbols) / expected_count) if expected_count > 0 else 0.0
    if expected_count > 0 and coverage < coverage_min:
        issues.append(
            QualityIssue(
                dataset=dataset, kind="coverage", severity="error", trade_date=trade_date,
                detail={"coverage": round(coverage, 4), "expected": expected_count, "got": len(symbols)},
            )
        )
    if previous_count and previous_count > 0:
        if len(symbols) < int(previous_count * row_delta_floor):
            issues.append(
                QualityIssue(
                    dataset=dataset, kind="row_delta", severity="warn", trade_date=trade_date,
                    detail={"previous": previous_count, "got": len(symbols), "adjust": adjust},
                )
            )
    last_dates = {bar.trade_date for bar in bars}
    if bars and trade_date not in last_dates:
        issues.append(
            QualityIssue(
                dataset=dataset, kind="freshness", severity="error", trade_date=trade_date,
                detail={"last_dates": sorted(str(d) for d in last_dates)[-3:]},
            )
        )
    ok = not any(issue.severity == "error" for issue in issues)
    return QualityReport(ok=ok, coverage=coverage, issues=issues)


def cross_source_issues(
    dataset: str,
    adjust: str,
    primary: Sequence[Bar],
    check: Sequence[Bar],
    *,
    tolerance_ratio: float | None = None,
) -> list[QualityIssue]:
    """双源同日收盘比对：bfq 差 ≤0.1%，hfq 用收益率差 ≤0.3%。"""
    tol = tolerance_ratio if tolerance_ratio is not None else DEFAULT_TOLERANCES.get(adjust, 0.003)
    def grouped(bars: Sequence[Bar]) -> dict[str, dict[date, float]]:
        out: dict[str, dict[date, float]] = {}
        for bar in bars:
            if bar.adjust == adjust and bar.close > 0 and math.isfinite(bar.close):
                out.setdefault(bar.symbol, {})[bar.trade_date] = bar.close
        return out

    left, right = grouped(primary), grouped(check)
    issues = []
    for symbol in sorted(left.keys() & right.keys()):
        a, b = left[symbol], right[symbol]
        common = sorted(a.keys() & b.keys())
        for i, day in enumerate(common):
            if adjust == "bfq":
                x, y = a[day], b[day]
                diff = abs(x / y - 1)
                detail = {"primary": x, "check": y}
            elif i:
                previous = common[i - 1]
                x, y = a[day] / a[previous] - 1, b[day] / b[previous] - 1
                diff = abs(x - y)
                detail = {"previous": str(previous), "primary_ret": x, "check_ret": y}
            else:
                continue
            if diff > tol:
                issues.append(QualityIssue(
                    dataset, "cross_source", "warn", symbol, day,
                    {**detail, "adjust": adjust, "diff": diff, "tolerance": tol},
                ))
    return issues


def ratio_drift_issues(
    dataset: str,
    symbol: str,
    bfq_bars: Sequence[Bar],
    hfq_bars: Sequence[Bar],
    *,
    max_change: float = 0.005,
) -> list[QualityIssue]:
    """hfq/bfq 比率除权日外应为常数；非除权日变化 >max_change 记 warn。

    注意：除权日比率变化属合法，故只记 warn 不记 error（由人工/下一轮校验）。
    """
    bfq = {bar.trade_date: bar.close for bar in bfq_bars if bar.close}
    hfq = {bar.trade_date: bar.close for bar in hfq_bars if bar.close}
    dates = sorted(set(bfq) & set(hfq))
    issues: list[QualityIssue] = []
    previous_ratio: float | None = None
    for day in dates:
        ratio = hfq[day] / bfq[day] if bfq[day] else None
        if ratio is None:
            continue
        if previous_ratio is not None and previous_ratio > 0:
            change = abs(ratio / previous_ratio - 1.0)
            if change > max_change:
                issues.append(
                    QualityIssue(
                        dataset=dataset, kind="ratio_drift", severity="warn",
                        symbol=symbol, trade_date=day,
                        detail={"previous_ratio": previous_ratio, "ratio": ratio, "change": change},
                    )
                )
        previous_ratio = ratio
    return issues
