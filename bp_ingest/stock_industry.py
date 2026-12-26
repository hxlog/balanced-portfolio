"""股票行业映射：申万一级行业成分 -> bp_stock_master.industry_l1 (Zero-akshare)。

直连多源策略：
1. 优先尝试申万宏源研究所官方成分接口 (swsresearch.com)；
2. 兜底使用东方财富数据中心 `datacenter-web.eastmoney.com` (`RPT_F10_BASIC_ORGINFO`)
   的 `EM2016` 行业字段精确映射至申万 31 个一级行业。
"""
from __future__ import annotations

import logging
import time
from typing import Any

import psycopg
import requests

logger = logging.getLogger(__name__)

# 申万一级行业（2021 版），代码 -> 名称
SW_L1: dict[str, str] = {
    "801010": "农林牧渔", "801030": "基础化工", "801040": "钢铁", "801050": "有色金属",
    "801080": "电子", "801110": "家用电器", "801120": "食品饮料", "801130": "纺织服饰",
    "801140": "轻工制造", "801150": "医药生物", "801160": "公用事业", "801170": "交通运输",
    "801180": "房地产", "801200": "商贸零售", "801210": "社会服务", "801230": "综合",
    "801710": "建筑材料", "801720": "建筑装饰", "801730": "电力设备", "801740": "国防军工",
    "801750": "计算机", "801760": "传媒", "801770": "通信", "801780": "银行",
    "801790": "非银金融", "801880": "汽车", "801890": "机械设备", "801950": "煤炭",
    "801960": "石油石化", "801970": "环保", "801980": "美容护理",
}

SWS_COMPONENTS_URL = "https://www.swsresearch.com/institute-api/api/index/components/"
EM_ORGINFO_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}

# 东财 EM2016 三级行业路径 -> 申万 2021 一级行业映射
_EM_TO_SW_L1: dict[str, str] = {
    "农林牧渔": "农林牧渔",
    "化工": "基础化工", "基础化工": "基础化工",
    "钢铁": "钢铁",
    "有色金属": "有色金属",
    "电子": "电子", "半导体": "电子", "消费电子": "电子", "光学光电子": "电子", "元件": "电子",
    "家电": "家用电器", "家用电器": "家用电器",
    "食品饮料": "食品饮料", "酿酒": "食品饮料",
    "纺织服装": "纺织服饰", "纺织服饰": "纺织服饰",
    "轻工制造": "轻工制造", "造纸印刷": "轻工制造", "家居用品": "轻工制造",
    "医药生物": "医药生物", "医疗": "医药生物", "化学制药": "医药生物", "中药": "医药生物", "生物制品": "医药生物",
    "公用事业": "公用事业", "电力": "公用事业", "燃气": "公用事业", "水务": "公用事业",
    "环保": "环保",
    "交通运输": "交通运输", "物流": "交通运输", "航运": "交通运输", "航空": "交通运输",
    "房地产": "房地产",
    "商贸零售": "商贸零售", "商业百货": "商贸零售",
    "社会服务": "社会服务", "旅游酒店": "社会服务", "教育": "社会服务",
    "综合": "综合",
    "建筑材料": "建筑材料", "水泥建材": "建筑材料", "玻璃玻纤": "建筑材料",
    "建筑装饰": "建筑装饰", "工程建设": "建筑装饰", "装修装饰": "建筑装饰",
    "电力设备": "电力设备", "电气设备": "电力设备", "光伏": "电力设备", "风电": "电力设备", "电池": "电力设备", "电网设备": "电力设备",
    "国防军工": "国防军工", "航天航空": "国防军工", "船舶": "国防军工",
    "计算机": "计算机", "软件": "计算机", "互联网": "计算机",
    "传媒": "传媒", "文化传媒": "传媒", "游戏": "传媒", "影视": "传媒",
    "通信": "通信",
    "银行": "银行",
    "非银金融": "非银金融", "证券": "非银金融", "保险": "非银金融", "多元金融": "非银金融",
    "汽车": "汽车",
    "机械设备": "机械设备", "通用设备": "机械设备", "专用设备": "机械设备", "工程机械": "机械设备",
    "煤炭": "煤炭",
    "石油石化": "石油石化", "石油": "石油石化",
    "美容护理": "美容护理",
}


def _market(code: str) -> str:
    if code.startswith("6"):
        return "SH"
    if code.startswith(("8", "4", "9")):
        return "BJ"
    return "SZ"


def _map_em_industry(em2016: str, csrc: str = "") -> str | None:
    """将东财 EM2016 (`一级-二级-三级`) 映射为申万一级行业名。"""
    parts = [p.strip() for p in (em2016 or "").split("-") if p.strip()]
    # 从细到粗匹配，例如 公用事业-环保-环保 -> 环保；金融-银行-... -> 银行
    for token in reversed(parts):
        if token in _EM_TO_SW_L1:
            return _EM_TO_SW_L1[token]
    for token in parts:
        for key, sw in _EM_TO_SW_L1.items():
            if key in token:
                return sw
    if csrc:
        for key, sw in _EM_TO_SW_L1.items():
            if key in csrc:
                return sw
    return None


