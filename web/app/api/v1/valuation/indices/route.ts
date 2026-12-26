import { NextRequest } from "next/server";
import { queryValuationSnapshot } from "@/lib/bff/queries-valuation";
import { v1OkResponse, withApiV1Auth } from "@/lib/bff/v1-handler";

export async function GET(request: NextRequest) {
  return withApiV1Auth(request, "valuation", async (_gate, headers) => {
    const window = request.nextUrl.searchParams.get("window") ?? "5y";
    const limit = Math.min(600, Math.max(1, Math.trunc(Number(request.nextUrl.searchParams.get("limit") ?? 600) || 600)));
    const offset = Math.max(0, Math.trunc(Number(request.nextUrl.searchParams.get("offset") ?? 0) || 0));

    const snap = await queryValuationSnapshot(window);
    const sliced = snap.indices.slice(offset, offset + limit);
    return {
      response: v1OkResponse(
        sliced,
        {
          rows: sliced.length,
          total: snap.total,
          window: snap.window,
          as_of: snap.as_of,
        },
        headers,
      ),
      rows: sliced.length,
    };
  });
}
