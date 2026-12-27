import { NextRequest, NextResponse } from "next/server";
import { clampLimit, guardBffRequest } from "@/lib/bff/guard";
import { apiBase, internalHeaders } from "@/lib/session-server";

export async function GET(request: NextRequest) {
  const guard = await guardBffRequest(request);
  if (!guard.ok) return guard.response;

  const sp = request.nextUrl.searchParams;
  const q = sp.get("q")?.trim() ?? "";
  const category = sp.get("category")?.trim() ?? "";
  const market = sp.get("market")?.trim() ?? "";
  const adjust = sp.get("adjust")?.trim() ?? "bfq";
  const limit = clampLimit(sp.get("limit"), 30, 30);
  const offsetRaw = Number(sp.get("offset") ?? 0);
  const offset = Number.isFinite(offsetRaw) && offsetRaw > 0 ? Math.trunc(offsetRaw) : 0;

  if (q.length < 2 && !category && !market) {
    return NextResponse.json(
      {
        error: "请输入至少 2 个字符的搜索关键字或选择类别/市场/行业筛选条件",
        data: [],
      },
      { status: 400, headers: guard.headers },
    );
  }

  const params = new URLSearchParams({
    limit: String(limit),
    offset: String(offset),
    adjust,
  });
  if (q) params.set("q", q);
  if (category) params.set("type", category);
  if (market) params.set("market", market);

  try {
    const upstream = await fetch(
      `${apiBase()}/api/assets/unified?${params.toString()}`,
      {
        headers: internalHeaders({ Accept: "application/json" }),
        cache: "no-store",
        signal: AbortSignal.timeout(10_000),
      },
    );
    const payload = await upstream.json();
    return NextResponse.json(payload, {
      status: upstream.status,
      headers: guard.headers,
    });
  } catch {
    return NextResponse.json(
      { error: "资产池检索暂时不可用", data: [], meta: {} },
      { status: 502, headers: guard.headers },
    );
  }
}
