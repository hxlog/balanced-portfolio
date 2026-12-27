import { NextRequest, NextResponse } from "next/server";
import { handleProxiedV1 } from "@/lib/bff/v1-proxy";

/** GET /api/v1/market/fx — 汇率（人民币腿 + 交叉汇率），转发内网 FastAPI。 */
export async function GET(request: NextRequest): Promise<NextResponse> {
  return handleProxiedV1(request, "quotes", "/api/v1/market/fx");
}
