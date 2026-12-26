import { NextRequest } from "next/server";
import { queryValuationDetail } from "@/lib/bff/queries-valuation";
import {
  v1ErrorResponse,
  v1OkResponse,
  withApiV1Auth,
} from "@/lib/bff/v1-handler";

export async function GET(
  request: NextRequest,
  context: { params: Promise<{ code: string }> },
) {
  return withApiV1Auth(request, "valuation", async (_gate, headers) => {
    const { code } = await context.params;
    const metric = request.nextUrl.searchParams.get("metric") ?? "pe_ttm";
    const window = request.nextUrl.searchParams.get("window") ?? "5y";
    const detail = await queryValuationDetail(code, metric, window);
    if (!detail) {
      return {
        response: v1ErrorResponse(404, "index_not_found", `指数 ${code} 不存在`, headers),
      };
    }
    return {
      response: v1OkResponse(
        { series: detail.series, stats: detail.selected_stats },
        { rows: detail.series.length, metric: detail.metric, window: detail.window },
        headers,
      ),
      rows: detail.series.length,
    };
  });
}
