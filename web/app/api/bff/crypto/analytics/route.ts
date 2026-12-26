import { NextRequest, NextResponse } from "next/server";
import { clampLimit, guardBffRequest } from "@/lib/bff/guard";
import { queryCryptoAnalytics } from "@/lib/bff/queries-market";

export async function GET(request: NextRequest) {
  const guard = await guardBffRequest(request);
  if (!guard.ok) return guard.response;

  const rawDays = request.nextUrl.searchParams.get("days");
  const days = rawDays ? clampLimit(rawDays, 365, 730) : 365;
  const payload = await queryCryptoAnalytics(days);
  return NextResponse.json(
    { data: payload, error: null },
    { headers: guard.headers },
  );
}
