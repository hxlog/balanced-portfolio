import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest } from "@/lib/bff/guard";
import {
  DEFAULT_REBALANCE_BAND,
  getDefaultRiskFreeRate,
} from "@/lib/bff/queries-dashboard";

/**
 * GET /api/bff/settings — 公开（匿名可读）的默认回测参数，供 /builder 表单初始化：
 * - default_risk_free_rate: bp_admin_settings 中的默认无风险利率（小数口径，缺省 0.015）
 * - default_rebalance_band: 默认再平衡偏离带（小数口径，固定 0.05）
 *
 * 只暴露这两个默认值，不含任何管理员/账户信息；修改仍只走超管 /api/bff/admin/settings。
 */
export async function GET(request: NextRequest) {
  const guard = await guardBffRequest(request);
  if (!guard.ok) return guard.response;

  const rate = await getDefaultRiskFreeRate();
  return NextResponse.json(
    {
      data: {
        default_risk_free_rate: rate,
        default_rebalance_band: DEFAULT_REBALANCE_BAND,
      },
      error: null,
    },
    { headers: guard.headers },
  );
}
