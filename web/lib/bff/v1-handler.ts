import { NextRequest, NextResponse } from "next/server";
import { sql, type SQL } from "drizzle-orm";
import {
  authorizeApiV1Request,
  logApiV1Request,
  type TokenGateSuccess,
} from "@/lib/bff/api-token";
import { rateLimitHeaders } from "@/lib/rate-limit";

/**
 * 绑定 text[] 参数为 `ARRAY[$1,$2,...]::text[]` 片段。
 * 注意：Drizzle 的 sql 模板会把 JS 数组扁平化为多个占位符（`ANY(($1,$2))` 非法），
 * 因此必须显式构造 ARRAY[...]，不能直接 `ANY(${arr}::text[])`。
 */
export function sqlTextArray(values: readonly string[]): SQL {
  if (values.length === 0) return sql`ARRAY[]::text[]`;
  return sql`ARRAY[${sql.join(
    values.map((value) => sql`${value}`),
    sql`, `,
  )}]::text[]`;
}

/** 对外 /api/v1 通用单次响应上限（docs/API.md §3 通用限制）。 */
export const V1_MAX_ROWS = 50000;

/** 复权口径只有 bfq/hfq 两种；qfq（前复权）已于 2026-12-27 永久移除（ddl/100）。 */
export const V1_ADJUST_MODES = ["bfq", "hfq"] as const;
export type V1Adjust = (typeof V1_ADJUST_MODES)[number];

export function parseV1Adjust(
  raw: string | null,
): { ok: true; adjust: V1Adjust } | { ok: false; message: string } {
  const adjust = ((raw ?? "bfq").trim().toLowerCase() || "bfq");
  if (adjust !== "bfq" && adjust !== "hfq") {
    return { ok: false, message: "adjust 仅支持 bfq / hfq" };
  }
  return { ok: true, adjust };
}

export type V1LimitParseResult =
  | { ok: true; limit: number }
  | { ok: false; code: "invalid_limit" | "validation_error"; message: string };

/**
 * 解析 `limit` 查询参数：默认 50000，范围 1..max（默认 50000）。
 * 非整数 → 422 validation_error（与 FastAPI Query(int) 一致）；越界 → 422 invalid_limit。
 */
export function parseV1Limit(
  raw: string | null,
  options: { max?: number; defaultValue?: number } = {},
): V1LimitParseResult {
  const max = options.max ?? V1_MAX_ROWS;
  const defaultValue = options.defaultValue ?? V1_MAX_ROWS;
  if (raw === null || raw.trim() === "") return { ok: true, limit: defaultValue };
  const text = raw.trim();
  if (!/^-?\d+$/.test(text)) {
    return { ok: false, code: "validation_error", message: "limit 必须为整数" };
  }
  const n = Number(text);
  if (!Number.isSafeInteger(n) || n < 1 || n > max) {
    return { ok: false, code: "invalid_limit", message: `limit 必须在 1..${max} 之间` };
  }
  return { ok: true, limit: n };
}

/** 解析 `format`（json/csv）或 Accept 头，决定是否返回 CSV。非法 format → invalid_parameter。 */
export function wantsV1Csv(
  request: NextRequest,
  formatParam: string | null,
): { ok: true; csv: boolean } | { ok: false; message: string } {
  if (formatParam !== null && formatParam.trim() !== "") {
    const choice = formatParam.trim().toLowerCase();
    if (choice !== "json" && choice !== "csv") {
      return { ok: false, message: "format 仅支持 json / csv" };
    }
    return { ok: true, csv: choice === "csv" };
  }
  return {
    ok: true,
    csv: (request.headers.get("accept") ?? "").toLowerCase().includes("text/csv"),
  };
}

