import { NextRequest, NextResponse } from "next/server";
import { withApiV1Auth } from "@/lib/bff/v1-handler";
import { apiBase, internalHeaders } from "@/lib/session-server";

export async function GET(request: NextRequest) {
  return withApiV1Auth(request, "quotes", async (_gate, headers) => {
    const qs = request.nextUrl.search;
    const upstreamHeaders = internalHeaders();
    const auth = request.headers.get("authorization");
    const apiKey = request.headers.get("x-api-key");
    if (auth) upstreamHeaders.Authorization = auth;
    if (apiKey) upstreamHeaders["X-API-Key"] = apiKey;

    const upstream = await fetch(`${apiBase()}/api/v1/market/risk${qs}`, {
      headers: upstreamHeaders,
      signal: AbortSignal.timeout(15_000),
    });

    const contentType = upstream.headers.get("content-type") || "application/json";
    if (contentType.includes("text/csv")) {
      const text = await upstream.text();
      return {
        response: new NextResponse(text, {
          status: upstream.status,
          headers: {
            "Content-Type": contentType,
            "Content-Disposition":
              upstream.headers.get("content-disposition") ||
              'attachment; filename="market_risk.csv"',
            ...headers,
          },
        }),
      };
    }

    const data = await upstream.json().catch(() => ({}));
    return {
      response: NextResponse.json(data, {
        status: upstream.status,
        headers,
      }),
      rows: Array.isArray(data?.data) ? data.data.length : null,
    };
  });
}
