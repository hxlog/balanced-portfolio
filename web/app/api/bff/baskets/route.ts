import { NextRequest, NextResponse } from "next/server";
import { z } from "zod";
import { guardBffRequest, requireSessionUser } from "@/lib/bff/guard";
import { getDefaultRiskFreeRate } from "@/lib/bff/queries-dashboard";
import { apiBase, internalHeaders } from "@/lib/session-server";

const BasketCreateSchema = z.object({
  name: z.string().trim().min(1).max(120),
  description: z.string().max(1000).nullable().optional(),
  method: z.string().trim().min(1).max(60),
  assets: z
    .array(
      z.object({
        symbol: z.string().trim().min(1).max(40),
        source: z.string().trim().min(1).max(60),
      }),
    )
    .min(1)
    .max(50),
  params: z.record(z.string(), z.unknown()).optional(),
});

export async function POST(request: NextRequest) {
  const guard = await guardBffRequest(request, { requireAuth: true });
  if (!guard.ok) return guard.response;

  const authRes = await requireSessionUser(request);
  if (!authRes.ok) return authRes.response;

  const rawBody = await request.json().catch(() => null);
  const parsed = BasketCreateSchema.safeParse(rawBody);
  if (!parsed.success) {
    return NextResponse.json(
      { error: "请求参数不合法", details: parsed.error.flatten() },
      { status: 400, headers: guard.headers },
    );
  }

  const defaultRf = await getDefaultRiskFreeRate();
  const params = {
    ...(parsed.data.params ?? {}),
    risk_free:
      typeof parsed.data.params?.risk_free === "number"
        ? parsed.data.params.risk_free
        : defaultRf,
    rebalance_band:
      typeof parsed.data.params?.rebalance_band === "number"
        ? parsed.data.params.rebalance_band
        : 0.05,
  };

  const upstream = await fetch(`${apiBase()}/api/baskets`, {
    method: "POST",
    headers: internalHeaders({
      "Content-Type": "application/json",
      Authorization: `Bearer ${authRes.user.token}`,
    }),
    body: JSON.stringify({ ...parsed.data, params }),
  });
  const data = await upstream.json().catch(() => ({}));
  return NextResponse.json(data, {
    status: upstream.status,
    headers: guard.headers,
  });
}
