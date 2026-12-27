#!/usr/bin/env python3
"""国证/深证（CNI）公开主档 + 全历史日线同步 CLI。

用法：
    python -m scripts.sync_cnindex --all --cache-dir var/cache/cnindex --fetch-only
    python -m scripts.sync_cnindex --codes 399001,399006 --start 1994-07-20 --end 2026-12-25 --cache-dir var/cache/cnindex --apply
    python -m scripts.sync_cnindex --codes 399001 --cache-dir var/cache/cnindex --offline --fetch-only

安全：
- 不读取 dotenv；psycopg 仅在连接函数内导入，显式使用 PG* 环境变量；
- --apply 只在 current_database() 为 bp_next 或 bp_next_* 时写库；
- --fetch-only 完全不连接数据库；
- 进度以 JSON 行写 stderr 并 flush，最终结果与失败报告写 stdout；
- DDL 由独立迁移脚本负责，本脚本不执行 DDL。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path
from typing import Any, Optional, Sequence

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bp_ingest.cni_public import (  # noqa: E402
    DEFAULT_START,
    CacheError,
    ValidationError,
    UpstreamError,
    assert_safe_database,
    current_database,
    parse_date_arg,
    run_sync,
    safe_message,
    safe_traceback,
    today_cn,
    validate_code,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.sync_cnindex",
        description="国证/深证公开指数主档与全历史/增量日线同步（cni_index, bfq）",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--all", action="store_true", help="使用 indexList 全部指数")
    group.add_argument("--codes", default=None, help="指数代码，逗号分隔，如 399001,399006")
    parser.add_argument("--start", default=None, help="起始日 YYYY-MM-DD（默认 1994-07-20）")
    parser.add_argument("--end", default=None, help="结束日 YYYY-MM-DD（默认中国时区今日）")
    parser.add_argument("--cache-dir", required=True, help="成功校验响应的本地缓存目录")
    parser.add_argument("--apply", action="store_true", help="实际写库；不加则只读/演练")
    parser.add_argument("--fetch-only", action="store_true", help="只抓取/校验/缓存，不连接数据库")
    parser.add_argument("--offline", action="store_true", help="只从缓存回放，不访问网络")
    parser.add_argument("--refresh", action="store_true", help="忽略已有缓存并重新抓取")
    parser.add_argument("--master-only", action="store_true", help="只同步主档，不抓历史日线")
    parser.add_argument("--max-codes", type=int, default=None, help="最多处理多少个标的")
    return parser


def _parse_codes(raw: str) -> list[str]:
    out: list[str] = []
    for item in str(raw or "").split(","):
        text = item.strip()
        if not text:
            continue
        code = validate_code(text)
        if code not in out:
            out.append(code)
    if not out:
        raise ValidationError("codes_empty")
    return out


def _json_print(payload: dict[str, Any], *, stream: Any = sys.stdout) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str), file=stream, flush=True)


def _error_payload(error_code: str, exc: Optional[BaseException] = None, message: Optional[str] = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": "error",
        "error_code": error_code,
        "message": message or safe_message(exc, error_code),
        "failures": [{"code": None, "error_code": error_code, "stage": "cli", "message": message or safe_message(exc, error_code)}],
    }
    if exc is not None:
        payload["traceback"] = safe_traceback(exc)
    return payload


def _connect_pg() -> Any:
    """显式读取 PG* 环境变量连接；不导入 dotenv，不使用全局连接池。"""
    import psycopg  # 延迟导入，fetch-only 路径不依赖数据库

    env = os.environ
    kwargs: dict[str, Any] = {}
    mapping = (
        ("PGHOST", "host"),
        ("PGPORT", "port"),
        ("PGDATABASE", "dbname"),
        ("PGUSER", "user"),
        ("PGPASSWORD", "password"),
        ("PGSSLMODE", "sslmode"),
        ("PGCONNECT_TIMEOUT", "connect_timeout"),
        ("PGOPTIONS", "options"),
    )
    for env_name, key in mapping:
        value = env.get(env_name)
        if value is not None and str(value) != "":
            if key in ("port", "connect_timeout"):
                kwargs[key] = int(value)
            else:
                kwargs[key] = value
    kwargs.setdefault("connect_timeout", 10)
    kwargs.setdefault("application_name", "bp_sync_cnindex")
    return psycopg.connect(**kwargs)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    today = today_cn()
    try:
        if args.apply and args.fetch_only:
            raise ValidationError("apply_and_fetch_only_conflict")
        if args.offline and args.refresh:
            raise ValidationError("offline_refresh_conflict")
        if args.max_codes is not None and args.max_codes < 1:
            raise ValidationError("max_codes_invalid")
        codes = _parse_codes(args.codes) if args.codes is not None else []
        start = parse_date_arg(args.start, field="start") if args.start else DEFAULT_START
        end = parse_date_arg(args.end, field="end") if args.end else today
        if start > end:
            raise ValidationError("start_after_end")
    except ValidationError as exc:
        _json_print(_error_payload(str(exc)))
        return 2
    except Exception as exc:
        _json_print(_error_payload("ARGUMENT_INVALID", exc))
        return 2

    conn = None
    database_name: Optional[str] = None
    if not args.fetch_only:
        try:
            conn = _connect_pg()
        except Exception as exc:
            if args.apply:
                _json_print(_error_payload("DB_CONNECT_FAILED", exc))
                return 4
            conn = None
        else:
            if args.apply:
                try:
                    database_name = assert_safe_database(conn)
                except ValidationError as exc:
                    _json_print(_error_payload("UNSAFE_DATABASE", message=str(exc)))
                    try:
                        conn.close()
                    except Exception:
                        pass
                    return 3
                except Exception as exc:
                    _json_print(_error_payload("DB_GUARD_FAILED", exc))
                    try:
                        conn.close()
                    except Exception:
                        pass
                    return 4
            else:
                try:
                    database_name = current_database(conn)
                except Exception:
                    database_name = None

    def progress(event: dict[str, Any]) -> None:
        print(json.dumps(event, ensure_ascii=False, default=str), file=sys.stderr, flush=True)

    try:
        result = run_sync(
            conn,
            all_codes=bool(args.all),
            codes=codes,
            start=start,
            end=end,
            cache_dir=args.cache_dir,
            apply=bool(args.apply),
            fetch_only=bool(args.fetch_only),
            offline=bool(args.offline),
            refresh=bool(args.refresh),
            master_only=bool(args.master_only),
            max_codes=args.max_codes,
            today=today,
            progress=progress,
        )
        if database_name:
            result["database"] = database_name
        _json_print(result)
        status = result.get("status")
        return 0 if status in ("ok", "empty") else 1
    except ValidationError as exc:
        _json_print(_error_payload(str(exc)))
        return 2
    except UpstreamError as exc:
        _json_print(_error_payload("UPSTREAM_STOP", exc))
        return 1
    except CacheError as exc:
        _json_print(_error_payload("CACHE_ERROR", exc))
        return 1
    except Exception as exc:
        _json_print(_error_payload("SYNC_FAILED", exc))
        return 1
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
