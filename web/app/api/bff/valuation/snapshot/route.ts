import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest } from "@/lib/bff/guard";
import { queryValuationSnapshot } from "@/lib/bff/queries-valuation";

export async function GET(request: NextRequest) {
  const guard = await guardBffRequest(request);
  if (!guard.ok) return guard.response;

  const window = request.nextUrl.searchParams.get("window") ?? "5y";
  const payload = await queryValuationSnapshot(window);
  // 客户端契约：data 是快照行数组；其他维度收入 meta。
  const updated = payload.indices
    .map((row) => row.updated_at)
    .filter((value): value is string => typeof value === "string");
  return NextResponse.json(
    {
      data: payload.indices,
      meta: {
        window: payload.window,
        as_of: payload.as_of,
        updated_at: updated.length ? updated.sort().at(-1) : null,
        rows: payload.indices.length,
        total: payload.total,
        overview: payload.overview,
        cached: false,
      },
      error: null,
    },
    { headers: guard.headers },
  );
}
