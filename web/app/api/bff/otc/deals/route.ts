import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, resolveSessionUser } from "@/lib/bff/guard";
import { queryOtcDeals } from "@/lib/bff/queries-market";

export async function GET(request: NextRequest) {
  const guard = await guardBffRequest(request);
  if (!guard.ok) return guard.response;

  const user = await resolveSessionUser(request);
  const deals = await queryOtcDeals(
    user?.userId ?? null,
    user?.isSuperAdmin ?? false,
  );
  return NextResponse.json(
    { data: { deals }, error: null },
    { headers: guard.headers },
  );
}
