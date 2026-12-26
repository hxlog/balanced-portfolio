"""个股搜索：全 A 股票主数据查询（供 /builder 与详情页选股用）。"""
from __future__ import annotations

from typing import Optional

from fastapi import Depends, FastAPI, Query

from . import auth, db

_COUNT_SQL = (
    "SELECT count(*) FROM bp_stock_master"
    " WHERE is_delisted = FALSE"
    "   AND (%s::text IS NULL OR stock_code LIKE %s OR name ILIKE %s)"
    "   AND (%s::text IS NULL OR industry_l1 = %s)"
)
_SEARCH_SQL = (
    "SELECT stock_code, name, market, industry_l1, is_st FROM bp_stock_master"
    " WHERE is_delisted = FALSE"
    "   AND (%s::text IS NULL OR stock_code LIKE %s OR name ILIKE %s)"
    "   AND (%s::text IS NULL OR industry_l1 = %s)"
    " ORDER BY stock_code LIMIT %s OFFSET %s"
)


def register_routes(app: FastAPI) -> None:
    @app.get("/api/stocks/search")
    def stock_search(
        q: Optional[str] = Query(None, max_length=50, description="代码前缀或名称关键字"),
        industry: Optional[str] = Query(None, max_length=40, description="申万一级行业名"),
        limit: int = Query(20, ge=1, le=50),
        offset: int = Query(0, ge=0),
        _user: auth.UserContext | None = Depends(auth.optional_user),
    ) -> dict:
        keyword = q.strip() if q and q.strip() else None
        ind = industry.strip() if industry and industry.strip() else None
        prefix_like = f"{keyword}%" if keyword else None
        name_like = f"%{keyword}%" if keyword else None
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute(_COUNT_SQL, (keyword, prefix_like, name_like, ind, ind))
            total = int(cur.fetchone()[0])
            cur.execute(
                _SEARCH_SQL,
                (keyword, prefix_like, name_like, ind, ind, limit, offset),
            )
            items = [
                {
                    "stock_code": row[0],
                    "name": row[1],
                    "market": row[2],
                    "industry_l1": row[3],
                    "is_st": row[4],
                    "sources": ["stock_sina", "stock_tx"],
                }
                for row in cur.fetchall()
            ]
        return {"data": items, "meta": {"total": total, "limit": limit, "offset": offset}}

    @app.get("/api/stocks/industries")
    def stock_industries(
        _user: auth.UserContext | None = Depends(auth.optional_user),
    ) -> dict:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT industry_l1, count(*) FROM bp_stock_master "
                "WHERE industry_l1 IS NOT NULL AND is_delisted = FALSE "
                "GROUP BY industry_l1 ORDER BY count(*) DESC"
            )
            rows = cur.fetchall()
        return {
            "data": [{"industry": row[0], "count": int(row[1])} for row in rows],
            "meta": {"industries": len(rows)},
        }
