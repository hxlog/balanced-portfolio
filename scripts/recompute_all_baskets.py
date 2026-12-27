# -*- coding: utf-8 -*-
"""回填 bp_basket.latest_result 的服务端 provenance（generated_by / schema_version）。

背景：篮子列表接口（GET /api/baskets）只信任带 generated_by='server'、
schema_version=1 且与当前定义匹配的结果（防客户端伪造）；2026-12 之前落库的
latest_result 没有这两个字段，列表会读为 null（卡片显示「暂无」）。本脚本用
bp_api.baskets._compute_basket_summary（与 POST /api/baskets/{id}/recompute
同一实现：同一份 build_latest_result + 信任字段 + 完整 params）按持久化定义
重算并写回。不改定义，不删旧 JSON 之外的任何字段。

默认 dry-run；--apply 才写库；目标库守卫 bp_next / bp_next_*。

用法（生产先加载 .env）：
    set -a && . ./.env && set +a
    .venv/bin/python -m scripts.recompute_all_baskets            # dry-run
    .venv/bin/python -m scripts.recompute_all_baskets --apply
    .venv/bin/python -m scripts.recompute_all_baskets --apply --ids 3,4,5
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
        raise RuntimeError(
            f"refusing to run on database={db!r}, target={'/'.join(TARGET_DB)}"
        )
    return db


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="写库（默认 dry-run）")
    parser.add_argument("--ids", type=str, default="", help="仅处理这些 basket_id（逗号分隔）")
    args = parser.parse_args(argv)

    from psycopg.types.json import Jsonb  # noqa: PLC0415

    from bp_api.baskets import _compute_basket_summary  # noqa: PLC0415
    from bp_api.repositories import _json_safe  # noqa: PLC0415
    from bp_api.settings import load_settings  # noqa: PLC0415

    settings = load_settings()
    conn = connect_pg()
    try:
        db_name = ensure_target(conn)
        print(f"database={db_name} apply={args.apply}")
        with conn.cursor() as cur:
            cur.execute(
                "SELECT basket_id, name, is_demo, method, assets, params,"
                " latest_result->>'generated_by', latest_result->>'schema_version'"
                " FROM bp_basket ORDER BY basket_id"
            )
            rows = cur.fetchall()
        only_ids = (
            {int(part) for part in args.ids.split(",") if part.strip()}
            if args.ids.strip()
            else None
        )
        failures = 0
        processed = 0
        for bid, name, is_demo, method, assets, params, gen, ver in rows:
            if only_ids is not None and int(bid) not in only_ids:
                continue
            processed += 1
            print(
                f"basket {bid} {name!r} demo={is_demo} method={method} "
                f"existing_provenance={gen}/{ver}"
            )
            basket = {"method": method, "assets": assets, "params": params}
            try:
                # 干跑禁止按需 ETL 清洗（allow_clean=False）：_ensure_etl_clean 会写
                # bp_quote_clean 并 commit，破坏 dry-run 只读承诺。缺清洗行情时明确失败。
                summary = _compute_basket_summary(
                    conn,
                    basket,
                    trading_days=settings.trading_days,
                    min_window=settings.min_window,
                    allow_clean=args.apply,
                )
            except Exception as exc:  # noqa: BLE001 - 单个失败不影响其它篮子
                failures += 1
                print(f"  FAILED: {type(exc).__name__}: {exc}")
                # 回滚：避免一次 SQL 错误让共享连接停留在 aborted transaction，
                # 进而毒化后续所有篮子的重算。
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001
                    pass
                continue
            print(
                "  computed: generated_by={} schema_version={} weights={} nav={}".format(
                    summary.get("generated_by"),
                    summary.get("schema_version"),
                    len(summary.get("weights") or []),
                    len(summary.get("nav") or []),
                )
            )
            if args.apply:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE bp_basket SET latest_result = %s::jsonb WHERE basket_id = %s",
                        (Jsonb(_json_safe(summary)), int(bid)),
                    )
                conn.commit()
            else:
                # 干跑只读：结束每个篮子的隐式事务，绝不提交。
                conn.rollback()
        print(
            f"done: processed={processed} failures={failures}"
            + ("" if args.apply else " (dry-run; pass --apply to write)")
        )
        return 1 if failures else 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
