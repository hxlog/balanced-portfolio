import { NextRequest, NextResponse } from "next/server";
import {
  authorizeApiV1Request,
  logApiV1Request,
  type TokenGateSuccess,
} from "@/lib/bff/api-token";
import { rateLimitHeaders } from "@/lib/rate-limit";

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
): Promise<NextResponse> {
  const started = Date.now();
  const gate = await authorizeApiV1Request(request, requiredScope);
  if (!gate.ok) {
    await logApiV1Request({
      tokenId: null,
      path: request.nextUrl.pathname,
      status: gate.status,
      latencyMs: Date.now() - started,
    });
    return v1ErrorResponse(gate.status, gate.code, gate.message, gate.headers);
  }

  const headers = rateLimitHeaders(gate.rateLimit);
  if (gate.dailyRemaining !== null) {
    headers["X-Daily-Quota-Remaining"] = String(gate.dailyRemaining);
  }

  try {
    const out = await handler(gate, headers);
    await logApiV1Request({
      tokenId: gate.token.tokenId,
      path: request.nextUrl.pathname,
      status: out.response.status,
      latencyMs: Date.now() - started,
      rows: out.rows ?? null,
    });
    return out.response;
  } catch (err) {
    await logApiV1Request({
      tokenId: gate.token.tokenId,
      path: request.nextUrl.pathname,
      status: 500,
      latencyMs: Date.now() - started,
    });
    const msg = err instanceof Error ? err.message : "内部查询异常";
    return v1ErrorResponse(500, "internal_error", msg, headers);
  } finally {
    await gate.slot.release();
  }
}
