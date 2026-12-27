import { NextRequest, NextResponse } from "next/server";
import { clampLimit, guardBffRequest } from "@/lib/bff/guard";
import { queryCryptoIc } from "@/lib/bff/queries-market";

/** GET /api/bff/crypto/ic — 已发布加密因子 IC（只读 bp_crypto_ic_published；未发布返回空）。 */
export async function GET(request: NextRequest) {
  const guard = await guardBffRequest(request);
  if (!guard.ok) return guard.response;

  const rawDays = request.nextUrl.searchParams.get("days");
  const days = rawDays ? clampLimit(rawDays, 365, 730) : 365;
  const payload = await queryCryptoIc(days);
  return NextResponse.json(
    { data: payload, error: null },
    { headers: guard.headers },
  );
}
