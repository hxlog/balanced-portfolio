import { NextRequest } from "next/server";
import { and, asc, eq, gte, lte } from "drizzle-orm";
import { db } from "@/lib/db";
import { bpMacroSeries } from "@/lib/db/schema";
import { v1OkResponse, withApiV1Auth } from "@/lib/bff/v1-handler";

export async function GET(request: NextRequest) {
  return withApiV1Auth(request, "valuation", async (_gate, headers) => {
    const sp = request.nextUrl.searchParams;
    const start = sp.get("start")?.trim() || null;
    const end = sp.get("end")?.trim() || null;
    const limit = Math.min(5000, Math.max(1, Math.trunc(Number(sp.get("limit") ?? 2000) || 2000)));

    const rows = await db
      .select({
        date: bpMacroSeries.tradeDate,
        value: bpMacroSeries.value,
        unit: bpMacroSeries.unit,
        source: bpMacroSeries.source,
      })
      .from(bpMacroSeries)
      .where(
        and(
          eq(bpMacroSeries.seriesCode, "cn_10y_yield"),
          start ? gte(bpMacroSeries.tradeDate, start) : undefined,
          end ? lte(bpMacroSeries.tradeDate, end) : undefined,
        ),
      )
      .orderBy(asc(bpMacroSeries.tradeDate))
      .limit(limit + 1);

    const truncated = rows.length > limit;
    const out = rows.slice(0, limit).map((r) => ({
      date: String(r.date).slice(0, 10),
      value: Number(r.value),
      unit: r.unit,
      source: r.source,
    }));

    return {
      response: v1OkResponse(
        out,
        { rows: out.length, series_code: "cn_10y_yield", truncated },
        headers,
      ),
      rows: out.length,
    };
  });
}