def _fetch_sws_constituents(sw_code: str, session: requests.Session) -> list[tuple[str, str]]:
    """直连申万研究所成分股接口，返回 [(stock_code, stock_name)]。"""
    resp = session.get(
        SWS_COMPONENTS_URL,
        params={"swindexcode": sw_code},
        headers={**_HEADERS, "Referer": "https://www.swsresearch.com/"},
        timeout=15,
    )
    resp.raise_for_status()
    payload = resp.json()
    items: Any = payload.get("data") if isinstance(payload, dict) else payload
    if isinstance(items, dict):
        items = items.get("results") or items.get("list") or []
    if not isinstance(items, list):
        return []
    out: list[tuple[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        code = str(item.get("stockcode") or item.get("secCode") or item.get("code") or "").strip()
        name = str(item.get("stockname") or item.get("secName") or item.get("name") or "").strip()
        if len(code) == 6 and code.isdigit() and name:
            out.append((code, name))
    return out


def _fetch_em_industries(session: requests.Session) -> dict[str, dict]:
    """直连东财 datacenter-web RPT_F10_BASIC_ORGINFO 获取全市场股票行业映射。"""
    payload: dict[str, dict] = {}
    page = 1
    while page <= 50:
        resp = session.get(
            EM_ORGINFO_URL,
            params={
                "reportName": "RPT_F10_BASIC_ORGINFO",
                "columns": "SECURITY_CODE,SECURITY_NAME_ABBR,SECURITY_TYPE,EM2016,INDUSTRYCSRC1",
                "pageSize": "500",
                "pageNumber": str(page),
            },
            headers={**_HEADERS, "Referer": "https://data.eastmoney.com/"},
            timeout=20,
        )
        resp.raise_for_status()
        body = resp.json()
        result = body.get("result") or {}
        rows = result.get("data") or []
        if not rows:
            break
        for row in rows:
            code = str(row.get("SECURITY_CODE") or "").strip()
            name = str(row.get("SECURITY_NAME_ABBR") or "").strip()
            sec_type = str(row.get("SECURITY_TYPE") or "")
            if len(code) != 6 or not code.isdigit() or not name:
                continue
            if "A股" not in sec_type and not code.startswith(("0", "3", "6", "8", "4", "9")):
                continue
            sw = _map_em_industry(str(row.get("EM2016") or ""), str(row.get("INDUSTRYCSRC1") or ""))
            if not sw:
                continue
            payload[code] = {
                "stock_code": code,
                "market": _market(code),
                "name": name,
                "industry_l1": sw,
            }
        pages = int(result.get("pages") or 1)
        if page >= pages:
            break
        page += 1
        time.sleep(0.1)
    return payload


def sync_industries(conn: psycopg.Connection, sleep_seconds: float = 0.5) -> dict:
    """同步 31 个申万一级行业映射至 bp_stock_master (零 akshare)。"""
    session = requests.Session()
    session.trust_env = False

    payload: dict[str, dict] = {}
    failures: list[str] = []
    sw_ok = 0

    for code, name in SW_L1.items():
        try:
            items = _fetch_sws_constituents(code, session)
            if not items:
                failures.append(f"{code}: empty")
                continue
            sw_ok += 1
            for stock_code, stock_name in items:
                payload[stock_code] = {
                    "stock_code": stock_code,
                    "market": _market(stock_code),
                    "name": stock_name,
                    "industry_l1": name,
                }
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{code}: {type(exc).__name__}")
        time.sleep(sleep_seconds)

    # 若申万官网不可达或部分缺失，用东财 datacenter-web 兜底补全
    if len(payload) < 3000:
        try:
            em_rows = _fetch_em_industries(session)
            for stock_code, item in em_rows.items():
                payload.setdefault(stock_code, item)
        except Exception as exc:  # noqa: BLE001
            failures.append(f"em_orginfo: {type(exc).__name__}")

    rows = list(payload.values())
    if rows:
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO bp_stock_master (stock_code, market, name, industry_l1)
                VALUES (%(stock_code)s, %(market)s, %(name)s, %(industry_l1)s)
                ON CONFLICT (stock_code) DO UPDATE SET
                    name = EXCLUDED.name,
                    industry_l1 = EXCLUDED.industry_l1,
                    updated_at = now()
                """,
                rows,
            )
        conn.commit()
    return {"stocks": len(rows), "industries": sw_ok or len({r["industry_l1"] for r in rows}), "failures": failures}
