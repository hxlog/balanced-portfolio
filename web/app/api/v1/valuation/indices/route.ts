import { NextRequest } from "next/server";
import { queryValuationSnapshot } from "@/lib/bff/queries-valuation";
import {
  parseV1Limit,
  v1ErrorResponse,
  v1OkResponse,
  withApiV1Auth,
} from "@/lib/bff/v1-handler";

const VALID_WINDOWS = new Set(["1y", "3y", "5y", "10y", "all"]);

export async function GET(request: NextRequest) {
  return withApiV1Auth(request, "valuation", async (_gate, headers) => {
    const sp = request.nextUrl.searchParams;
    const windowRaw = sp.get("window")?.trim() || "5y";
    if (!VALID_WINDOWS.has(windowRaw)) {
      return {
        response: v1ErrorResponse(
          400,
          "invalid_parameter",
          "window 仅支持 1y / 3y / 5y / 10y / all",
          headers,
          { field: "window", invalid: [windowRaw], allowed: [...VALID_WINDOWS] },
        ),
      };
    }
    const limitParsed = parseV1Limit(sp.get("limit"));
    if (!limitParsed.ok) {
      return {
        response: v1ErrorResponse(422, limitParsed.code, limitParsed.message, headers),
      };
    }
    const rawOffset = sp.get("offset");
    let offset = 0;
    if (rawOffset !== null && rawOffset.trim() !== "") {
      const text = rawOffset.trim();
      if (!/^\d+$/.test(text)) {
        return {
          response: v1ErrorResponse(422, "validation_error", "offset 必须为非负整数", headers),
        };
      }
      offset = Number(text);
      if (!Number.isSafeInteger(offset)) {
        return {
          response: v1ErrorResponse(422, "validation_error", "offset 超出范围", headers),
        };
      }
    }

    const snap = await queryValuationSnapshot(windowRaw);
    const sliced = snap.indices.slice(offset, offset + limitParsed.limit);
    return {
      response: v1OkResponse(
        sliced,
        {
          rows: sliced.length,
          total: snap.total,
          window: snap.window,
          limit: limitParsed.limit,
          offset,
          as_of: snap.as_of,
        },
        headers,
      ),
      rows: sliced.length,
    };
  });
}
