import { NextRequest } from "next/server";
import { queryValuationMvi } from "@/lib/bff/queries-valuation";
import {
  v1ErrorResponse,
  v1OkResponse,
  withApiV1Auth,
} from "@/lib/bff/v1-handler";

const ALLOWED_INDEX = new Set(["000300", "000510", "000016", "000985"]);

export async function GET(request: NextRequest) {
  return withApiV1Auth(request, "valuation", async (_gate, headers) => {
    const index = (request.nextUrl.searchParams.get("index") ?? "000300").trim();
    if (!ALLOWED_INDEX.has(index)) {
      return {
        response: v1ErrorResponse(404, "index_not_supported", "不支持的叠加指数", headers),
      };
    }
    const range = request.nextUrl.searchParams.get("range") ?? "5y";
    const mvi = await queryValuationMvi(range, index);
    return {
      response: v1OkResponse(
        {
          index_code: index,
          series: mvi.overlay?.series ?? [],
          mvi: mvi.history,
          range: mvi.range,
        },
        {
          rows: mvi.overlay?.series.length ?? 0,
          range: mvi.range,
          as_of: mvi.as_of,
        },
        headers,
      ),
      rows: mvi.overlay?.series.length ?? 0,
    };
  });
}
