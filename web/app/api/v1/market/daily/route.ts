import { NextRequest } from "next/server";
import { sql } from "drizzle-orm";
import { db } from "@/lib/db";
import {
  v1CsvResponse,
  v1ErrorResponse,
  v1OkResponse,
  withApiV1Auth,
} from "@/lib/bff/v1-handler";

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const ALLOWED_ADJUST = new Set(["bfq", "qfq", "hfq"]);
const MAX_CODES = 50;
const MAX_ROWS = 5000;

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

    const adjust = (sp.get("adjust") ?? "bfq").trim().toLowerCase();
    if (!ALLOWED_ADJUST.has(adjust)) {
      return {
        response: v1ErrorResponse(
          400,
          "invalid_parameter",
          "adjust 仅支持 bfq / qfq / hfq",
          headers,
        ),
      };
    }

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

    const rawLimit = Number(sp.get("limit") ?? MAX_ROWS);
    if (!Number.isFinite(rawLimit) || rawLimit < 1 || rawLimit > MAX_ROWS) {
      return {
        response: v1ErrorResponse(
          422,
          "invalid_limit",
          `limit 必须在 1..${MAX_ROWS} 之间`,
          headers,
        ),
      };
    }
    const limit = Math.trunc(rawLimit);
    const format = sp.get("format")?.trim().toLowerCase();
    const wantsCsv =
      format === "csv" ||
      (!format && (request.headers.get("accept") || "").toLowerCase().includes("text/csv"));

    // For qfq (or stocks in general) query bp_stock_quote_daily if qfq requested, else bp_quote_clean first
    const tableSql =
      adjust === "qfq"
        ? sql`
          SELECT DISTINCT ON (q.symbol, q.trade_date)
                 q.symbol AS code, q.source, q.trade_date::text AS date,
                 q.open::float8 AS open, q.high::float8 AS high,
                 q.low::float8 AS low, q.close::float8 AS close,
                 q.pct_change::float8 AS ret
          FROM bp_stock_quote_daily q
          WHERE q.symbol = ANY(${codes}::text[])
            AND q.adjust = 'qfq'
            AND (${start}::date IS NULL OR q.trade_date >= ${start}::date)
            AND (${end}::date IS NULL OR q.trade_date <= ${end}::date)
          ORDER BY q.symbol, q.trade_date, q.source
          LIMIT ${limit + 1}
        `
        : sql`
          SELECT symbol AS code, source, trade_date::text AS date,
                 open::float8 AS open, high::float8 AS high,
                 low::float8 AS low, close::float8 AS close,
                 ret
          FROM (
            SELECT DISTINCT ON (q.symbol, q.trade_date)
                   q.symbol, q.source, q.trade_date, q.open, q.high, q.low, q.close, q.ret
            FROM bp_quote_clean q
            LEFT JOIN bp_data_source d ON d.code = q.source
            WHERE q.symbol = ANY(${codes}::text[])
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
