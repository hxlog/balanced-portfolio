import { NextRequest } from "next/server";
import { queryValuationDetail } from "@/lib/bff/queries-valuation";
import {
  v1ErrorResponse,
  v1OkResponse,
  withApiV1Auth,
} from "@/lib/bff/v1-handler";

export async function GET(request: NextRequest) {
  return withApiV1Auth(request, "valuation", async (_gate, headers) => {
    const code = request.nextUrl.searchParams.get("code")?.trim();
    if (!code) {
      return {
        response: v1ErrorResponse(400, "missing_parameter", "code 为必填参数", headers),
      };
    }
    const detail = await queryValuationDetail(code, "pe_ttm", "5y");
    if (!detail) {
      return {
        response: v1ErrorResponse(404, "index_not_found", `指数 ${code} 不存在`, headers),
      };
    }
    return {
      response: v1OkResponse(detail, { rows: 1 }, headers),
      rows: 1,
    };
  });
}
