import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, requireSessionUser } from "@/lib/bff/guard";
import { apiBase, internalHeaders } from "@/lib/session-server";

export async function POST(request: NextRequest) {
  const guard = await guardBffRequest(request, { requireAuth: true });
  if (!guard.ok) return guard.response;

  const authRes = await requireSessionUser(request);
  if (!authRes.ok) return authRes.response;

  const body = await request.json().catch(() => null);
  if (!body || typeof body !== "object") {
    return NextResponse.json(
      { error: "请求体必须为 JSON 对象" },
      { status: 400, headers: guard.headers },
    );
  }

  const dealId = request.nextUrl.searchParams.get("deal_id");
  const qs = dealId && /^\d+$/.test(dealId) ? `?deal_id=${dealId}` : "";

  const upstream = await fetch(`${apiBase()}/api/otc/price${qs}`, {
    method: "POST",
    headers: internalHeaders({
      "Content-Type": "application/json",
      Authorization: `Bearer ${authRes.user.token}`,
    }),
    body: JSON.stringify(body),
  });
  const data = await upstream.json().catch(() => ({}));
  return NextResponse.json(data, {
    status: upstream.status,
    headers: guard.headers,
  });
}
