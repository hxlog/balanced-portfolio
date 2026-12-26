import { NextRequest, NextResponse } from "next/server";
import { z } from "zod";
import { guardBffRequest, requireSuperAdminUser } from "@/lib/bff/guard";
import {
  getDefaultRiskFreeRate,
  upsertAdminSetting,
} from "@/lib/bff/queries-dashboard";

const UpdateSettingsSchema = z.object({
  default_risk_free_rate: z.number().min(0).max(0.1),
});

export async function GET(request: NextRequest) {
  const guard = await guardBffRequest(request, { requireAuth: true });
  if (!guard.ok) return guard.response;

  const admin = await requireSuperAdminUser(request);
  if (!admin.ok) return admin.response;

  const rate = await getDefaultRiskFreeRate();
  return NextResponse.json(
    { data: { default_risk_free_rate: rate }, error: null },
    { headers: guard.headers },
  );
}

export async function PUT(request: NextRequest) {
  const guard = await guardBffRequest(request, { requireAuth: true });
  if (!guard.ok) return guard.response;

  const admin = await requireSuperAdminUser(request);
  if (!admin.ok) return admin.response;

  const rawBody = await request.json().catch(() => null);
  const parsed = UpdateSettingsSchema.safeParse(rawBody);
  if (!parsed.success) {
    return NextResponse.json(
      { error: "无风险利率须在 0% ~ 10%（0 ~ 0.1）之间" },
      { status: 400, headers: guard.headers },
    );
  }

  const rate = Number(parsed.data.default_risk_free_rate.toFixed(6));
  await upsertAdminSetting({
    key: "default_risk_free_rate",
    value: { rate },
    description: "默认无风险利率（年化，如 0.015 = 1.5%）",
    updatedBy: admin.user.userId,
  });

  return NextResponse.json(
    { data: { default_risk_free_rate: rate }, error: null },
    { headers: guard.headers },
  );
}
