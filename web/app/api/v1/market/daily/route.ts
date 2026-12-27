import { NextRequest } from "next/server";
import { sql } from "drizzle-orm";
import { db } from "@/lib/db";
import {
  parseV1Adjust,
  parseV1Limit,
  v1CsvResponse,
  v1ErrorResponse,
  v1OkResponse,
  wantsV1Csv,
  withApiV1Auth,
  sqlTextArray,
} from "@/lib/bff/v1-handler";

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const MAX_CODES = 50;

export async function GET(request: NextRequest) {
  return withApiV1Auth(request, "quotes", async (_gate, headers) => {
    const sp = request.nextUrl.searchParams;
    const rawCodes = sp.get("codes")?.trim() ?? "";
    if (!rawCodes) {
      return {
        response: v1ErrorResponse(400, "missing_parameter", "codes 为必填参数", headers),
      };
    }
    const codes = Array.from(
      new Set(
        rawCodes
          .split(",")
          .map((c) => c.trim())
          .filter(Boolean),
      ),
    );
    if (codes.length === 0 || codes.length > MAX_CODES) {
      return {
        response: v1ErrorResponse(
          400,
          codes.length === 0 ? "invalid_parameter" : "too_many_codes",
          `codes 数量须在 1..${MAX_CODES} 之间`,
          headers,
        ),
      };
    }

    const adjustParsed = parseV1Adjust(sp.get("adjust"));
    if (!adjustParsed.ok) {
      return {
        response: v1ErrorResponse(
          400,
          "invalid_parameter",
          adjustParsed.message,
          headers,
          { field: "adjust", allowed: ["bfq", "hfq"] },
        ),
      };
    }
    const adjust = adjustParsed.adjust;

    const start = sp.get("start")?.trim() || null;
    const end = sp.get("end")?.trim() || null;
    if ((start && !ISO_DATE_RE.test(start)) || (end && !ISO_DATE_RE.test(end))) {
      return {
        response: v1ErrorResponse(
          422,
          "invalid_date",
          "start/end 须为 YYYY-MM-DD",
          headers,
        ),
      };
    }
    if (start && end && start > end) {
      return {
        response: v1ErrorResponse(422, "invalid_range", "start 不能晚于 end", headers),
      };
    }

    const limitParsed = parseV1Limit(sp.get("limit"));
    if (!limitParsed.ok) {
      return {
        response: v1ErrorResponse(422, limitParsed.code, limitParsed.message, headers),
      };
    }
    const limit = limitParsed.limit;
    const formatParsed = wantsV1Csv(request, sp.get("format"));
    if (!formatParsed.ok) {
      return {
        response: v1ErrorResponse(400, "invalid_parameter", formatParsed.message, headers),
      };
    }
    const wantsCsv = formatParsed.csv;

    const tableSql = sql`
      SELECT symbol AS code, source, trade_date::text AS date,
             open::float8 AS open, high::float8 AS high,
             low::float8 AS low, close::float8 AS close,
             ret
      FROM (
        SELECT DISTINCT ON (q.symbol, q.trade_date)
               q.symbol, q.source, q.trade_date, q.open, q.high, q.low, q.close, q.ret
        FROM bp_quote_clean q
        LEFT JOIN bp_data_source d ON d.code = q.source
        WHERE q.symbol = ANY(${sqlTextArray(codes)})
          AND q.adjust = ${adjust}
          AND (${start}::date IS NULL OR q.trade_date >= ${start}::date)
          AND (${end}::date IS NULL OR q.trade_date <= ${end}::date)
        ORDER BY q.symbol, q.trade_date, COALESCE(d.is_backup, FALSE) ASC, q.source
      ) dedup
      ORDER BY trade_date, symbol
      LIMIT ${limit + 1}
    `;

    const res = await db.execute<{
      code: string;
      source: string;
      date: string;
      open: number | null;
      high: number | null;
      low: number | null;
      close: number | null;
      ret: number | null;
    }>(tableSql);

    // 未知代码（或该代码没有所请求复权口径的数据）→ 404 unknown_code，与 docs/API.md §4.1 一致。
    const knownRes = await db.execute<{ symbol: string }>(sql`
      SELECT DISTINCT symbol FROM bp_quote_clean
      WHERE symbol = ANY(${sqlTextArray(codes)}) AND adjust = ${adjust}
    `);
    const known = new Set((knownRes.rows ?? []).map((r) => r.symbol));
    const unknown = codes.filter((code) => !known.has(code));
    if (unknown.length > 0) {
      return {
        response: v1ErrorResponse(
          404,
          "unknown_code",
          `以下代码不存在或没有该复权口径数据: ${unknown.join(", ")}`,
          headers,
          { codes: unknown },
        ),
      };
    }

    const allRows = res.rows ?? [];
    const truncated = allRows.length > limit;
    const rows = allRows.slice(0, limit);

    if (wantsCsv) {
      return {
        response: v1CsvResponse(
          rows,
          ["code", "source", "date", "open", "high", "low", "close", "ret"],
          "market_daily.csv",
          headers,
        ),
        rows: rows.length,
      };
    }

    return {
      response: v1OkResponse(
        rows,
        {
          rows: rows.length,
          codes,
          adjust,
          truncated,
        },
        headers,
      ),
      rows: rows.length,
    };
  });
}
