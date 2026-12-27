# -*- coding: utf-8 -*-
"""CLI 入口：python -m scripts.sync_macro_curves。

示例::

    python -m scripts.sync_macro_curves --sources treasury,real,cn,cn2,gz,sofr,liquidity
    python -m scripts.sync_macro_curves --start 2024-01-01 --end 2024-12-31 --sources treasury --apply

不加 --apply 为试运行（只抓取和解析，不连接数据库）；加 --apply 时通过 psycopg
默认环境变量连接，并校验 current_database() 只能是 bp_next、bp_next_* 或 bp_test。
所有错误均为有限结构化 JSON，不打印 DSN 或响应体。
"""

from bp_ingest.macro_curves import main

__all__ = ["main"]

if __name__ == "__main__":
    raise SystemExit(main())
