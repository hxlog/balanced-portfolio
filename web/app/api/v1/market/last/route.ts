import { NextRequest, NextResponse } from "next/server";
import { handleProxiedV1 } from "@/lib/bff/v1-proxy";

/** GET /api/v1/market/last — 最新已确认收盘价（A股/港股/ETF/指数，DB-only），转发内网 FastAPI。 */
export async function GET(request: NextRequest): Promise<NextResponse> {
  return handleProxiedV1(request, "quotes", "/api/v1/market/last");
}
