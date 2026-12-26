import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, resolveSessionUser } from "@/lib/bff/guard";
import { queryDashboardSummary } from "@/lib/bff/queries-dashboard";

export async function GET(request: NextRequest) {
  const guard = await guardBffRequest(request);
  if (!guard.ok) return guard.response;

  const user = await resolveSessionUser(request);
  const payload = await queryDashboardSummary(
    user?.userId ?? null,
    user?.isSuperAdmin ?? false,
  );
  return NextResponse.json(
    { data: payload, error: null },
    { headers: guard.headers },
  );
}
