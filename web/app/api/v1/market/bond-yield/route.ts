import { NextRequest } from "next/server";
import { sql } from "drizzle-orm";
import { db } from "@/lib/db";
import {
  parseV1Limit,
  v1CsvResponse,
  v1ErrorResponse,
  v1OkResponse,
  wantsV1Csv,
  withApiV1Auth,
  sqlTextArray,
} from "@/lib/bff/v1-handler";

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const CSV_COLUMNS = ["date", "value", "unit", "source"] as const;

/**
 * 10Y 国债收益率（`cn_10y_yield`）。
 *
 * 与 `web/lib/macro-data.ts` 同一口径：只读版本化观测视图 `ads.macro_history`，
 * 并按 `bp_source_policy`（dataset='macro_rates'、allow_mcp 且已复核）逐来源过滤。
 * 默认拒绝：没有任何放行来源时返回 403 `source_not_allowed`。
 */
export async function GET(request: NextRequest) {
  return withApiV1Auth(request, "valuation", async (_gate, headers) => {
    const policyRows = await db.execute<{ source: string }>(
      sql`SELECT source FROM bp_source_policy
           WHERE dataset = 'macro_rates' AND allow_mcp = TRUE AND reviewed_at IS NOT NULL
           ORDER BY source`,
    );
    const allowedSources = (policyRows.rows ?? [])
      .map((row) => row.source)
      .filter((source): source is string => typeof source === "string" && source.length > 0);
    if (allowedSources.length === 0) {
      return {
        response: v1ErrorResponse(
          403,
          "source_not_allowed",
          "该数据源尚未通过来源政策审阅，暂不可通过 API 分发",
          headers,
        ),
      };
    }

    const sp = request.nextUrl.searchParams;
    const start = sp.get("start")?.trim() || null;
    const end = sp.get("end")?.trim() || null;
    if ((start && !ISO_DATE_RE.test(start)) || (end && !ISO_DATE_RE.test(end))) {
      return {
        response: v1ErrorResponse(422, "invalid_date", "start/end 须为 YYYY-MM-DD", headers),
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

    const startFilter = start ? sql`AND trade_date >= ${start}::date` : sql``;
    const endFilter = end ? sql`AND trade_date <= ${end}::date` : sql``;

    const rowsResult = await db.execute<{
      trade_date: string;
      value: number | string;
      unit: string | null;
      source: string;
    }>(
      sql`SELECT to_char(trade_date, 'YYYY-MM-DD') AS trade_date,
                 value::float8 AS value, unit, source
            FROM (
              SELECT DISTINCT ON (trade_date)
                     trade_date, value, unit, source, observed_at
                FROM ads.macro_history
               WHERE series_code = 'cn_10y_yield'
                 AND source = ANY(${sqlTextArray(allowedSources)})
                 ${startFilter}
                 ${endFilter}
               ORDER BY trade_date, observed_at DESC NULLS LAST, source
            ) latest
           ORDER BY trade_date
           LIMIT ${limit + 1}`,
    );

    const allRows = rowsResult.rows ?? [];
    const truncated = allRows.length > limit;
    const out = allRows.slice(0, limit).map((r) => ({
      date: String(r.trade_date).slice(0, 10),
      value: Number(r.value),
      unit: r.unit,
      source: r.source,
    }));

    if (formatParsed.csv) {
      return {
        response: v1CsvResponse(out, CSV_COLUMNS, "bond_yield.csv", headers),
        rows: out.length,
      };
    }

    return {
      response: v1OkResponse(
        out,
        { rows: out.length, series_code: "cn_10y_yield", limit, truncated },
        headers,
      ),
      rows: out.length,
    };
  });
}
