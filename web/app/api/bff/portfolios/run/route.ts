import { NextRequest, NextResponse } from "next/server";
import { z } from "zod";
import { guardBffRequest, requireSessionUser } from "@/lib/bff/guard";
import { getDefaultRiskFreeRate } from "@/lib/bff/queries-dashboard";
import { apiBase, internalHeaders } from "@/lib/session-server";

const RunPortfolioSchema = z.object({
  portfolio_id: z.number().int().positive().optional(),
  payload: z.record(z.string(), z.unknown()).optional(),
});

export async function POST(request: NextRequest) {
  const guard = await guardBffRequest(request, { requireAuth: true });
  if (!guard.ok) return guard.response;

  const authRes = await requireSessionUser(request);
  if (!authRes.ok) return authRes.response;

  const rawBody = await request.json().catch(() => null);
  const parsed = RunPortfolioSchema.safeParse(rawBody);
  if (!parsed.success) {
    return NextResponse.json(
      { error: "请求参数不合法" },
      { status: 400, headers: guard.headers },
    );
  }

  if (parsed.data.portfolio_id) {
    const upstream = await fetch(
      `${apiBase()}/api/portfolios/${parsed.data.portfolio_id}/recompute`,
      {
        method: "POST",
        headers: internalHeaders({
          Authorization: `Bearer ${authRes.user.token}`,
        }),
      },
    );
    const data = await upstream.json().catch(() => ({}));
    return NextResponse.json(data, {
      status: upstream.status,
      headers: guard.headers,
    });
  }

  if (parsed.data.payload) {
    const defaultRf = await getDefaultRiskFreeRate();
    const payload = {
      ...parsed.data.payload,
      risk_free_rate:
        typeof parsed.data.payload.risk_free_rate === "number"
          ? parsed.data.payload.risk_free_rate
          : defaultRf,
      rebalance_band:
        typeof parsed.data.payload.rebalance_band === "number"
          ? parsed.data.payload.rebalance_band
          : 0.05,
    };
    const upstream = await fetch(`${apiBase()}/api/portfolios`, {
      method: "POST",
      headers: internalHeaders({
        "Content-Type": "application/json",
        Authorization: `Bearer ${authRes.user.token}`,
      }),
      body: JSON.stringify(payload),
    });
    const data = await upstream.json().catch(() => ({}));
    return NextResponse.json(data, {
      status: upstream.status,
      headers: guard.headers,
    });
  }

  return NextResponse.json(
    { error: "请提供 portfolio_id 或组合定义 payload" },
    { status: 400, headers: guard.headers },
  );
}
