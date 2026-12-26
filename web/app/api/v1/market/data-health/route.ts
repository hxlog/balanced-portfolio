import { NextResponse } from "next/server";
import { queryDataHealthSummary } from "@/lib/bff/queries-ops";

export async function GET() {
  try {
    const summary = await queryDataHealthSummary();
    return NextResponse.json({
      data: {
        stat_date: summary.daily_audit.stat_date,
        checks: summary.daily_audit.checks,
        freshness: summary.freshness,
        index_quote_health: summary.index_quote_health,
      },
      meta: {
        available: true,
        sanitized: true,
        generated_at: summary.generated_at,
      },
      error: null,
    });
  } catch {
    return NextResponse.json({
      data: null,
      meta: { available: false, reason: "audit_table_unavailable" },
      error: null,
    });
  }
}
