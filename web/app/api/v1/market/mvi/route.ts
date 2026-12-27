import { NextRequest } from "next/server";
import { queryValuationMvi } from "@/lib/bff/queries-valuation";
import { v1OkResponse, withApiV1Auth } from "@/lib/bff/v1-handler";

export async function GET(request: NextRequest) {
  return withApiV1Auth(request, "valuation", async (_gate, headers) => {
    const range = request.nextUrl.searchParams.get("range") ?? "5y";
    const mvi = await queryValuationMvi(range, null);
    return {
      response: v1OkResponse(
        { latest: mvi.latest, history: mvi.history, validation: mvi.validation },
        { rows: mvi.history.length, range: mvi.range, as_of: mvi.as_of },
        headers,
      ),
      rows: mvi.history.length,
    };
  });
}
