import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest } from "@/lib/bff/guard";
import { queryValuationMvi } from "@/lib/bff/queries-valuation";

export async function GET(request: NextRequest) {
  const guard = await guardBffRequest(request);
  if (!guard.ok) return guard.response;

  const range = request.nextUrl.searchParams.get("range") ?? "5y";
  const overlay =
    request.nextUrl.searchParams.get("index") ??
    request.nextUrl.searchParams.get("overlay");
  const payload = await queryValuationMvi(range, overlay);
  return NextResponse.json(
    { data: payload, error: null },
    { headers: guard.headers },
  );
}
