import { NextRequest } from "next/server";
import { sql } from "drizzle-orm";
import { db } from "@/lib/db";
import {
  parseV1Limit,
  parseV1ListParam,
  v1CsvResponse,
  v1ErrorResponse,
  v1OkResponse,
  wantsV1Csv,
  withApiV1Auth,
  sqlTextArray,
} from "@/lib/bff/v1-handler";

const PERCENTILE_METRICS = [
  "pe_ttm",
  "pe_static",
  "pb",
  "dividend_yield_ttm",
  "dividend_yield_lyr",
  "erp",
] as const;
const PERCENTILE_WINDOWS = ["1y", "3y", "5y", "10y", "all"] as const;
const CSV_COLUMNS = [
  "code",
  "as_of",
  "metric",
  "window",
  "calc_src",
  "pct",
  "mean",
  "sd",
  "p20",
  "p50",
  "p80",
  "min_value",
  "max_value",
  "sample_size",
] as const;

export async function GET(request: NextRequest) {
  return withApiV1Auth(request, "percentile", async (_gate, headers) => {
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
    if (codes.length === 0) {
      return {
        response: v1ErrorResponse(400, "invalid_parameter", "codes 不能为空", headers),
      };
    }
    if (codes.length > 50) {
      return {
        response: v1ErrorResponse(400, "too_many_codes", "codes 最多 50 个", headers, {
          max_codes: 50,
          count: codes.length,
        }),
      };
    }

    const metricsParsed = parseV1ListParam(sp.get("metrics"), PERCENTILE_METRICS, ["pe_ttm"]);
    if (!metricsParsed.ok) {
      return {
        response: v1ErrorResponse(400, "invalid_parameter", `metrics ${metricsParsed.message}`, headers, {
          field: "metrics",
          invalid: metricsParsed.invalid,
          allowed: [...PERCENTILE_METRICS],
        }),
      };
    }
    const windowsParsed = parseV1ListParam(sp.get("windows"), PERCENTILE_WINDOWS, ["5y"]);
    if (!windowsParsed.ok) {
      return {
        response: v1ErrorResponse(400, "invalid_parameter", `windows ${windowsParsed.message}`, headers, {
          field: "windows",
          invalid: windowsParsed.invalid,
          allowed: [...PERCENTILE_WINDOWS],
        }),
      };
    }
    const metrics = metricsParsed.items;
    const windows = windowsParsed.items;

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

    const knownRes = await db.execute<{ index_code: string }>(sql`
      SELECT index_code FROM bp_index_master
      WHERE index_code = ANY(${sqlTextArray(codes)})
    `);
    const known = new Set((knownRes.rows ?? []).map((r) => r.index_code));
    const unknown = codes.filter((code) => !known.has(code));
    if (unknown.length > 0) {
      return {
        response: v1ErrorResponse(
          404,
          "unknown_code",
          `以下指数代码不存在: ${unknown.join(", ")}`,
          headers,
          { codes: unknown },
        ),
      };
    }

    const res = await db.execute<{
      code: string;
      as_of: string;
      metric: string;
      window: string;
      calc_src: string | null;
      pct: string | null;
      mean: string | null;
      sd: string | null;
      p20: string | null;
      p50: string | null;
      p80: string | null;
      min_value: string | null;
      max_value: string | null;
      sample_size: number;
    }>(sql`
      SELECT DISTINCT ON (index_code, metric, window_key)
             index_code AS code,
             as_of_date::text AS as_of,
             metric,
             window_key AS window,
             calc_src,
             pct, mean, sd, p20, p50, p80, min_value, max_value, sample_size
      FROM bp_index_percentile
      WHERE index_code = ANY(${sqlTextArray(codes)})
        AND metric = ANY(${sqlTextArray(metrics)})
        AND window_key = ANY(${sqlTextArray(windows)})
      ORDER BY index_code, metric, window_key, as_of_date DESC, calc_src
      LIMIT ${limit + 1}
    `);

    const allRows = res.rows ?? [];
    const truncated = allRows.length > limit;
    const rows = allRows.slice(0, limit).map((r) => ({
      code: r.code,
      as_of: String(r.as_of).slice(0, 10),
      metric: r.metric,
      window: r.window,
      calc_src: r.calc_src,
      pct: r.pct != null ? Number(r.pct) : null,
      mean: r.mean != null ? Number(r.mean) : null,
      sd: r.sd != null ? Number(r.sd) : null,
      p20: r.p20 != null ? Number(r.p20) : null,
      p50: r.p50 != null ? Number(r.p50) : null,
      p80: r.p80 != null ? Number(r.p80) : null,
      min_value: r.min_value != null ? Number(r.min_value) : null,
      max_value: r.max_value != null ? Number(r.max_value) : null,
      sample_size: Number(r.sample_size),
    }));

    if (formatParsed.csv) {
      return {
        response: v1CsvResponse(rows, CSV_COLUMNS, "index_percentile.csv", headers),
        rows: rows.length,
      };
    }

    return {
      response: v1OkResponse(
        rows,
        { rows: rows.length, codes, metrics, windows, limit, truncated },
        headers,
      ),
      rows: rows.length,
    };
  });
}
