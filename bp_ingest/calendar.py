"""A股交易日历: 用于判断"期望最新交易日"与是否需要增量更新。

数据源:
  1. 静态权威节假日清单 ``bp_ingest.holidays_cn`` (覆盖 2019–2027, 含国务院办公厅 2027 年
     节假日安排 国办发明电〔2026〕10号), 零外部依赖且进程内瞬时加载;
  2. 深交所官方交易日历接口 ``szse.cn/.../monthList`` 可选在线校对/增量补充未来月份。

收盘确认: 日 K 源在盘中会把「最新价」填进当日 close。沪深现货收盘 15:00,
本模块在 15:10(CST) 后才把「今天」视为可落库/可展示的正式收盘日。
"""

from __future__ import annotations

import logging
import os
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from .holidays_cn import CN_HOLIDAYS_BY_YEAR, iter_cn_trading_days

logger = logging.getLogger(__name__)

SZSE_CALENDAR_URL = "https://www.szse.cn/api/report/exchange/onepersistenthour/monthList"
DEFAULT_CALENDAR_START = date(2015, 1, 1)
DEFAULT_CALENDAR_END = date(2027, 12, 31)

CST = timezone(timedelta(hours=8))

# 现货收盘 15:00 后留短缓冲, 再认当日日 K 收盘价; 可用 BP_CLOSE_CONFIRM_HHMM=1510 覆盖。
def _parse_close_confirm() -> time:
    raw = (os.getenv("BP_CLOSE_CONFIRM_HHMM") or "1510").strip()
    try:
        if len(raw) == 4 and raw.isdigit():
            return time(int(raw[:2]), int(raw[2:]))
    except ValueError:
        pass
    return time(15, 10)


CLOSE_CONFIRM_TIME: time = _parse_close_confirm()


def now_cst(now: datetime | None = None) -> datetime:
    """当前(或给定)时刻转到 Asia/Shanghai。naive 视为已是 CST。"""
    if now is None:
        return datetime.now(CST)
    if now.tzinfo is None:
        return now.replace(tzinfo=CST)
    return now.astimezone(CST)


def session_close_confirmed_at(now: datetime | None = None) -> bool:
    """此刻是否已过当日收盘确认时刻(15:10 CST)。"""
    n = now_cst(now)
    return n.timetz().replace(tzinfo=None) >= CLOSE_CONFIRM_TIME


def close_confirm_deadline(trade_date: date) -> datetime:
    """该交易日正式收盘价可被采信的最早时刻(CST)。"""
    return datetime.combine(trade_date, CLOSE_CONFIRM_TIME, tzinfo=CST)


def is_trade_date_close_confirmed(
    trade_date: date,
    *,
    now: datetime | None = None,
    today: date | None = None,
) -> bool:
    """该 trade_date 的日 K close 是否已可视为正式收盘价。

    - 严格早于「今天」: 历史日, 恒为 True
    - 严格晚于「今天」: 未来日, 恒为 False
    - 等于「今天」: 仅当 now >= 当日 15:10 CST
    """
    n = now_cst(now)
    t = today if today is not None else n.date()
    if trade_date < t:
        return True
    if trade_date > t:
        return False
    return session_close_confirmed_at(n)


def filter_confirmed_trade_dates(
    dates: list[date],
    *,
    now: datetime | None = None,
    today: date | None = None,
) -> list[date]:
    """保留已确认收盘的交易日(保持原序)。"""
    return [
        d for d in dates
        if is_trade_date_close_confirmed(d, now=now, today=today)
    ]


# ======================================================================
# NYSE 收盘确认 (供 /crypto 看板: 16:00 ET 后才认当日正式收盘)
# 与 A 股不同, 纽约有 DST, 故用 zoneinfo 而非固定偏移。
# ======================================================================
NY_TZ = ZoneInfo("America/New_York")


def _parse_nyse_close_confirm() -> time:
    """NYSE 收盘 16:00 ET; 可用 BP_CRYPTO_CLOSE_CONFIRM_HHMM=1600 覆盖。"""
    raw = (os.getenv("BP_CRYPTO_CLOSE_CONFIRM_HHMM") or "1600").strip()
    try:
        if len(raw) == 4 and raw.isdigit():
            return time(int(raw[:2]), int(raw[2:]))
    except ValueError:
        pass
    return time(16, 0)


NYSE_CLOSE_CONFIRM_TIME: time = _parse_nyse_close_confirm()


def now_ny(now: datetime | None = None) -> datetime:
    """当前(或给定)时刻转到 America/New_York。

    naive 视为系统本地时再转换(与 now_cst 不同: ET 有 DST 且系统时区非 ET,
    故用 astimezone 而非 replace, 否则 naive 会被误当作 ET)。
    """
    if now is None:
        return datetime.now(NY_TZ)
    if now.tzinfo is None:
        return now.astimezone(NY_TZ)
    return now.astimezone(NY_TZ)


def nyse_close_deadline(trade_date: date) -> datetime:
    """该 NYSE 交易日收盘可被采信的最早时刻(ET, DST 自洽)。"""
    return datetime.combine(trade_date, NYSE_CLOSE_CONFIRM_TIME, tzinfo=NY_TZ)


