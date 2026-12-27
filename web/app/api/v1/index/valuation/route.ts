import { NextRequest } from "next/server";
import { and, asc, eq, gte, inArray, lte, sql } from "drizzle-orm";
import { db } from "@/lib/db";
import { bpIndexValuationDaily } from "@/lib/db/schema";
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

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const V1_FIELDS = ["pe_ttm", "pb", "dividend_yield_ttm", "erp"] as const;

export async function GET(request: NextRequest) {
  return withApiV1Auth(request, "valuation", async (_gate, headers) => {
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
    if (codes.length === 0 || codes.length > 50) {
      return {
        response: v1ErrorResponse(400, "invalid_parameter", "codes 数量须在 1..50", headers),
      };
    }

    const fieldsParsed = parseV1ListParam(sp.get("fields"), V1_FIELDS, V1_FIELDS);
    if (!fieldsParsed.ok) {
      return {
        response: v1ErrorResponse(400, "invalid_parameter", `fields ${fieldsParsed.message}`, headers, {
          field: "fields",
          invalid: fieldsParsed.invalid,
          allowed: [...V1_FIELDS],
        }),
      };
    }
    const fields = fieldsParsed.items;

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

    const result = await db
      .select({
        code: bpIndexValuationDaily.indexCode,
        date: bpIndexValuationDaily.tradeDate,
        pe_ttm: bpIndexValuationDaily.peTtm,
        pb: bpIndexValuationDaily.pb,
        dividend_yield_ttm: bpIndexValuationDaily.dividendYieldTtm,
        erp: bpIndexValuationDaily.erp,
      })
      .from(bpIndexValuationDaily)
      .where(
        and(
          eq(bpIndexValuationDaily.isPrimary, true),
          inArray(bpIndexValuationDaily.indexCode, codes),
          start ? gte(bpIndexValuationDaily.tradeDate, start) : undefined,
          end ? lte(bpIndexValuationDaily.tradeDate, end) : undefined,
        ),
      )
      .orderBy(asc(bpIndexValuationDaily.tradeDate), asc(bpIndexValuationDaily.indexCode))
      .limit(limit + 1);

    const truncated = result.length > limit;
    const slice = result.slice(0, limit);
    const out = slice.map((r) => {
      const full: Record<string, unknown> = {
        code: r.code,
        date: String(r.date).slice(0, 10),
        pe_ttm: r.pe_ttm != null ? Number(r.pe_ttm) : null,
        pb: r.pb != null ? Number(r.pb) : null,
        dividend_yield_ttm:
          r.dividend_yield_ttm != null ? Number(r.dividend_yield_ttm) : null,
        erp: r.erp != null ? Number(r.erp) : null,
      };
      const projected: Record<string, unknown> = { code: full.code, date: full.date };
      for (const field of fields) projected[field] = full[field];
      return projected;
    });

    if (formatParsed.csv) {
      return {
        response: v1CsvResponse(out, ["code", "date", ...fields], "index_valuation.csv", headers),
        rows: out.length,
      };
    }

    return {
      response: v1OkResponse(
        out,
        {
          rows: out.length,
          codes,
          fields,
          limit,
          truncated,
        },
        headers,
      ),
      rows: out.length,
    };
  });
}
