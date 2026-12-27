import { NextResponse } from "next/server";
import { queryDataHealthSummary } from "@/lib/bff/queries-ops";

/**
 * GET /api/v1/market/data-health — 匿名可读的数据健康摘要（脱敏聚合，docs/API.md §4.12）。
 * 返回 freshness / index_quote_health / dataset_state / backlog / source_health_7d /
 * unresolved_issues / daily_audit（并保留 stat_date / checks 兼容字段）。
 */
export async function GET() {
  try {
    const summary = await queryDataHealthSummary();
    return NextResponse.json({
      data: {
        stat_date: summary.daily_audit.stat_date,
        checks: summary.daily_audit.checks,
        freshness: summary.freshness,
        index_quote_health: summary.index_quote_health,
        dataset_state: summary.dataset_state,
        backlog: summary.backlog,
        source_health_7d: summary.source_health_7d,
        unresolved_issues: summary.unresolved_issues,
        daily_audit: summary.daily_audit,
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
