import { NextResponse } from "next/server";
import { apiBase, internalHeaders } from "@/lib/session-server";

/**
 * GET /api/v1/market/data-freshness — 匿名可读的全局数据新鲜度（8+ 类数据）。
 *
 * 直接转发内网 FastAPI 的同一端点（bp_api/freshness.py），保证与前端契约
 * （is_stale / lag_days / source / meta.latest_complete_date / all_complete /
 * expected_date / missing / cached / generated_at）完全一致，避免 Next 侧双实现漂移。
 * 上游不可用时返回空的同形信封（页面按「获取中/暂不可用」展示，绝不伪造日期）。
 */
export async function GET() {
  try {
    const upstream = await fetch(`${apiBase()}/api/v1/market/data-freshness`, {
      headers: internalHeaders({ Accept: "application/json" }),
      cache: "no-store",
      signal: AbortSignal.timeout(10_000),
    });
    const body = await upstream.text();
    return new NextResponse(body, {
      status: upstream.status,
      headers: {
        "content-type": upstream.headers.get("content-type") ?? "application/json; charset=utf-8",
      },
    });
  } catch {
    return NextResponse.json({
      data: [],
      meta: {
        latest_complete_date: null,
        all_complete: false,
        expected_date: null,
        missing: [],
        cached: false,
        generated_at: null,
      },
      error: null,
    });
  }
}
