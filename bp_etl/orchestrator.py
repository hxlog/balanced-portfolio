"""数据集波次编排：收盘确认 → 抓取 → 写库 → 质量门 → 覆盖 → 未达标 backfill。

核心语义（设计与 Q 指示）：
- **无硬停**：单波未达标不终止；按 10→30 分钟退避无限重试（跨交易日由 backlog 续跑），
  直到 `bp_etl_dataset_state.last_success_date` 追平最新确认交易日；
- 目标时点只用于升级告警（管理页红黄绿），不用于停止；
- 幂等：同 dataset 用 Postgres advisory lock 防重入；重复波次 UPSERT 安全；
- 收盘确认：A 15:10 / HK 16:15 / FUND 20:00（CST），未确认不写当日；
- **backlog 默认无限重试**：跨交易日的历史缺口默认永不过期（长假/源故障 >5 天
  造成的缺口必须最终补齐）。只有显式设置 `BP_ETL_BACKLOG_MAX_AGE_DAYS=<正整数>`
  才会丢弃超期历史日期，且丢弃时写 `bp_etl_quality_issue` 告警（管理端
  data-health issues 可见），绝不静默丢数；`0`/未设置/非法值均视为关闭。
"""

from __future__ import annotations

import inspect
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any, Callable, Mapping, Protocol, Sequence

from bp_etl.channels import ChannelManager
from bp_etl.config import EtlConfig
from bp_etl.health import (
    RunRecord,
    clear_backlog,
    due_backlog,
    due_backlog_dates,
    ensure_backlog_date,
    finish_run,
    prune_backlog_symbols,
    record_issues,
    record_source_health,
    start_run,
    touch_backlog_date,
    upsert_backlog,
    upsert_dataset_state,
)
from bp_etl.quality import QualityIssue, QualityReport, evaluate, sanitize_bars, sanitize_navs
from bp_etl.registry import REGISTRY, DatasetSpec
from bp_etl.writer import refresh_coverage, write_bars, write_navs
from bp_ingest.holidays_hk import (
    hk_trading_days_between,
    is_hk_holiday,
    latest_hk_trading_day_on_or_before,
    previous_hk_trading_day,
)

logger = logging.getLogger(__name__)

CN = timezone(timedelta(hours=8))
CLOSE_TIMES: dict[str, dtime] = {"A": dtime(15, 10), "HK": dtime(16, 15), "FUND": dtime(20, 0)}
RETRY_INITIAL = timedelta(minutes=10)
RETRY_MAX = timedelta(minutes=30)
POLL_SECONDS = 60
# 旧链清洗刷新节流（避免每次 catching_up 重试都跑 747 标的清洗）
LEGACY_CLEAN_MIN_INTERVAL = timedelta(hours=4)


class DatasetRunner(Protocol):
    """每个 dataset 的可注入执行器（T10 的 datasets 模块提供）。"""

    spec: DatasetSpec

    def universe(self, conn: Any) -> list[str]: ...

    def fetch(
        self,
        adjust: str,
        codes: Sequence[str],
        trade_date: date,
        channels: ChannelManager,
    ) -> list[Any]: ...


@dataclass
class WaveResult:
    dataset: str
    adjust: str
    trade_date: date
    wave: int = 1
    fetched: int = 0
    written: int = 0
    coverage: float = 0.0
    missing: int = 0
    ok: bool = False
    skipped: bool = False
    skip_reason: str = ""
    issues: list[QualityIssue] = field(default_factory=list)
    next_retry_in: timedelta | None = None


def _accepts_kwarg(func: Any, name: str) -> bool:
    """判断 runner 的 fetch 是否接受某个关键字参数（兼容旧 runner）。"""
    if func is None:
        return False
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):
        return False
    for parameter in signature.parameters.values():
        if parameter.name == name:
            return True
        if parameter.kind is inspect.Parameter.VAR_KEYWORD:
            return True
    return False


def retry_interval(wave: int) -> timedelta:
    """退避：第 1 波后 10min，之后每波及 +5min，封顶 30min（永不放弃）。"""
    interval = RETRY_INITIAL + timedelta(minutes=5 * max(0, wave - 1))
    return min(interval, RETRY_MAX)


def default_conn_factory(config: EtlConfig) -> Callable[[], Any]:
    """返回「调用即得连接」的工厂（run_wave 显式管理连接；run_due/run_backlog 用
    `with factory() as conn:`——psycopg 连接的上下文管理会在退出时 commit+close）。"""
    from bp_ingest.db import open_connection

    return lambda: open_connection(config.db)


def _now_cn() -> datetime:
    return datetime.now(CN)


