import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest } from "@/lib/bff/guard";
import { queryDataHealthSummary } from "@/lib/bff/queries-ops";

export async function GET(request: NextRequest) {
  const guard = await guardBffRequest(request);
  if (!guard.ok) return guard.response;

  const payload = await queryDataHealthSummary();
  return NextResponse.json(
    { data: payload, error: null },
    { headers: guard.headers },
  );
}
