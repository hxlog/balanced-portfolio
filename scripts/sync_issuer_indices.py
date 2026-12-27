#!/usr/bin/env python3
"""中证指数官网逐标的行情/估值/主档同步。

用法：
    python -m scripts.sync_issuer_indices --codes 000985,931743
    python -m scripts.sync_issuer_indices --codes 000985 --start 20041231 --end 20261225 --apply
    python -m scripts.sync_issuer_indices --all --apply
    python -m scripts.sync_issuer_indices --codes 931743 --history-only --apply

安全：
- 不读取 dotenv；psycopg.connect() 直接使用环境变量；
- --apply 仅在 current_database() 为 bp_next 或 bp_next_* 时允许写库；
- 输出 JSON 统计、来源时间、审计与局部失败码。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path
from typing import Any, Sequence

import psycopg

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bp_ingest.issuer_indices import (  # noqa: E402
    ValidationError,
    assert_safe_database,
    default_checkpoint_path,
    is_safe_database_name,
    parse_yyyymmdd,
    run_sync,
    safe_message,
    safe_traceback,
    today_cn,
    validate_code,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.sync_issuer_indices",
        description="中证指数官网逐标的行情/估值/主档增量或全历史回抓",
    )
    parser.add_argument(
        "--codes",
        default="",
        help="指数代码，逗号分隔，如 000985,931743",
    )
    parser.add_argument("--all", action="store_true", help="读取当前中证/上证白名单指数")
    parser.add_argument("--start", default=None, help="起始日 YYYYMMDD")
    parser.add_argument("--end", default=None, help="结束日 YYYYMMDD（不得为未来）")
    parser.add_argument("--apply", action="store_true", help="实际写新库；不加则只读/演练")
    parser.add_argument(
        "--history-only",
        action="store_true",
        help="仅同步行情/估值历史，不抓主档、编制方案与代表产品",
    )
    parser.add_argument(
        "--checkpoint",
        default=None,
        help="checkpoint 文件路径（默认环境变量或仓库 var/checkpoints/issuer_indices.json）",
    )
    return parser


def _parse_codes(raw: str) -> list[str]:
    codes = []
    for item in str(raw or "").split(","):
        text = item.strip()
        if text:
            codes.append(validate_code(text))
    return codes


def _json_print(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def _error_payload(error_code: str, exc: BaseException | None = None, message: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": "error",
        "error_code": error_code,
        "message": message or safe_message(exc, error_code),
    }
    if exc is not None:
        payload["traceback"] = safe_traceback(exc)
    return payload


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    today = today_cn()
    try:
        codes = _parse_codes(args.codes)
        if not codes and not args.all:
            raise ValidationError("codes_or_all_required")
        start = (
            parse_yyyymmdd(args.start, field="start", max_date=today)
            if args.start
            else None
        )
        end = (
            parse_yyyymmdd(args.end, field="end", max_date=today)
            if args.end
            else today
        )
        if start is not None and start > end:
            raise ValidationError("start_after_end")
    except ValidationError as exc:
        _json_print(_error_payload(str(exc)))
        return 2
    except Exception as exc:
        _json_print(_error_payload("ARGUMENT_INVALID", exc))
        return 2

    conn = None
    database_name = None
    try:
        try:
            conn = psycopg.connect()
        except Exception as exc:
            if args.apply or args.all:
                _json_print(_error_payload("DB_CONNECT_FAILED", exc))
                return 4
            conn = None
        if conn is not None:
            try:
                database_name = assert_safe_database(conn) if args.apply else None
                if args.apply and not is_safe_database_name(database_name or ""):
                    raise ValidationError(f"unsafe_database:{database_name}")
                if args.apply:
                    conn.commit()
            except ValidationError as exc:
                _json_print(_error_payload("UNSAFE_DATABASE", message=str(exc)))
                return 3
            except Exception as exc:
                _json_print(_error_payload("DB_GUARD_FAILED", exc))
                return 4
        checkpoint = args.checkpoint or default_checkpoint_path()
        result = run_sync(
            conn,
            codes,
            all_codes=args.all,
            start=start,
            end=end,
            apply=args.apply,
            history_only=args.history_only,
            checkpoint_path=checkpoint,
            today=today,
        )
        if database_name:
            result["database"] = database_name
        _json_print(result)
        status = result.get("status")
        return 0 if status in ("ok", "empty") else 1
    except ValidationError as exc:
        _json_print(_error_payload(str(exc)))
        return 2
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