class Orchestrator:
    def __init__(
        self,
        config: EtlConfig,
        runners: Mapping[str, DatasetRunner] | None = None,
        *,
        conn_factory: Callable[[], Any] | None = None,
        channel_manager: ChannelManager | None = None,
        now_fn: Callable[[], datetime] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        write_enabled: bool | None = None,
    ) -> None:
        self.config = config
        if runners is None:
            from bp_etl.datasets import get_runners  # noqa: PLC0415

            runners = get_runners(config)
        self.runners: dict[str, DatasetRunner] = dict(runners)
        self.channels = channel_manager or ChannelManager(config)
        self._conn_factory = conn_factory or default_conn_factory(config)
        self._now_fn = now_fn or _now_cn
        self._sleep = sleep_fn
        self._write_enabled = config.write_enabled if write_enabled is None else write_enabled
        self._last_retry: dict[tuple[str, str], datetime] = {}
        self._warned: set[tuple[str, str]] = set()
        self._backlog_cursor: tuple[str, str] | None = None
        self._legacy_clean_last: datetime | None = None
        # backlog 历史日期保留上限（自然日）：**默认关闭 = 永不丢弃**（None）。
        # 长假/源故障导致缺口 >5 天时，静默丢弃会留下永久空洞，必须保持跨日无限
        # 重试语义。仅当显式设置 BP_ETL_BACKLOG_MAX_AGE_DAYS>0 才丢弃超期日期，
        # 且丢弃时写 bp_etl_quality_issue 告警（见 _record_backlog_expired）。
        raw_age = (os.getenv("BP_ETL_BACKLOG_MAX_AGE_DAYS") or "").strip()
        self._backlog_max_age_days: int | None = None
        if raw_age:
            try:
                parsed = int(raw_age)
            except ValueError:
                logger.warning(
                    "BP_ETL_BACKLOG_MAX_AGE_DAYS=%r 非法（需正整数），保持默认关闭（不丢弃历史缺口）",
                    raw_age,
                )
            else:
                # 0 / 负数 = 明确关闭；正整数 = 显式开启超期丢弃
                self._backlog_max_age_days = parsed if parsed > 0 else None
        # 漏日重放窗口（自然日）：last_success 与确认日间隔超过该值时不自动重放（避免
        # 单轮 run_due 顺序重放几十天把当日 SLA 拖死），只记录质量告警交人工/rebuild。
        raw_replay = (os.getenv("BP_ETL_REPLAY_MAX_DAYS") or "").strip()
        self._replay_max_days = 15
        if raw_replay:
            try:
                parsed_replay = int(raw_replay)
            except ValueError:
                logger.warning("BP_ETL_REPLAY_MAX_DAYS=%r 非法，使用默认 15 天", raw_replay)
            else:
                if parsed_replay > 0:
                    self._replay_max_days = parsed_replay

    # -- calendar -----------------------------------------------------
    def latest_trading_day(self, conn: Any, reference: date) -> date | None:
        sql = (
            "SELECT max(cal_date) FROM bp_trading_calendar"
            " WHERE market = 'CN' AND is_trading AND cal_date <= %s"
        )
        with conn.cursor() as cur:
            cur.execute(sql, (reference,))
            row = cur.fetchone()
        return row[0] if row else None

    def _prev_cn_trading_day(self, conn: Any, before: date) -> date | None:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT max(cal_date) FROM bp_trading_calendar"
                " WHERE market='CN' AND is_trading AND cal_date < %s",
                (before,),
            )
            row = cur.fetchone()
        return row[0] if row else None

    def confirmed_trade_date(
        self, conn: Any, close_kind: str, now: datetime | None = None
    ) -> date | None:
        now = (now or self._now_fn()).astimezone(CN)
        if close_kind == "HK":
            # 港股交易日独立于 A 股日历（工作日且非港交所公众假期）：既跳过港股休市日
            # （如 12-25 圣诞，A 股开市），也覆盖 A 股休市而港股开市的日子（如国庆期间）。
            candidate = latest_hk_trading_day_on_or_before(now.date())
            close_at = CLOSE_TIMES.get(close_kind, dtime(16, 15))
            if candidate == now.date() and now.timetz().replace(tzinfo=None) < close_at:
                candidate = previous_hk_trading_day(candidate)
            return candidate
        candidate = self.latest_trading_day(conn, now.date())
        if candidate is None:
            return None
        close_at = CLOSE_TIMES.get(close_kind, dtime(15, 10))
        if candidate == now.date() and now.timetz().replace(tzinfo=None) < close_at:
            candidate = self._prev_cn_trading_day(conn, candidate)
            if candidate is None:
                return None
        return candidate

    def missing_trade_dates(
        self, conn: Any, last_success: date | None, trade_date: date, *, market: str = "CN"
    ) -> list[date]:
        """(last_success, trade_date) 之间漏掉、从未成功过的 CN 交易日（升序）。

        - last_success 为 None（从未成功）或间隔超过 `_replay_max_days` 时返回 []：
          不做自动重放（首拉/长断档由 backlog/rebuild 处理），避免一轮里顺序重放几十天。
        - market='CN' 以 bp_trading_calendar（market='CN'）为准；
          market='HK' 用独立港股日历（工作日且非港交所公众假期）。
        """
        if last_success is None or last_success >= trade_date:
            return []
        if (trade_date - last_success).days > self._replay_max_days:
            logger.warning(
                "漏日重放窗口超出（last_success=%s trade_date=%s > %d 天），跳过自动重放",
                last_success, trade_date, self._replay_max_days,
            )
            return []
        if market == "HK":
            # 港股交易日 = 工作日且非港交所公众假期（独立于 A 股日历）
            return [day for day in hk_trading_days_between(last_success, trade_date) if day < trade_date]
        sql = (
            "SELECT cal_date FROM bp_trading_calendar"
            " WHERE market = 'CN' AND is_trading AND cal_date > %s AND cal_date < %s"
            " ORDER BY cal_date"
        )
        with conn.cursor() as cur:
            cur.execute(sql, (last_success, trade_date))
            return [row[0] for row in cur.fetchall()]

    def hole_trade_dates(
        self, conn: Any, dataset: str, adjust: str, last_success: date | None, market: str
    ) -> list[date]:
        """last_success 之前重放窗口内「没有 ok 运行记录」的交易日（状态推进过头留下的洞）。

        例：12-25 先成功把 last_success 推进到 12-25，但 12-24 从未成功（无 ok run）——
        仅比较 last_success 与确认日发现不了这种洞。以 bp_etl_run 的 ok 记录判定
        （成功波次必写一行 ok），并跳过已有未到期 backlog 退避行的日期（交给 run_backlog）。
        """
        if last_success is None:
            return []
        start = last_success - timedelta(days=self._replay_max_days)
        if market == "HK":
            days = [d for d in hk_trading_days_between(start, last_success) if d < last_success]
        else:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT cal_date FROM bp_trading_calendar"
                    " WHERE market = 'CN' AND is_trading AND cal_date > %s AND cal_date < %s"
                    " ORDER BY cal_date",
                    (start, last_success),
                )
                days = [row[0] for row in cur.fetchall()]
        if not days:
            return []
        sql = (
            "SELECT d.day FROM unnest(%s::date[]) AS d(day)"
            " WHERE NOT EXISTS (SELECT 1 FROM bp_etl_run r"
            "   WHERE r.dataset = %s AND r.trade_date = d.day AND r.status = 'ok'"
            "     AND COALESCE(r.detail->>'adjust', '') = %s)"
            " AND NOT EXISTS (SELECT 1 FROM bp_etl_backlog b"
            "   WHERE b.dataset = %s AND b.adjust = %s AND b.trade_date = d.day"
            "     AND b.next_retry_at > %s)"
            " ORDER BY d.day"
        )
        with conn.cursor() as cur:
            cur.execute(sql, (days, dataset, adjust, dataset, adjust, self._now_fn()))
            return [row[0] for row in cur.fetchall()]

    # -- state / lock -------------------------------------------------
    def dataset_last_success(self, conn: Any, dataset: str, adjust: str) -> date | None:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT last_success_date FROM bp_etl_dataset_state"
                " WHERE dataset=%s AND adjust=%s",
                (dataset, adjust),
            )
            row = cur.fetchone()
        return row[0] if row else None

    def _runner_expected(
        self, runner: DatasetRunner, conn: Any, trade_date: date, adjust: str, default: int
    ) -> int:
        """与 run_wave 同口径的覆盖率分母（runner.expected_count 存在时优先）。"""
        fn = getattr(runner, "expected_count", None)
        if callable(fn):
            try:
                try:
                    value = fn(conn, trade_date, adjust)
                except TypeError:
                    value = fn(conn, trade_date)
            except Exception:  # noqa: BLE001 - 取期望数失败退回 universe 长度
                logger.warning("expected_count 计算失败 dataset=%s", runner.spec.name, exc_info=True)
                value = None
            if value:
                return int(value)
        return int(default or 0)

    def _try_lock(self, conn: Any, dataset: str) -> bool:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (f"bp_etl:{dataset}",))
            row = cur.fetchone()
        return bool(row and row[0])

    def _unlock(self, conn: Any, dataset: str) -> None:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_unlock(hashtext(%s))", (f"bp_etl:{dataset}",))

    # -- wave ---------------------------------------------------------
    def run_wave(
        self,
        dataset: str,
        adjust: str,
        *,
        trade_date: date | None = None,
        wave: int = 1,
        now: datetime | None = None,
        force: bool = False,
    ) -> WaveResult:
        runner = self.runners.get(dataset)
        if runner is None:
            raise KeyError(f"dataset 未注册 runner: {dataset}")
        spec = runner.spec
        now = (now or self._now_fn()).astimezone(CN)
        result = WaveResult(dataset=dataset, adjust=adjust, trade_date=trade_date or now.date(), wave=wave)
        if adjust not in spec.schedule_start:
            raise ValueError(f"{dataset} 不支持 {adjust!r}")
        if (
            trade_date is not None
            and spec.close_confirm == "HK"
            and is_hk_holiday(trade_date)
        ):
            # 港股公众假期（如 12-25 圣诞）：港股休市、无行情可抓，不算缺失
            result.ok = True
            result.skipped = True
            result.skip_reason = "market_holiday"
            return result
        # 开盘时间门只约束「当日/未来波次」；补历史缺失日（trade_date < 今天）是补洞重放，
        # 任何时刻都允许跑（否则漏掉的 12-24/12-25 在次轮开盘前永远补不回来）。
        current_day = trade_date is None or trade_date >= now.date()
        if (
            not force
            and current_day
            and now.timetz().replace(tzinfo=None) < spec.schedule_start[adjust]
        ):
            result.skipped = True
            result.skip_reason = "before_schedule"
            return result
        if trade_date is not None and (
            trade_date > now.date()
            or (trade_date == now.date() and now.time() < CLOSE_TIMES[spec.close_confirm])
            or (spec.close_confirm in ("A", "FUND") and trade_date.weekday() >= 5)
        ):
            result.skipped = True
            result.skip_reason = "unconfirmed_date"
            return result
        conn = self._conn_factory()
        # 不用 `with conn:`：bp_ingest.db.connect 的上下文退出会再次 commit/rollback，
        # 连接已断时会抛 OperationalError 覆盖本轮结果（_persist 已显式 commit）。改为
        # 显式管理连接生命周期，退出/回滚失败只记日志。
        try:
            if not self._try_lock(conn, dataset):
                result.skipped = True
                result.skip_reason = "locked"
                return result
            try:
                # 生产 PG 配了 idle_in_transaction_session_timeout=300s：抓取期间连接停在
                # idle-in-transaction 会被服务端强杀（2026-12-24 23:47 / 12-27 hk_stock 崩溃根因）。
                # advisory lock 是会话级（COMMIT 不释放），先关掉该超时并结束事务。
                with conn.cursor() as cur:
                    cur.execute("SET idle_in_transaction_session_timeout = 0")
                    # 生产 PG 同时配了 idle_session_timeout=300s：抓取前 COMMIT 后连接处于
                    # 「空闲会话」状态，长抓取（>5min）同样会被服务端强杀（12-27 hk 根因）
                    cur.execute("SET idle_session_timeout = 0")
                conn.commit()
                trade_date = trade_date or self.confirmed_trade_date(conn, spec.close_confirm, now)
                if trade_date is None:
                    result.skipped = True
                    result.skip_reason = "no_trade_date"
                    return result
                result.trade_date = trade_date
                last_success = self.dataset_last_success(conn, dataset, adjust)
                if last_success is not None and last_success >= trade_date and not force:
                    result.skipped = True
                    result.skip_reason = "already_done"
                    result.ok = True
                    return result
                universe_on = getattr(runner, "universe_on", None)
                if callable(universe_on):
                    if self.latest_trading_day(conn, trade_date) != trade_date:
                        result.skipped = True
                        result.skip_reason = "unconfirmed_calendar"
                        return result
                    codes = universe_on(conn, trade_date)
                else:
                    codes = runner.universe(conn)
                # 验证模式（源大面积降级时）：不再抓取，直接按库内当日覆盖判定是否追平；
                # 用于已由回退/因子路径补齐后，让 state 正常推进（否则会永远卡在"未追平"）。
                if (os.getenv("BP_ETL_VERIFY_ONLY") or "off").strip().lower() in ("1", "on", "true", "yes"):
                    rows = []
                elif callable(universe_on):
                    # 基金净值披露迟到：按库内已落库标的计算 pending，晚披露走历史接口。
                    # 同一连接读取已落库标的，网络请求前结束事务，保留 session 级锁。
                    present = self._db_present_symbols(conn, spec, trade_date, adjust)
                    pending = [code for code in codes if code not in present]
                    conn.commit()
                    if pending:
                        on_kwargs: dict[str, Any] = {"conn": conn}
                        if _accepts_kwarg(runner.fetch, "today"):
                            on_kwargs["today"] = now.date()
                        if _accepts_kwarg(runner.fetch, "now"):
                            on_kwargs["now"] = now
                        rows = runner.fetch(
                            adjust, pending, trade_date, self.channels, **on_kwargs
                        )
                    else:
                        rows = []
                else:
                    # 抓取不依赖当前事务：先 COMMIT 结束事务，避免抓取（可能十几分钟）
                    # 期间连接停在 idle-in-transaction。
                    conn.commit()
                    rows = runner.fetch(adjust, codes, trade_date, self.channels)
                expected = len(codes)
                expected_fn = getattr(runner, "expected_count", None)
                if callable(expected_fn):
                    try:
                        expected = int(expected_fn(conn, trade_date, adjust) or expected)
                    except TypeError:
                        expected = int(expected_fn(conn, trade_date) or expected)
                return self._persist(conn, spec, result, codes, rows, now, expected)
            except Exception:
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001 - 连接已断时 rollback 不得掩盖原始异常
                    logger.warning(
                        "ETL rollback 失败 dataset=%s（连接可能已断开）", dataset
                    )
                raise
            finally:
                try:
                    self._unlock(conn, dataset)
                except Exception:  # noqa: BLE001 - 连接已断时解锁失败不得覆盖原始异常
                    logger.warning(
                        "ETL advisory unlock 失败 dataset=%s（连接可能已断开）", dataset
                    )
        finally:
            close = getattr(conn, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001 - 关闭失败不覆盖结果
                    pass

    @staticmethod
    def _valid_condition(spec: DatasetSpec, adjust: str) -> str:
        if spec.value_kind == "nav":
            return " AND nav>0 AND nav<'Infinity'::numeric AND (acc_nav IS NULL OR (acc_nav>0 AND acc_nav<'Infinity'::numeric))"
        suffix = " AND close>0 AND close<'Infinity'::numeric"
        if adjust == "hfq" and spec.name == "etf":
            suffix += " AND source NOT LIKE '%%:ratio'"
        return suffix

    def _db_coverage(
        self,
        conn: Any,
        spec: DatasetSpec,
        trade_date: date,
        adjust: str,
        expected: int,
        codes: Sequence[str] | None = None,
    ) -> float:
        """覆盖率以**库内当日已落库行数**为口径（增量波次只写少量缺口，不能按本波 bars 计算）。

        codes 非空时只统计**当前 universe** 内的标的（backlog 对账口径）：
        旧 universe 遗留在表里的其它 symbol 不得把覆盖率抬高，避免把真正缺的
        当前标的误判为已补齐。
        """
        if not expected:
            return 0.0
        keys = list(dict.fromkeys(codes)) if codes is not None else None
        if keys is not None and not keys:
            return 0.0
        with conn.cursor() as cur:
            if spec.value_kind == "nav":
                if keys is None:
                    cur.execute(
                        "SELECT count(DISTINCT fund_code) FROM bp_fund_nav_daily WHERE trade_date = %s"
                        + self._valid_condition(spec, adjust),
                        (trade_date,),
                    )
                else:
                    cur.execute(
                        "SELECT count(DISTINCT fund_code) FROM bp_fund_nav_daily"
                        " WHERE trade_date = %s AND fund_code = ANY(%s)"
                        + self._valid_condition(spec, adjust),
                        (trade_date, keys),
                    )
            else:
                if keys is None:
                    cur.execute(
                        f"SELECT count(DISTINCT {spec.key_column}) FROM {spec.table}"
                        " WHERE trade_date = %s AND adjust = %s"
                        + self._valid_condition(spec, adjust),
                        (trade_date, adjust),
                    )
                else:
                    cur.execute(
                        f"SELECT count(DISTINCT {spec.key_column}) FROM {spec.table}"
                        " WHERE trade_date = %s AND adjust = %s"
                        f" AND {spec.key_column} = ANY(%s)"
                        + self._valid_condition(spec, adjust),
                        (trade_date, adjust, keys),
                    )
            row = cur.fetchone()
        achieved = int(row[0]) if row and row[0] is not None else 0
        return min(1.0, achieved / expected)

    def _db_present_symbols(
        self, conn: Any, spec: DatasetSpec, trade_date: date, adjust: str
    ) -> set[str]:
        with conn.cursor() as cur:
            if spec.value_kind == "nav":
                cur.execute(
                    "SELECT DISTINCT fund_code FROM bp_fund_nav_daily WHERE trade_date = %s"
                    + self._valid_condition(spec, adjust),
                    (trade_date,),
                )
            else:
                cur.execute(
                    f"SELECT DISTINCT {spec.key_column} FROM {spec.table}"
                    " WHERE trade_date = %s AND adjust = %s"
                    + self._valid_condition(spec, adjust),
                    (trade_date, adjust),
                )
            return {row[0] for row in cur.fetchall()}

    def _persist(
        self,
        conn: Any,
        spec: DatasetSpec,
        result: WaveResult,
        codes: Sequence[str],
        rows: Sequence[Any],
        now: datetime,
        expected_count: int | None = None,
    ) -> WaveResult:
        expected = expected_count if expected_count is not None else len(codes)
        trade_date = result.trade_date
        run = RunRecord(
            dataset=spec.name, trade_date=trade_date, wave=result.wave,
            status="running", target_coverage=spec.coverage_min,
        )
        run_id = start_run(conn, run)
        issues: list[QualityIssue] = []
        if spec.value_kind == "nav":
            good, issues = sanitize_navs(rows, trade_date, codes)
            written = write_navs(conn, good) if self._write_enabled else 0
            if self._write_enabled:
                refresh_coverage(conn, spec, [r.fund_code for r in good])
            coverage = (
                self._db_coverage(
                    conn, spec, trade_date, result.adjust, expected, codes=codes
                )
                if self._write_enabled
                else (len(good) / expected if expected else 0.0)
            )
            report = QualityReport(ok=coverage >= spec.coverage_min, coverage=coverage)
        else:
            good, issues = sanitize_bars(spec.name, rows, today=now.date())
            if spec.name in ("a_stock", "etf"):
                eligible = set(codes)
                matched = []
                for bar in good:
                    if bar.symbol in eligible and bar.trade_date == trade_date and bar.adjust == result.adjust:
                        matched.append(bar)
                    else:
                        issues.append(QualityIssue(
                            spec.name, "unexpected_bar", "error", bar.symbol, bar.trade_date,
                            {"source": bar.source, "adjust": bar.adjust, "requested_day": str(trade_date)},
                        ))
                good = matched
            written = write_bars(conn, spec, good) if self._write_enabled else 0
            if self._write_enabled:
                refresh_coverage(conn, spec, sorted({bar.symbol for bar in good}))
            report = evaluate(
                spec.name, trade_date, result.adjust, good, expected,
                coverage_min=spec.coverage_min,
            )
            if self._write_enabled:
                # 增量波次按库内当日覆盖重算（本波只补缺口，不能拿本波行数当覆盖率）；
                # evaluate 的 coverage issue 反映的是本波取数比例，不是库内实况，剔除。
                wave_issues = [issue for issue in report.issues if issue.kind != "coverage"]
                coverage = self._db_coverage(
                    conn, spec, trade_date, result.adjust, expected, codes=codes
                )
                # 追平判定只看库内覆盖率：被质量门拒绝的行已不入库、且 issue 已落库审计，
                # 不应因个别源脏行把整个 dataset 永远卡在未追平。
                report = QualityReport(
                    ok=coverage >= spec.coverage_min,
                    coverage=coverage,
                    issues=wave_issues,
                )
            issues.extend(report.issues)
        result.fetched = len(rows)
        result.written = written
        result.coverage = report.coverage
        result.ok = report.ok
        result.issues = issues

        if self._write_enabled:
            present = self._db_present_symbols(conn, spec, trade_date, result.adjust)
        else:
            present = (
                {row.fund_code for row in good if row.trade_date == trade_date}
                if spec.value_kind == "nav"
                else {bar.symbol for bar in good if bar.trade_date == trade_date}
            )
        missing = [code for code in codes if code not in present]
        result.missing = len(missing)

        run.status = "ok" if report.ok else "catching_up"
        run.achieved_coverage = report.coverage
        run.rows_written = written
        run.errors = len([issue for issue in issues if issue.severity == "error"])
        run.detail = {"adjust": result.adjust, "expected": expected, "missing": len(missing), "issues": len(issues)}
        finish_run(conn, run_id, run)
        record_issues(conn, issues)
        self._record_source_health(conn, spec, trade_date, report.coverage)

        if report.ok and self._write_enabled:
            upsert_dataset_state(conn, spec.name, result.adjust, trade_date, run_id)
        if missing or not report.ok:
            result.next_retry_in = retry_interval(result.wave)
            if self._write_enabled:
                # 对账：本波已入库的标的不再属于 backlog。否则「后来补上」的条目
                # 会永久重试（2026-12-04 港股 backlog 膨胀到 1,455 条，其中 1,235 条已有数据）。
                satisfied = [code for code in codes if code in present]
                if satisfied:
                    clear_backlog(conn, spec.name, trade_date, result.adjust, satisfied)
                upsert_backlog(
                    conn,
                    dataset=spec.name,
                    trade_date=trade_date,
                    adjust=result.adjust,
                    symbols=missing,
                    reason=f"coverage={report.coverage:.4f} missing={len(missing)}",
                    next_retry_at=now + result.next_retry_in,
                )
                # dataset 级 backlog 行（漏日重放登记）同步退避，否则每轮 60s 立刻重试
                touch_backlog_date(
                    conn, spec.name, trade_date, result.adjust,
                    now + result.next_retry_in,
                )
        elif self._write_enabled:
            clear_backlog(conn, spec.name, trade_date, result.adjust)
        conn.commit()
        self._maybe_refresh_legacy_clean(conn, spec, now, result, report)
        self._record_dataset_freshness(conn, spec, trade_date, result, report)
        return result

    def _maybe_refresh_legacy_clean(
        self,
        conn: Any,
        spec: DatasetSpec,
        now: datetime,
        result: WaveResult,
        report: QualityReport,
    ) -> None:
        """旧链清洗/资产状态刷新（P2 收尾）。

        触发条件：legacy_index hfq 波次（第二口径，bfq 已先写）且已过收盘窗口，
        本轮确有抓取或已追平；节流 4h。**不依赖 coverage 达标**——旧链含少量
        不可达自定义指数时覆盖率可能永远 <0.90，但可达资产的清洗必须照常刷新，
        否则组合 T-1 自动更新会被旧 clean 数据卡死。
        """
        if not self._write_enabled or spec.name != "legacy_index":
            return
        if result.adjust != "hfq":
            return
        if now.timetz().replace(tzinfo=None) < dtime(16, 30):
            return
        last = self._legacy_clean_last
        if last is not None and now - last < LEGACY_CLEAN_MIN_INTERVAL:
            return
        if not (report.ok or result.fetched > 0 or result.written > 0):
            return
        try:
            from bp_etl.cleaning_hook import refresh_legacy_clean

            refresh_legacy_clean(conn)
            self._legacy_clean_last = now
        except Exception:  # noqa: BLE001
            logger.warning("旧链清洗刷新失败（下一轮再试）", exc_info=True)

    def _record_dataset_freshness(
        self,
        conn: Any,
        spec: DatasetSpec,
        trade_date: date,
        result: WaveResult,
        report: QualityReport,
    ) -> None:
        """数据集收尾同步全局新鲜度（P0-6）。

        只记录新链 4 类（旧链 index_quotes 由 scripts/index_quotes_free.py 负责）；
        未追平波次写 status=lagging（as_of 仍取本轮目标日），追平写 ok。
        失败只告警：新鲜度是增强信号，不得影响 ETL 波次结果。
        """
        if not self._write_enabled:
            return
        mapping = {"a_stock": "a_stock", "hk_stock": "hk_stock", "etf": "etf", "fund_nav": "fund_nav"}
        key = mapping.get(spec.name)
        if key is None:
            return
        try:
            # 历史补洞（trade_date < 已追平的最新成功日）不得回写 freshness：否则旧日期的
            # lagging 会覆盖新日期的 ok 状态（record_freshness 不回退 as_of 但会覆盖 status）。
            last_success = self.dataset_last_success(conn, spec.name, result.adjust)
            if isinstance(last_success, date) and trade_date < last_success:
                return
            from bp_api.freshness import record_freshness  # noqa: PLC0415 - 惰性导入

            record_freshness(
                conn,
                key,
                trade_date,
                # 追平只看覆盖率门（report.ok）：停牌/退市/长期无行情的标的在
                # universe 里但天然缺失（如 hk 830 只、a_stock 15 只），missing>0
                # 是常态；若要求 missing==0 永远写不出 ok，徽标永久 lagging。
                status="ok" if report.ok else "lagging",
                source="bp_etl",
                meta={
                    "dataset": spec.name,
                    "adjust": result.adjust,
                    "coverage": round(float(report.coverage or 0.0), 6),
                    "written": int(result.written or 0),
                    "missing": result.missing,
                    "wave": result.wave,
                },
            )
            conn.commit()
        except Exception:  # noqa: BLE001
            logger.warning("写入数据新鲜度失败 dataset=%s", spec.name, exc_info=True)
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass

    def _record_backlog_expired(
        self,
        conn: Any,
        dataset: str,
        adjust: str,
        trade_date: date,
        age_days: int,
        dropped: int,
    ) -> None:
        """显式开启超期丢弃时写质量/健康告警（绝不静默丢数）。

        - `bp_etl_quality_issue` 落一行 kind=backlog_expired/severity=error，
          管理端 /api/admin/data-health/issues 可见；
        - 同时 warning 日志（进程日志告警）。
        写告警失败只记日志，不阻断 backlog 清理（清理本身由调用方提交）。
        """
        logger.warning(
            "backlog 历史日期超期放弃 %s/%s %s (age=%dd, max=%dd, dropped=%d) —— "
            "已写 bp_etl_quality_issue 告警",
            dataset, adjust, trade_date, age_days,
            self._backlog_max_age_days or 0, dropped,
        )
        try:
            record_issues(
                conn,
                [
                    QualityIssue(
                        dataset=dataset,
                        kind="backlog_expired",
                        severity="error",
                        trade_date=trade_date,
                        detail={
                            "adjust": adjust,
                            "age_days": age_days,
                            "max_age_days": self._backlog_max_age_days,
                            "dropped_rows": dropped,
                            "reason": "BP_ETL_BACKLOG_MAX_AGE_DAYS 显式开启，超期日期不再重放",
                        },
                    )
                ],
            )
        except Exception:  # noqa: BLE001 - 告警失败不得阻断 backlog 清理
            logger.warning(
                "写入 backlog 超期告警失败 dataset=%s/%s %s",
                dataset, adjust, trade_date, exc_info=True,
            )

    def _record_source_health(
        self, conn: Any, spec: DatasetSpec, trade_date: date, coverage: float
    ) -> None:
        snapshot = self.channels.snapshot()
        for source_name, data in snapshot.items():
            record_source_health(
                conn,
                stat_date=trade_date,
                dataset=spec.name,
                source=source_name,
                channel=str(data.get("channel") or "direct"),
                snapshot=data,
                coverage_today=coverage,
            )

    # -- batch / service ---------------------------------------------
    @staticmethod
    def _skipped_datasets() -> set[str]:
        raw = os.getenv("BP_ETL_SKIP_DATASETS") or ""
        return {item.strip() for item in raw.split(",") if item.strip()}

    def run_due(self, *, now: datetime | None = None, force: bool = False) -> list[WaveResult]:
        """执行所有已到期且未追平的波次：按 target_time 升序（越逾期越先跑，保障 SLA）。

        同时为漏掉的交易日（last_success 与确认日之间的 CN 交易日，如服务故障/内存门
        跳过的那天）生成补洞候选：先跑当日波次，再按日期升序重放历史缺口（force=True），
        并在短事务里为缺口日期登记 dataset 级 backlog 行（失败可跨轮/跨日续跑）。
        单个 candidate 异常只影响该 candidate（记录日志并退避），不得拖垮整轮。
        """
        from datetime import time as _time

        now = now or self._now_fn()
        outcomes: list[WaveResult] = []
        # 只在一个短事务里计算「到期候选」；真正的抓取（run_wave 各自开连接、可能
        # 耗时数十分钟）放到事务外执行。此前把 run_wave 放在 with conn 内会让外层
        # 连接长时间 idle-in-transaction，一旦设置了 idle_in_transaction_session_timeout
        # 就会被 PostgreSQL 杀掉（2026-12-03 ETL 连续崩溃事故根因）。
        # group: 0=当日波次（按 target_time 排），1=漏日补洞（按日期升序，排在当日之后）。
        candidates: list[tuple[int, _time, str, str, date]] = []
        with self._conn_factory() as conn:
            confirmed: dict[str, date | None] = {}
            skipped = self._skipped_datasets()
            for name, runner in self.runners.items():
                if name in skipped:
                    continue
                kind = runner.spec.close_confirm
                trade_date = confirmed.get(kind)
                if kind not in confirmed:
                    trade_date = self.confirmed_trade_date(conn, kind, now)
                    confirmed[kind] = trade_date
                if trade_date is None:
                    continue
                keys = ("nav",) if runner.spec.value_kind == "nav" else runner.spec.adjust_modes
                for adjust in keys:
                    last = self.dataset_last_success(conn, name, adjust)
                    market = "HK" if runner.spec.close_confirm == "HK" else "CN"
                    replayable = adjust not in getattr(runner, "snapshot_adjusts", ())
                    target_for_hole = runner.spec.target_time.get(adjust) or _time(23, 59)
                    if last is not None and last >= trade_date and not force:
                        # 状态已追平：仍检查窗口内是否有「无 ok 记录」的洞（状态推进过头）。
                        if replayable:
                            for hole in self.hole_trade_dates(
                                conn, name, adjust, last, market
                            ):
                                if self._write_enabled:
                                    ensure_backlog_date(
                                        conn, name, hole, adjust, "hole_trade_date",
                                        now + RETRY_INITIAL,
                                    )
                                candidates.append((1, target_for_hole, name, adjust, hole))
                        continue
                    key = (name, adjust)
                    next_at = self._last_retry.get(key)
                    if next_at is not None and now < next_at and not force:
                        continue
                    target = runner.spec.target_time.get(adjust) or _time(23, 59)
                    market = "HK" if runner.spec.close_confirm == "HK" else "CN"
                    replayable = adjust not in getattr(runner, "snapshot_adjusts", ())
                    missed_dates: list[date] = []
                    if replayable:
                        missed_dates = self.missing_trade_dates(
                            conn, last, trade_date, market=market
                        )
                    elif last is not None and last < trade_date and (name, adjust) not in self._warned:
                        # 快照型口径（a_stock bfq/hfq、etf bfq 取实时快照）无法按历史日期重放：
                        # 只告警并落一条质量告警，绝不静默吞掉；补数需用历史 K 线回填脚本。
                        self._warned.add((name, adjust))
                        logger.warning(
                            "漏日无法自动重放（快照型数据源不支持历史日期）dataset=%s adjust=%s "
                            "last_success=%s trade_date=%s",
                            name, adjust, last, trade_date,
                        )
                        try:
                            record_issues(conn, [QualityIssue(
                                dataset=name, kind="missed_history_unsupported",
                                severity="warning", trade_date=last,
                                detail={
                                    "adjust": adjust, "last_success": str(last),
                                    "target": str(trade_date),
                                    "reason": "snapshot source cannot replay historical date; use kline backfill",
                                },
                            )])
                        except Exception:  # noqa: BLE001
                            logger.warning("记录 missed_history_unsupported 告警失败", exc_info=True)
                    for missed in missed_dates:
                        if self._write_enabled:
                            ensure_backlog_date(
                                conn, name, missed, adjust, "missed_trade_date",
                                now + RETRY_INITIAL,
                            )
                        candidates.append((1, target, name, adjust, missed))
                    candidates.append((0, target, name, adjust, trade_date))

        def _order(item: tuple[int, _time, str, str, date]) -> tuple:
            group, target, name, _adjust, day = item
            return (group, day, target, name)

        candidates.sort(key=_order)
        for group, _target, name, adjust, trade_date in candidates:
            key = (name, adjust)
            replay = group == 1
            try:
                outcome = self.run_wave(
                    name, adjust, trade_date=trade_date, wave=1, now=now,
                    force=force or replay,
                )
            except Exception:  # noqa: BLE001 - 单个 candidate 失败不得中断整轮
                logger.exception(
                    "ETL 波次异常（隔离，继续后续 candidate）dataset=%s adjust=%s trade_date=%s",
                    name, adjust, trade_date,
                )
                if not replay:
                    self._last_retry[key] = now + RETRY_INITIAL
                continue
            outcomes.append(outcome)
            if replay:
                # 历史补洞失败由 backlog（run_backlog）续跑，不占用当日波次的退避窗口
                continue
            if not outcome.ok and not outcome.skipped:
                self._last_retry[key] = now + (outcome.next_retry_in or RETRY_INITIAL)
            else:
                self._last_retry.pop(key, None)
        return outcomes

    def run_backlog(
        self, *, now: datetime | None = None, limit: int | None = None
    ) -> list[WaveResult]:
        """优先重试 backlog 中的未追平条目（跨交易日续跑）。

        limit：本轮最多补几个 (dataset, adjust) 波次（常驻循环用 1，避免单波长尾
        拖住下一轮 run_due，保障收盘当日波次 SLA）。
        """
        now = now or self._now_fn()
        outcomes: list[WaveResult] = []
        skipped = self._skipped_datasets()
        pairs: list[tuple[str, str]] = []
        for name, runner in self.runners.items():
            if name in skipped:
                continue
            keys = ("nav",) if runner.spec.value_kind == "nav" else runner.spec.adjust_modes
            for adjust in keys:
                pairs.append((name, adjust))
        if not pairs:
            return outcomes
        # 轮转游标：limit=1 时不总是从 a_stock/bfq 开始（否则它永远占住唯一槽位，
        # 饿死其它数据集/口径的 backlog；2026-12-25 审计发现）。
        if self._backlog_cursor in pairs:
            start = (pairs.index(self._backlog_cursor) + 1) % len(pairs)
        else:
            start = 0
        order = pairs[start:] + pairs[:start]
        with self._conn_factory() as conn:
            for name, adjust in order:
                if limit is not None and len(outcomes) >= limit:
                    break
                runner = self.runners[name]
                self._backlog_cursor = (name, adjust)
                # --- 对账 1/3：以「当前 universe」收敛旧 universe 的 backlog symbol 行 ---
                # 旧链 universe 口径收敛（9,600 -> 可交易子集）后，旧 universe 的
                # symbol 行永远不会被重放（9,434/9,496 条空转的根因），每轮先按
                # 当前 universe 删除这些行；universe 为空（异常态）时不动 backlog。
                universe_on = getattr(runner, "universe_on", None)
                try:
                    codes = [] if callable(universe_on) else runner.universe(conn)
                except Exception:  # noqa: BLE001 - universe 异常不影响其它 dataset
                    logger.warning("backlog 对账取 universe 失败 dataset=%s", name, exc_info=True)
                    codes = []
                expected = len(codes)
                if codes and self._write_enabled:
                    try:
                        pruned = prune_backlog_symbols(conn, name, adjust, codes)
                    except Exception:  # noqa: BLE001
                        logger.warning("backlog 旧 universe 清理失败 dataset=%s", name, exc_info=True)
                        pruned = 0
                    if pruned:
                        conn.commit()
                        logger.info(
                            "backlog 旧 universe 条目收敛 %s/%s: 删除 %d 条（当前 universe=%d）",
                            name, adjust, pruned, len(codes),
                        )
                # --- 对账 2/3：逐 backlog trade_date 按当前 universe 覆盖率判定 ---
                # 关键：以 backlog 自身 trade_date 重放（此前误用"当前确认日"，
                # 导致历史缺口条目永不清理、每小时重复空跑）。
                backlog_dates = due_backlog_dates(conn, name, adjust, now, limit=5)
                for trade_date in backlog_dates:
                    if limit is not None and len(outcomes) >= limit:
                        break
                    if runner.spec.close_confirm == "HK" and is_hk_holiday(trade_date):
                        # 港股公众假期无行情，误入 backlog 直接清理
                        if self._write_enabled:
                            clear_backlog(conn, name, trade_date, adjust)
                            conn.commit()
                        continue
                    if callable(universe_on):
                        codes = universe_on(conn, trade_date)
                        if codes and self._write_enabled:
                            prune_backlog_symbols(conn, name, adjust, codes, trade_date=trade_date)
                    if not codes:
                        continue
                    # 先按库内覆盖对账：历史缺口可能已被回退/因子路径补齐，
                    # 无需再发慢请求，直接清 backlog（避免每小时重复空跑）。
                    # 分母与 run_wave 同口径：有 expected_count 的 runner 用它（legacy_index hfq
                    # 只认 124 只有效配置、hk_stock 只认上一活跃日集合），不能用 len(universe)。
                    expected = self._runner_expected(runner, conn, trade_date, adjust, len(codes))
                    try:
                        coverage = self._db_coverage(
                            conn, runner.spec, trade_date, adjust, expected,
                            codes=codes or None,
                        )
                    except Exception:  # noqa: BLE001
                        coverage = 0.0
                    gate_ready = True
                    # 追平阈值与 _persist/evaluate 同口径（spec.coverage_min）：停牌/退市/
                    # 晚披露标的天然让覆盖率 <1.0，若要求 1.0 才清 backlog，合格日期会
                    # 永久占用唯一槽位并饿死其它数据集（a_stock 0.9969 曾卡死 hk/fund）。
                    covered_enough = coverage >= float(runner.spec.coverage_min)
                    if covered_enough and self._write_enabled:
                        cleared = clear_backlog(conn, name, trade_date, adjust)
                        # 缺口已被回退/因子路径补齐时，同步推进 dataset state：
                        # 只清 backlog 不推进 state 会让健康面板/审计一直显示滞后。
                        upsert_dataset_state(conn, name, adjust, trade_date, None)
                        conn.commit()
                        logger.info(
                            "backlog 对账已达标，清理 %s/%s %s (%d 条, coverage=%.4f)",
                            name, adjust, trade_date, cleared, coverage,
                        )
                        continue
                    # --- 对账 3/3：**仅显式开启**时才放弃超期历史日期 ---
                    # 默认（None）不丢弃：长假/源故障 >5 天的真实缺口会继续跨日
                    # 无限重试，直到补齐，绝不静默留下永久空洞。显式开启时丢弃
                    # 必须落 bp_etl_quality_issue/health 告警，可审计。
                    age_days = (now.date() - trade_date).days
                    if (
                        self._write_enabled and self._backlog_max_age_days is not None
                        and age_days > self._backlog_max_age_days
                    ):
                        dropped = clear_backlog(conn, name, trade_date, adjust)
                        self._record_backlog_expired(
                            conn, name, adjust, trade_date, age_days, dropped
                        )
                        conn.commit()
                        continue
                    # run_wave 自开连接；先把外层的对账事务提交掉，
                    # 否则波次运行期间外层连接 idle-in-transaction 会被 PG 超时杀掉。
                    conn.commit()
                    outcomes.append(
                        self.run_wave(
                            name, adjust, trade_date=trade_date,
                            wave=2, now=now, force=True,
                        )
                    )

        return outcomes

    def service(self) -> None:
        """常驻循环：始终追赶，不因未达标退出（无硬停）。"""
        logger.info("bp_etl service 启动：无限追赶模式")
        while True:
            try:
                self.run_due()
                self.run_backlog()
            except Exception:  # noqa: BLE001 - 单轮失败不得终止常驻进程
                logger.exception("ETL 轮次异常（继续下一轮）")
            self._sleep(POLL_SECONDS)