/** 解析逗号分隔枚举参数；空值用默认值，非法值列出 invalid（与 FastAPI `_parse_list_param` 一致）。 */
export function parseV1ListParam(
  raw: string | null,
  allowed: readonly string[],
  defaultValue: readonly string[],
): { ok: true; items: string[] } | { ok: false; invalid: string[]; message: string } {
  if (raw === null || raw.trim() === "") return { ok: true, items: [...defaultValue] };
  const items = raw
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
  if (items.length === 0) return { ok: false, invalid: [], message: "参数不能为空" };
  const invalid = items.filter((item) => !allowed.includes(item));
  if (invalid.length > 0) {
    return { ok: false, invalid, message: `含非法值: ${invalid.join(", ")}` };
  }
  return { ok: true, items: Array.from(new Set(items)) };
}

export function v1ErrorResponse(
  status: number,
  code: string,
  message: string,
  headers?: Record<string, string>,
  meta: Record<string, unknown> = {},
): NextResponse {
  return NextResponse.json(
    {
      data: null,
      meta,
      error: { code, message, ...meta },
    },
    { status, headers },
  );
}

export function v1OkResponse(
  data: unknown,
  meta: Record<string, unknown>,
  headers?: Record<string, string>,
): NextResponse {
  return NextResponse.json(
    {
      data,
      meta: { cached: false, ...meta },
      error: null,
    },
    { status: 200, headers },
  );
}

export function v1CsvResponse(
  rows: Array<Record<string, unknown>>,
  columns: readonly string[],
  filename: string,
  headers?: Record<string, string>,
): NextResponse {
  const escape = (val: unknown): string => {
    if (val === null || val === undefined) return "";
    const s = typeof val === "object" ? JSON.stringify(val) : String(val);
    if (/[",\r\n]/.test(s)) {
      return `"${s.replace(/"/g, '""')}"`;
    }
    return s;
  };
  const lines = [columns.join(",")];
  for (const r of rows) {
    lines.push(columns.map((c) => escape(r[c])).join(","));
  }
  const csvWithBom = "\uFEFF" + lines.join("\r\n") + "\r\n";
  return new NextResponse(csvWithBom, {
    status: 200,
    headers: {
      "Content-Type": "text/csv; charset=utf-8",
      "Content-Disposition": `attachment; filename="${filename}"`,
      ...(headers ?? {}),
    },
  });
}

export async function withApiV1Auth(
  request: NextRequest,
  requiredScope: string | undefined,
  handler: (
    gate: TokenGateSuccess,
    headers: Record<string, string>,
  ) => Promise<{ response: NextResponse; rows?: number | null }>,
  options?: { log?: boolean },
): Promise<NextResponse> {
  const started = Date.now();
  const shouldLog = options?.log !== false;
  const gate = await authorizeApiV1Request(request, requiredScope);
  if (!gate.ok) {
    if (shouldLog) {
      await logApiV1Request({
        tokenId: null,
        path: request.nextUrl.pathname,
        status: gate.status,
        latencyMs: Date.now() - started,
      });
    }
    return v1ErrorResponse(gate.status, gate.code, gate.message, gate.headers);
  }

  const headers = rateLimitHeaders(gate.rateLimit);
  if (gate.dailyRemaining !== null) {
    headers["X-Daily-Quota-Remaining"] = String(gate.dailyRemaining);
  }

  try {
    const out = await handler(gate, headers);
    if (shouldLog) {
      await logApiV1Request({
        tokenId: gate.token.tokenId,
        path: request.nextUrl.pathname,
        status: out.response.status,
        latencyMs: Date.now() - started,
        rows: out.rows ?? null,
      });
    }
    return out.response;
  } catch (err) {
    if (shouldLog) {
      await logApiV1Request({
        tokenId: gate.token.tokenId,
        path: request.nextUrl.pathname,
        status: 500,
        latencyMs: Date.now() - started,
      });
    }
    // 不向 API 客户端泄漏内部错误信息（SQL/表名/堆栈）；细节只写服务端日志。
    console.error("[api/v1] handler error:", err);
    return v1ErrorResponse(500, "internal_error", "内部查询异常，请稍后重试", headers);
  } finally {
    await gate.slot.release();
  }
}
