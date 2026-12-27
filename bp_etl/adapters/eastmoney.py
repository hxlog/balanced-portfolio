"""东财适配器：push2his K 线（仅 relay 通道）+ 基金净值直连（rankhandler/lsjz）。

约束：
- EM push2his 已封禁生产服务器直连 IP（2026-11-21 起），**只允许 relay 通道**；
  若传入直连通道立即 `SourceUnavailable`，避免无效打点/加重封禁。
- 天天基金 rankhandler/lsjz 走 `fund.eastmoney.com`/`api.fund.eastmoney.com`，直连可用。
- 成交量东财单位为「手」（1 手=100 股），统一换算为「股」；amount 为元。
- 复权行情仅用于对应口径的校验，不跨市场、日期或口径回退。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Sequence

from .base import Bar, NavRow, SourceParseError, SourceUnavailable, ensure_adjust

SOURCE_KLINE = "em_kline"
SOURCE_RANK = "em_rankhandler"
SOURCE_LSJZ = "em_lsjz"

KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
RANK_URL = "https://fund.eastmoney.com/data/rankhandler.aspx"
LSJZ_URL = "https://api.fund.eastmoney.com/f10/lsjz"

RANK_PAGE_SIZE = 500
_FQT = {"bfq": "0", "hfq": "2"}


def em_secid(symbol: str, market: str | None = None) -> str:
    """代码 → 东财 secid（1=沪、0=深/北、116=港股）。"""
    code = symbol.strip().lower()
    if code.startswith("hk"):
        return "116." + code[2:]
    if code.startswith(("sh", "sz", "bj")):
        prefix, code = code[:2], code[2:]
        return ("1." if prefix == "sh" else "0.") + code
    if len(code) == 5 and (market or "").upper() == "HK":
        return "116." + code
    if not code:
        raise ValueError("空代码")
    head = code[0]
    if head in ("6", "9", "5") and not code.startswith("920"):
        return "1." + code
    return "0." + code


def _date_compact(value: date) -> str:
    return value.strftime("%Y%m%d")


def parse_kline_payload(payload: dict, symbol: str, adjust: str, *, source: str = SOURCE_KLINE) -> list[Bar]:
    ensure_adjust(adjust)
    data = payload.get("data") or {}
    klines = data.get("klines") or []
    bars: list[Bar] = []
    for item in klines:
        parts = str(item).split(",")
        if len(parts) < 6:
            continue
        try:
            trade_date = date.fromisoformat(parts[0][:10])
            close = float(parts[2])
            if close <= 0:
                continue
            volume = int(float(parts[5])) * 100 if parts[5] not in ("", "-") else None
            bars.append(
                Bar(
                    symbol=symbol,
                    trade_date=trade_date,
                    open=float(parts[1]) if parts[1] not in ("", "-") else None,
                    high=float(parts[3]) if parts[3] not in ("", "-") else None,
                    low=float(parts[4]) if parts[4] not in ("", "-") else None,
                    close=close,
                    volume=volume,
                    amount=float(parts[6]) if len(parts) > 6 and parts[6] not in ("", "-") else None,
                    pct_change=float(parts[7]) if len(parts) > 7 and parts[7] not in ("", "-") else None,
                    source=source,
                    adjust=adjust,
                )
            )
        except (ValueError, IndexError, TypeError):
            continue
    return bars


def fetch_kline(
    channel: Any,
    symbol: str,
    adjust: str,
    start: date,
    end: date,
    *,
    market: str | None = None,
    source: str = SOURCE_KLINE,
) -> list[Bar]:
    ensure_adjust(adjust)
    if getattr(channel, "channel_kind", "direct") == "direct":
        raise SourceUnavailable(source, "EM push2his 封禁服务器直连 IP，必须经 relay 通道")
    secid = em_secid(symbol, market)
    params = {
        "secid": secid,
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f59",
        "klt": "101",
        "fqt": _FQT[adjust],
        "beg": _date_compact(start),
        "end": _date_compact(end),
    }
    response = channel.get(KLINE_URL, timeout=25, params=params)
    payload = _json(response, source)
    return [
        bar for bar in parse_kline_payload(payload, symbol, adjust, source=source)
        if start <= bar.trade_date <= end
    ]


def _json(response: Any, source: str) -> dict:
    text = _text(response).strip()
    if text.startswith("<"):
        raise SourceParseError(source, "WAF/HTML 响应（非 JSON）")
    try:
        payload = response.json()
    except Exception as exc:  # noqa: BLE001
        raise SourceParseError(source, f"JSON 解析失败: {type(exc).__name__}") from exc
    if not isinstance(payload, dict):
        raise SourceParseError(source, f"JSON 顶层类型异常: {type(payload).__name__}")
    return payload


def _text(response: Any) -> str:
    content = getattr(response, "content", None)
    if isinstance(content, (bytes, bytearray)):
        return content.decode("utf-8", errors="replace")
    return str(getattr(response, "text", "") or "")


# ---------------------------------------------------------------------------
# 基金净值 / 货币基金收益
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class MoneyYieldRow:
    """货币基金万份收益/7日年化；绝不写入单位净值表。"""

    fund_code: str
    effective_date: date
    ten_thousand_yield: float | None
    seven_day_annualized_pct: float | None
    source: str = SOURCE_LSJZ
    supported: bool = True
    reason: str | None = None


@dataclass(frozen=True)
class LsjzPage:
    rows: list[NavRow]
    money_rows: list[MoneyYieldRow]
    total_count: int | None
    page_size: int
    raw_count: int
    is_money: bool


def parse_rankhandler_text(text: str, *, source: str = SOURCE_RANK) -> tuple[list[NavRow], int]:
    """解析 rankhandler 批量榜：`datas:["code,name,pinyin,date,nav,acc,...",...],allRecords`。"""
    if not text or text.lstrip().startswith("<"):
        raise SourceParseError(source, "rankhandler 返回 HTML/WAF")
    all_pages = 0
    match = re.search(r"allPages:(\d+)", text)
    if match:
        all_pages = int(match.group(1))
    block = re.search(r"datas:\[(.*?)\],allRecords", text, re.S)
    if not block:
        raise SourceParseError(source, "rankhandler 缺少 datas 块")
    rows: list[NavRow] = []
    for item in re.findall(r'"([^"]+)"', block.group(1)):
        parts = item.split(",")
        if len(parts) < 6:
            continue
        try:
            trade_date = date.fromisoformat(parts[3].strip())
            nav = float(parts[4]) if parts[4].strip() else None
        except ValueError:
            continue
        if nav is None:
            continue
        try:
            acc_nav = float(parts[5]) if parts[5].strip() else None
        except ValueError:
            acc_nav = None
        rows.append(NavRow(parts[0].strip(), trade_date, nav, acc_nav, source))
    return rows, all_pages


def fetch_rankhandler(
    channel: Any, page: int = 1, *, page_size: int = RANK_PAGE_SIZE, source: str = SOURCE_RANK
) -> tuple[list[NavRow], int]:
    params = {
        "op": "ph", "dt": "kf", "ft": "all", "rs": "", "gs": "0",
        "sc": "1nzf", "st": "desc", "sd": "", "ed": "", "qdii": "",
        "tabSubtype": ",,,,", "pi": str(page), "pn": str(page_size), "dx": "1", "v": "0.1",
    }
    response = channel.get(RANK_URL, timeout=30, params=params, headers={"Referer": "https://fund.eastmoney.com/data/fundranking.html"})
    return parse_rankhandler_text(_text(response), source=source)


def _finite_float(value: Any, *, positive: bool = False) -> float | None:
    text = "" if value is None else str(value).strip()
    if not text or text in ("--", "-", "null", "None", "nan"):
        return None
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or (positive and number <= 0):
        return None
    return number


def _lsjz_items(payload: dict, source: str) -> list:
    data = payload.get("Data")
    if not isinstance(data, dict):
        raise SourceParseError(source, "缺少 Data 对象")
    items = data.get("LSJZList")
    if items is None:
        return []
    if not isinstance(items, list):
        raise SourceParseError(source, "LSJZList 类型异常")
    return items


def _payload_money_fund(payload: dict) -> bool:
    data = payload.get("Data") if isinstance(payload.get("Data"), dict) else {}
    for container in (payload, data):
        for key in ("FundType", "fundType", "SYType", "type"):
            if "货币" in str(container.get(key) or ""):
                return True
    return False


def _validate_lsjz_envelope(payload: dict, code: str, source: str, *, page: int | None) -> None:
    if not re.fullmatch(r"[0-9]{6}", code):
        raise ValueError("净值请求必须使用已核准的六位份额代码")
    err = payload.get("ErrCode")
    if err not in (None, 0, "0", ""):
        detail = str(payload.get("ErrMsg") or "").strip()
        raise SourceParseError(source, f"接口 ErrCode={err} {detail}".strip())
    data = payload.get("Data") if isinstance(payload.get("Data"), dict) else {}
    for container in (payload, data):
        for key in ("FundCode", "fundCode", "fund_code"):
            expected = str(container.get(key) or "").strip()
            if expected and expected != code:
                raise SourceParseError(source, f"响应份额代码不匹配: {expected!r} != {code!r}")
        raw_code = container.get("code")
        if raw_code is not None and re.fullmatch(r"[0-9]{6}", str(raw_code).strip()):
            if str(raw_code).strip() != code:
                raise SourceParseError(source, f"响应 code 不匹配: {raw_code!r}")
    if page is not None:
        for container in (payload, data):
            page_index = container.get("PageIndex")
            if page_index in (None, ""):
                continue
            try:
                actual_page = int(page_index)
            except (TypeError, ValueError):
                raise SourceParseError(source, "PageIndex 非整数") from None
            if actual_page != page:
                raise SourceParseError(source, f"PageIndex 不匹配: {actual_page} != {page}")
            break


def _int_field(payload: dict, key: str, source: str) -> int | None:
    data = payload.get("Data") if isinstance(payload.get("Data"), dict) else {}
    for container in (payload, data):
        raw = container.get(key)
        if raw in (None, ""):
            continue
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise SourceParseError(source, f"{key} 非整数") from None
        if value < 0:
            raise SourceParseError(source, f"{key} 为负数")
        return value
    return None


def _item_date(item: dict) -> date | None:
    text = str(item.get("FSRQ") or "").strip()
    if len(text) < 10:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _distribution_text(item: dict) -> str | None:
    for key in ("FHFCZ", "FHSP"):
        raw = item.get(key)
        if raw is None:
            continue
        text = re.sub(r"\s+", " ", str(raw).replace("\x00", "").strip())
        if text and text not in ("--", "-"):
            return text[:500] or None
    return None


def _parse_nav_items(items: list, code: str, source: str) -> list[NavRow]:
    rows: list[NavRow] = []
    seen: set[date] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        trade_date = _item_date(item)
        if trade_date is None or trade_date in seen:
            continue
        nav = _finite_float(item.get("DWJZ"), positive=True)
        if nav is None:
            continue
        rows.append(
            NavRow(
                fund_code=code,
                trade_date=trade_date,
                nav=nav,
                acc_nav=_finite_float(item.get("LJJZ"), positive=True),
                source=source,
                growth_pct=_finite_float(item.get("JZZZL")),
                distribution=_distribution_text(item),
            )
        )
        seen.add(trade_date)
    return rows


def _parse_money_items(items: list, code: str, source: str) -> list[MoneyYieldRow]:
    rows: list[MoneyYieldRow] = []
    seen: set[date] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        trade_date = _item_date(item)
        if trade_date is None or trade_date in seen:
            continue
        ten = _finite_float(item.get("DWJZ"))
        seven = _finite_float(item.get("LJJZ"))
        supported = ten is not None or seven is not None
        rows.append(
            MoneyYieldRow(
                fund_code=code,
                effective_date=trade_date,
                ten_thousand_yield=ten,
                seven_day_annualized_pct=seven,
                source=source,
                supported=supported,
                reason=None if supported else "missing_money_yield",
            )
        )
        seen.add(trade_date)
    return rows


def parse_lsjz_page(
    payload: dict,
    code: str,
    *,
    source: str = SOURCE_LSJZ,
    page: int | None = None,
    money: bool | None = None,
    requested_page_size: int | None = None,
) -> LsjzPage:
    if not isinstance(payload, dict):
        raise SourceParseError(source, "JSON 顶层类型异常")
    _validate_lsjz_envelope(payload, code, source, page=page)
    items = _lsjz_items(payload, source)
    is_money = _payload_money_fund(payload) or bool(money)
    total_count = _int_field(payload, "TotalCount", source)
    page_size = _int_field(payload, "PageSize", source) or requested_page_size or len(items) or 0
    if is_money:
        rows: list[NavRow] = []
        money_rows = _parse_money_items(items, code, source)
    else:
        rows = _parse_nav_items(items, code, source)
        money_rows = []
    return LsjzPage(
        rows=rows,
        money_rows=money_rows,
        total_count=total_count,
        page_size=page_size,
        raw_count=len(items),
        is_money=is_money,
    )


def parse_lsjz_payload(payload: dict, code: str, *, source: str = SOURCE_LSJZ) -> list[NavRow]:
    return parse_lsjz_page(payload, code, source=source).rows


def parse_money_yield_payload(
    payload: dict, code: str, *, source: str = SOURCE_LSJZ, page: int | None = None
) -> list[MoneyYieldRow]:
    return parse_lsjz_page(payload, code, source=source, page=page, money=True).money_rows


def fetch_lsjz_page(
    channel: Any,
    code: str,
    *,
    page_size: int = 40,
    source: str = SOURCE_LSJZ,
    start: date | None = None,
    end: date | None = None,
    page: int = 1,
    money: bool | None = None,
) -> LsjzPage:
    if not re.fullmatch(r"[0-9]{6}", code):
        raise ValueError("净值请求必须使用已核准的六位份额代码")
    if page < 1:
        raise ValueError("页码必须从 1 开始")
    if start and end and end < start:
        raise ValueError("净值区间倒置")
    params = {"fundCode": code, "pageIndex": str(page), "pageSize": str(page_size)}
    if start:
        params["startDate"] = start.isoformat()
    if end:
        params["endDate"] = end.isoformat()
    response = channel.get(
        LSJZ_URL, timeout=25, params=params,
        headers={"Referer": "https://fundf10.eastmoney.com/"},
    )
    result = parse_lsjz_page(
        _json(response, source), code, source=source, page=page, money=money,
        requested_page_size=page_size,
    )
    def keep(day: date) -> bool:
        return (start is None or day >= start) and (end is None or day <= end)

    return LsjzPage(
        rows=[row for row in result.rows if keep(row.trade_date)],
        money_rows=[row for row in result.money_rows if keep(row.effective_date)],
        total_count=result.total_count,
        page_size=result.page_size,
        raw_count=result.raw_count,
        is_money=result.is_money,
    )


def fetch_lsjz(
    channel: Any, code: str, *, page_size: int = 40, source: str = SOURCE_LSJZ,
    start: date | None = None, end: date | None = None, page: int = 1,
) -> list[NavRow]:
    return fetch_lsjz_page(
        channel, code, page_size=page_size, source=source,
        start=start, end=end, page=page,
    ).rows
