import { NextRequest } from "next/server";
import { sql } from "drizzle-orm";
import { db } from "@/lib/db";
import {
  v1ErrorResponse,
  v1OkResponse,
  withApiV1Auth,
} from "@/lib/bff/v1-handler";

const VALID_METRICS = new Set([
  "pe_ttm",
  "pe_static",
  "pb",
  "dividend_yield_ttm",
  "dividend_yield_lyr",
  "erp",
]);
const VALID_WINDOWS = new Set(["1y", "3y", "5y", "10y", "all"]);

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
    ).slice(0, 50);

    const metrics = (sp.get("metrics") ?? "pe_ttm")
      .split(",")
      .map((s) => s.trim())
      .filter((s) => VALID_METRICS.has(s));
    const windows = (sp.get("windows") ?? "5y")
      .split(",")
      .map((s) => s.trim())
      .filter((s) => VALID_WINDOWS.has(s));

    if (metrics.length === 0 || windows.length === 0) {
      return {
        response: v1ErrorResponse(
          400,
          "invalid_parameter",
          "metrics 或 windows 含非法参数",
          headers,
        ),
      };
    }

    const res = await db.execute<{
      code: string;
      as_of: string;
      metric: string;
      window: string;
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
             pct, mean, sd, p20, p50, p80, min_value, max_value, sample_size
      FROM bp_index_percentile
      WHERE index_code = ANY(${codes}::text[])
        AND metric = ANY(${metrics}::text[])
        AND window_key = ANY(${windows}::text[])
      ORDER BY index_code, metric, window_key, as_of_date DESC
      LIMIT 1000
    `);

    const rows = (res.rows ?? []).map((r) => ({
      code: r.code,
      as_of: r.as_of,
      metric: r.metric,
      window: r.window,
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

    return {
      response: v1OkResponse(rows, { rows: rows.length, codes, metrics, windows }, headers),
      rows: rows.length,
    };
  });
}
