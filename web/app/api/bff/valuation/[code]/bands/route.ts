import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest } from "@/lib/bff/guard";
import { apiBase, internalHeaders } from "@/lib/session-server";

const WINDOWS = new Set(["1y", "3y", "5y", "10y", "all"]);

/** BFF wrapper for the audited, bounded four-metric valuation history endpoint. */
export async function GET(
  request: NextRequest,
  context: { params: Promise<{ code: string }> },
) {
  const guard = await guardBffRequest(request);
  if (!guard.ok) return guard.response;

  const { code } = await context.params;
  if (!code || !/^[A-Za-z0-9._-]{1,32}$/.test(code)) {
    return NextResponse.json(
      { error: "指数代码格式非法" },
      { status: 400, headers: guard.headers },
    );
  }
  const window = request.nextUrl.searchParams.get("window") ?? "5y";
  if (!WINDOWS.has(window)) {
    return NextResponse.json(
      { error: "window 仅支持 1y/3y/5y/10y/all" },
      { status: 400, headers: guard.headers },
    );
  }

  try {
    const upstream = await fetch(
      `${apiBase()}/api/valuation/${encodeURIComponent(code)}/bands?window=${window}`,
      {
        headers: internalHeaders(),
        cache: "no-store",
        signal: AbortSignal.timeout(10_000),
      },
    );
    const body = await upstream.text();
    return new NextResponse(body, {
      status: upstream.status,
      headers: {
        "Content-Type": upstream.headers.get("content-type") ?? "application/json",
        "Cache-Control": "no-store",
        ...guard.headers,
      },
    });
  } catch {
    return NextResponse.json(
      { error: "估值历史暂时不可用" },
      { status: 502, headers: guard.headers },
    );
  }
}
