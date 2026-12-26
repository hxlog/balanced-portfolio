import { NextRequest, NextResponse } from "next/server";
import { z } from "zod";
import { guardBffRequest, requireSessionUser } from "@/lib/bff/guard";
import { apiBase, internalHeaders } from "@/lib/session-server";

const BasketPatchSchema = z.object({
  name: z.string().trim().min(1).max(120).optional(),
  description: z.string().max(1000).nullable().optional(),
  method: z.string().trim().min(1).max(60).optional(),
  assets: z
    .array(
      z.object({
        symbol: z.string().trim().min(1).max(40),
        source: z.string().trim().min(1).max(60),
      }),
    )
    .min(1)
    .max(50)
    .optional(),
  params: z.record(z.string(), z.unknown()).optional(),
  latest_result: z.record(z.string(), z.unknown()).nullable().optional(),
});

export async function PATCH(
  request: NextRequest,
  context: { params: Promise<{ id: string }> },
) {
  const guard = await guardBffRequest(request, { requireAuth: true });
  if (!guard.ok) return guard.response;

  const authRes = await requireSessionUser(request);
  if (!authRes.ok) return authRes.response;

  const { id } = await context.params;
  if (!/^\d+$/.test(id)) {
    return NextResponse.json(
      { error: "无效的篮子 ID" },
      { status: 400, headers: guard.headers },
    );
  }

  const rawBody = await request.json().catch(() => null);
  const parsed = BasketPatchSchema.safeParse(rawBody);
  if (!parsed.success) {
    return NextResponse.json(
      { error: "请求参数不合法", details: parsed.error.flatten() },
      { status: 400, headers: guard.headers },
    );
  }

  const upstream = await fetch(`${apiBase()}/api/baskets/${id}`, {
    method: "PATCH",
    headers: internalHeaders({
      "Content-Type": "application/json",
      Authorization: `Bearer ${authRes.user.token}`,
    }),
    body: JSON.stringify(parsed.data),
  });
  const data = await upstream.json().catch(() => ({}));
  return NextResponse.json(data, {
    status: upstream.status,
    headers: guard.headers,
  });
}
