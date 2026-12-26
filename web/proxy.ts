import { NextRequest, NextResponse } from "next/server";
import {
  BFF_SIG_COOKIE,
  BFF_SIG_TTL_SEC,
  signBffCookie,
  verifyBffCookie,
} from "@/lib/bff/crypto-sig";
import { isSuspiciousScraperUA } from "@/lib/bff/guard";

function isMcpProtocolRequest(request: NextRequest): boolean {
  const method = request.method.toUpperCase();
  if (method !== "GET" && method !== "HEAD") return true;
  if (request.headers.has("mcp-protocol-version")) return true;
  if (request.headers.get("authorization")?.toLowerCase().startsWith("bearer ")) {
    return true;
  }
  const accept = (request.headers.get("accept") || "").toLowerCase();
  const wantsJsonOrSse =
    accept.includes("application/json") || accept.includes("text/event-stream");
  const wantsHtml = accept.includes("text/html");
  return wantsJsonOrSse && !wantsHtml;
}

function isBrowserPageNavigation(request: NextRequest): boolean {
  const { pathname } = request.nextUrl;
  if (pathname.startsWith("/api/")) return false;
  const method = request.method.toUpperCase();
  if (method !== "GET" && method !== "HEAD") return false;
  const accept = (request.headers.get("accept") || "").toLowerCase();
  const isRsc =
    request.headers.has("rsc") ||
    request.headers.has("next-router-state-tree") ||
    request.headers.has("next-router-prefetch");
  return accept.includes("text/html") || isRsc || accept === "*/*";
}

export async function proxy(request: NextRequest) {
  const { pathname } = request.nextUrl;

  // 1) /mcp 路由分流：MCP 客户端请求（POST / Accept JSON/SSE / Bearer）重写到 /api/mcp；
  //    浏览器 GET /mcp 则渲染 web/app/mcp/page.tsx（避免 Next 16 route.ts + page.tsx 冲突）。
  if (pathname === "/mcp" && isMcpProtocolRequest(request)) {
    const rewriteUrl = request.nextUrl.clone();
    rewriteUrl.pathname = "/api/mcp";
    return NextResponse.rewrite(rewriteUrl);
  }

  // 2) 拦截明显自动化爬虫直连 /api/bff/*
  if (pathname.startsWith("/api/bff/")) {
    const ua = request.headers.get("user-agent");
    if (process.env.NODE_ENV === "production" && isSuspiciousScraperUA(ua)) {
      return NextResponse.json(
        { error: "Forbidden: automated scraping blocked" },
        { status: 403 },
      );
    }
  }

  const response = NextResponse.next();

  // 3) 浏览器页面访问时签发/续期 HttpOnly HMAC-SHA256 BFF 签名 Cookie（绝不在 SSR layout 中写 Cookie）
  if (isBrowserPageNavigation(request)) {
    const existing = request.cookies.get(BFF_SIG_COOKIE)?.value;
    const verified = await verifyBffCookie(existing);
    if (!verified.valid || verified.needsRefresh) {
      const signed = await signBffCookie();
      response.cookies.set(BFF_SIG_COOKIE, signed, {
        httpOnly: true,
        sameSite: "lax",
        secure: process.env.NODE_ENV === "production",
        path: "/",
        maxAge: BFF_SIG_TTL_SEC,
      });
    }
  }

  return response;
}

export const config = {
  matcher: [
    "/((?!_next/static|_next/image|favicon.ico|icon|opengraph-image).*)",
  ],
};
