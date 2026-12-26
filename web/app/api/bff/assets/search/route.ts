import { NextRequest, NextResponse } from "next/server";
import { clampLimit, guardBffRequest } from "@/lib/bff/guard";
import { queryAssetsLazySearch } from "@/lib/bff/queries-market";

export async function GET(request: NextRequest) {
  const guard = await guardBffRequest(request);
  if (!guard.ok) return guard.response;

  const sp = request.nextUrl.searchParams;
  const q = sp.get("q")?.trim() ?? "";
  const category = sp.get("category")?.trim() ?? "";
  const market = sp.get("market")?.trim() ?? "";
  const industry = sp.get("industry")?.trim() ?? "";
  const adjust = sp.get("adjust")?.trim() ?? "bfq";
  const limit = clampLimit(sp.get("limit"), 30, 30);
  const offsetRaw = Number(sp.get("offset") ?? 0);
  const offset = Number.isFinite(offsetRaw) && offsetRaw > 0 ? Math.trunc(offsetRaw) : 0;

  if (q.length < 2 && !category && !market && !industry) {
    return NextResponse.json(
      {
        error: "请输入至少 2 个字符的搜索关键字或选择类别/市场/行业筛选条件",
        data: [],
      },
      { status: 400, headers: guard.headers },
    );
  }

  const result = await queryAssetsLazySearch({
    q,
    category,
    market,
    industry,
    adjust,
    limit,
    offset,
  });

  return NextResponse.json(
    {
      data: result.items,
      meta: {
        total: result.total,
        limit: result.limit,
        offset: result.offset,
      },
      error: null,
    },
    { headers: guard.headers },
  );
}
