import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest } from "@/lib/bff/guard";
import { queryValuationSnapshot } from "@/lib/bff/queries-valuation";

export async function GET(request: NextRequest) {
  const guard = await guardBffRequest(request);
  if (!guard.ok) return guard.response;

  const window = request.nextUrl.searchParams.get("window") ?? "5y";
  const payload = await queryValuationSnapshot(window);
  return NextResponse.json(
    { data: payload, error: null },
    { headers: guard.headers },
  );
}
