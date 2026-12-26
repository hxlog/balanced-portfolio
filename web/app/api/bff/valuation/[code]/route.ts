import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest } from "@/lib/bff/guard";
import { queryValuationDetail } from "@/lib/bff/queries-valuation";

export async function GET(
  request: NextRequest,
  context: { params: Promise<{ code: string }> },
) {
  const guard = await guardBffRequest(request);
  if (!guard.ok) return guard.response;

  const { code } = await context.params;
  if (!code || code.length > 32) {
    return NextResponse.json(
      { error: "指数代码格式非法" },
      { status: 400, headers: guard.headers },
    );
  }
  const metric = request.nextUrl.searchParams.get("metric") ?? "pe_ttm";
  const window = request.nextUrl.searchParams.get("window") ?? "5y";
  const payload = await queryValuationDetail(code, metric, window);
  if (!payload) {
    return NextResponse.json(
      { error: "指数不存在" },
      { status: 404, headers: guard.headers },
    );
  }
  return NextResponse.json(
    { data: payload, error: null },
    { headers: guard.headers },
  );
}