def is_nyse_close_confirmed(
    trade_date: date,
    *,
    now: datetime | None = None,
    today: date | None = None,
) -> bool:
    """该 trade_date 的 NYSE 日 K close 是否已可视为正式收盘价。

    - 严格早于「今天」(ET): 历史日, 恒为 True
    - 严格晚于「今天」: 未来日, 恒为 False
    - 等于「今天」: 仅当 now >= 当日 16:00 ET
    """
    n = now_ny(now)
    t = today if today is not None else n.date()
    if trade_date < t:
        return True
    if trade_date > t:
        return False
    return n >= nyse_close_deadline(trade_date)


def fetch_szse_month_trading_days(year: int, month: int, *, timeout: float = 12.0) -> list[date]:
    """直连深交所官方交易日历月度接口, 返回该月 A 股交易日列表。"""
    month_str = f"{year:04d}-{month:02d}"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Referer": "https://www.szse.cn/disclosure/deal/date/index.html",
        "Accept": "application/json, text/plain, */*",
    }
    try:
        import curl_cffi.requests as _cc  # noqa: PLC0415

        resp = _cc.get(
            SZSE_CALENDAR_URL,
            params={"month": month_str},
            headers=headers,
            impersonate="chrome120",
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception:  # noqa: BLE001 - 回退 requests
        import requests  # noqa: PLC0415

        resp = requests.get(
            SZSE_CALENDAR_URL,
            params={"month": month_str},
            headers=headers,
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()

    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return []
    days: list[date] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        if str(item.get("jybz", "")).strip() != "1":
            continue
        raw_d = str(item.get("jyrq") or "").strip()[:10]
        try:
            days.append(date.fromisoformat(raw_d))
        except ValueError:
            continue
    return sorted(set(days))


class TradingCalendar:
    def __init__(self) -> None:
        self._dates: list[date] = []
        self._date_set: set[date] = set()

    def load(
        self,
        *,
        start: date = DEFAULT_CALENDAR_START,
        end: date = DEFAULT_CALENDAR_END,
        fetch_szse_months: bool = False,
    ) -> None:
        """加载 A 股交易日历 (2019-2027 权威节假日表 + 可选深交所官方接口校对)。"""
        dates = iter_cn_trading_days(start, end)
        date_set = set(dates)

        if fetch_szse_months:
            # 仅对未在 CN_HOLIDAYS_BY_YEAR 覆盖的未来年份或当前月做深交所官方校对
            cur_year = date.today().year
            check_years = sorted({cur_year, cur_year + 1} - set(CN_HOLIDAYS_BY_YEAR))
            for yr in check_years:
                for mo in range(1, 13):
                    try:
                        szse_days = fetch_szse_month_trading_days(yr, mo)
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("SZSE 日历 %04d-%02d 获取失败(回退静态规则): %s", yr, mo, exc)
                        continue
                    if szse_days:
                        # 用深交所官方日替换该月工作日推定
                        date_set = {d for d in date_set if not (d.year == yr and d.month == mo)}
                        date_set.update(szse_days)

        self._dates = sorted(date_set)
        self._date_set = date_set
        logger.info(
            "交易日历已加载: %d 个交易日 (%s ~ %s)",
            len(self._dates),
            self._dates[0] if self._dates else "-",
            self._dates[-1] if self._dates else "-",
        )

    def is_trading_day(self, d: date) -> bool:
        return d in self._date_set

    @property
    def dates(self) -> list[date]:
        return self._dates

    def trading_days_between(self, start: date, end: date) -> list[date]:
        """返回 [start, end] 闭区间内的所有 A股交易日(升序)。"""
        return [d for d in self._dates if start <= d <= end]

    def latest_trading_day_on_or_before(self, d: date) -> Optional[date]:
        """返回 <= d 的最近交易日。"""
        candidate: Optional[date] = None
        for td in reversed(self._dates):
            if td <= d:
                candidate = td
                break
        return candidate

    def expected_latest(self, today: date, lag_days: int = 0) -> Optional[date]:
        """期望已存在的最新交易日: today 回退 lag_days 自然日后, 取最近交易日。

        默认 lag_days=0: 不区分是否已收盘。需要收盘确认时请用 confirmed_expected_latest。
        """
        ref = today - timedelta(days=lag_days)
        return self.latest_trading_day_on_or_before(ref)

    def confirmed_expected_latest(
        self,
        today: date,
        lag_days: int = 0,
        *,
        now: datetime | None = None,
    ) -> Optional[date]:
        """与 expected_latest 相同, 但今日未过 15:10 时回退到上一交易日。

        防止盘中把「形成中」的日 K close(实为最新价)当作正式收盘入库/展示。
        """
        base = self.expected_latest(today, lag_days)
        if base is None:
            return None
        if base == today and not is_trade_date_close_confirmed(
            today, now=now, today=today
        ):
            return self.latest_trading_day_on_or_before(today - timedelta(days=1))
        return base
