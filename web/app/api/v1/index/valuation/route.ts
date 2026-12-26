import { NextRequest } from "next/server";
import { and, asc, eq, gte, inArray, lte } from "drizzle-orm";
import { db } from "@/lib/db";
import { bpIndexValuationDaily } from "@/lib/db/schema";
import {
  v1ErrorResponse,
  v1OkResponse,
  withApiV1Auth,
} from "@/lib/bff/v1-handler";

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

    const start = sp.get("start")?.trim() || null;
    const end = sp.get("end")?.trim() || null;
    const limit = Math.min(5000, Math.max(1, Math.trunc(Number(sp.get("limit") ?? 2000) || 2000)));

    const rows = await db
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

    const truncated = rows.length > limit;
    const out = rows.slice(0, limit).map((r) => ({
      code: r.code,
      date: String(r.date).slice(0, 10),
      pe_ttm: r.pe_ttm != null ? Number(r.pe_ttm) : null,
      pb: r.pb != null ? Number(r.pb) : null,
      dividend_yield_ttm:
        r.dividend_yield_ttm != null ? Number(r.dividend_yield_ttm) : null,
      erp: r.erp != null ? Number(r.erp) : null,
    }));

    return {
      response: v1OkResponse(out, { rows: out.length, codes, truncated }, headers),
      rows: out.length,
    };
  });
}
