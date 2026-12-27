"""公募净值按已验证的份额身份与净值日抓取，迟到披露走历史接口。"""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any, Sequence

from bp_etl import adapters
from bp_etl.adapters.base import NavRow
from bp_etl.channels import ChannelManager
from bp_etl.registry import REGISTRY

logger = logging.getLogger(__name__)
CN = timezone(timedelta(hours=8))
BARE_CODE = re.compile(r"[0-9]{6}")

UNIVERSE_SQL = """
    SELECT m.fund_code, a.fund_code
    FROM bp_fund_master m
    LEFT JOIN bp_fund_alias a ON a.alias = m.fund_code
        AND a.verified_at IS NOT NULL AND a.verified_at <= now()
        AND a.valid_from <= %(day)s AND (a.valid_to IS NULL OR %(day)s <= a.valid_to)
    LEFT JOIN bp_fund_master canonical ON canonical.fund_code = a.fund_code
    WHERE COALESCE(canonical.established_date, m.established_date, %(day)s) <= %(day)s
      AND COALESCE(canonical.fund_type, m.fund_type, '') NOT LIKE '%%货币%%'
    ORDER BY m.fund_code
"""


class FundNavRunner:
    spec = REGISTRY["fund_nav"]

    def universe(self, conn: Any) -> list[str]:
        return self.universe_on(conn, datetime.now(CN).date())

    def universe_on(self, conn: Any, trade_date: date) -> list[str]:
        """只认六位代码或唯一有效的核准映射。旧前缀的历史行不删除、不复制。"""
        with conn.cursor() as cur:
            cur.execute(UNIVERSE_SQL, {"day": trade_date})
            aliases: dict[str, set[str]] = {}
            direct = set()
            for code, target in cur.fetchall():
                if BARE_CODE.fullmatch(code):
                    direct.add(code)
                elif target and BARE_CODE.fullmatch(target):
                    aliases.setdefault(code, set()).add(target)
        return sorted(direct | {next(iter(v)) for v in aliases.values() if len(v) == 1})

    def fetch(
        self,
        adjust: str,
        codes: Sequence[str],
        trade_date: date,
        channels: ChannelManager,
        *,
        today: date | None = None,
        now: datetime | None = None,
        conn: Any = None,
    ) -> list[NavRow]:
        if adjust != "nav":
            raise ValueError(f"不支持的净值口径 {adjust!r}")
        wanted = {code for code in codes if BARE_CODE.fullmatch(code)}
        if not wanted:
            return []
        today = today or datetime.now(CN).date()
        tracked: set[str] = set()
        use_rankhandler = trade_date == today
        if conn is not None:
            # 跟踪基金要保留增长率与分红事件，单独请求原始净值记录。
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT DISTINCT coalesce(a.fund_code,t.fund_code)"
                    " FROM (SELECT DISTINCT fund_code FROM bp_index_tracker_fund) t"
                    " LEFT JOIN bp_fund_alias a ON a.alias=t.fund_code"
                    " AND a.verified_at IS NOT NULL AND a.verified_at <= now()"
                    " AND a.valid_from<=%s"
                    " AND (a.valid_to IS NULL OR a.valid_to>=%s)",
                    (trade_date, trade_date),
                )
                tracked = {row[0] for row in cur.fetchall()} & wanted
                if not use_rankhandler:
                    # 周末/节假日/次日补跑：trade_date 是「最近一个已确认净值交易日」时，
                    # rankhandler 每只基金的最新净值日就是该交易日（如周日补周五 12-25，
                    # 或周一 20:00 净值披露前补周五），仍可批量取数；只有更早的历史缺口
                    # （rankhandler 只给最新）才必须逐只走 lsjz。
                    cur.execute(
                        "SELECT cal_date FROM bp_trading_calendar"
                        " WHERE market='CN' AND is_trading AND cal_date <= %s"
                        " ORDER BY cal_date DESC LIMIT 2",
                        (today,),
                    )
                    recent = [row[0] for row in cur.fetchall()]
                    latest = recent[0] if recent else None
                    if (
                        latest == today
                        and now is not None
                        and now.timetz().replace(tzinfo=None) < dtime(20, 0)
                    ):
                        # 今天盘中/基金净值披露前：最近已确认净值日 = 上一交易日
                        latest = recent[1] if len(recent) > 1 else None
                    use_rankhandler = bool(latest and latest == trade_date)
            conn.commit()
        rank: list[NavRow] = []
        if use_rankhandler:
            ch = channels.get("em_rankhandler")
            try:
                page, pages = 1, 1
                while page <= min(pages, 200):
                    batch, count = adapters.eastmoney.fetch_rankhandler(ch, page=page)
                    if not batch:
                        break
                    rank.extend(
                        row for row in batch
                        if row.trade_date == trade_date and row.fund_code in wanted
                    )
                    if page == 1:
                        pages = count
                    page += 1
            except Exception as exc:
                logger.warning("基金排名第 %d 页失败 %s，按净值日逐只补抓", page, type(exc).__name__)
        missing = wanted - {row.fund_code for row in rank}

        def worker(code: str) -> list[NavRow]:
            try:
                return [
                    row for row in adapters.eastmoney.fetch_lsjz(
                        channels.spawn("em_lsjz"), code, start=trade_date, end=trade_date, page_size=10,
                    )
                    if row.trade_date == trade_date and row.fund_code == code
                ]
            except Exception as exc:
                logger.debug("净值 %s %s 请求失败 %s", code, trade_date, type(exc).__name__)
                return []

        # 分块提交工作，避免缺源时同时创建数万个 Future。
        extra: list[NavRow] = []
        pending = sorted(tracked) + sorted(missing - tracked)
        with ThreadPoolExecutor(max_workers=self.spec.max_workers) as pool:
            for offset in range(0, len(pending), 128):
                for rows in pool.map(worker, pending[offset:offset + 128]):
                    extra.extend(rows)
        return rank + extra
