import { NextRequest, NextResponse } from "next/server";
import {
  BFF_SIG_COOKIE,
  BFF_SIG_TTL_SEC,
  signBffCookie,
  verifyBffCookie,
} from "@/lib/bff/crypto-sig";
import {
  guardBffRequest,
  isSuspiciousScraperUA,
  validateSameOrigin,
} from "@/lib/bff/guard";
import {
  buildFastApiUrl,
  decideProxyRoute,
  isSafePathname,
  isSafeSearch,
  requiresSameOriginMutation,
  resolveTrustedApiBase,
  sanitizeForwardHeaders,
} from "@/lib/proxy-routing";

type ForwardResult =
  | { ok: true; response: NextResponse }
  | { ok: false; response: NextResponse };

function forwardToFastApi(request: NextRequest): ForwardResult {
  const base = resolveTrustedApiBase();
  if (!base) {
    return {
      ok: false,
      response: NextResponse.json(
        { error: "上游服务配置无效" },
        { status: 502 },
      ),
    };
  }

  const destination = buildFastApiUrl(
    base,
    request.nextUrl.pathname,
    request.nextUrl.search,
  );
  if (!destination) {
    return {
      ok: false,
      response: NextResponse.json({ error: "请求无效" }, { status: 400 }),
    };
  }

  const headers = sanitizeForwardHeaders(request.headers, {
    internalSecret: process.env.BP_INTERNAL_SECRET,
  });
  return {
    ok: true,
    response: NextResponse.rewrite(destination, { request: { headers } }),
  };
}

export async function proxy(request: NextRequest) {
  const { pathname } = request.nextUrl;
  const method = request.method.toUpperCase();

  if (!isSafePathname(pathname) || !isSafeSearch(request.nextUrl.search)) {
    return NextResponse.json({ error: "Bad Request" }, { status: 400 });
  }

  const decision = decideProxyRoute({
    method,
    pathname,
    headers: request.headers,
  });

  if (decision.kind === "deny") {
    return NextResponse.json(
      { error: decision.error },
      decision.allow
        ? { status: decision.status, headers: { Allow: decision.allow.join(", ") } }
        : { status: decision.status },
    );
  }

  if (decision.kind === "well-known") {
    const rewriteUrl = request.nextUrl.clone();
    rewriteUrl.pathname = decision.target;
    return NextResponse.rewrite(rewriteUrl);
  }

  if (decision.kind === "mcp-api") {
    const rewriteUrl = request.nextUrl.clone();
    rewriteUrl.pathname = "/api/mcp";
    return NextResponse.rewrite(rewriteUrl);
  }

  if (decision.kind === "next-owned") {
    if (pathname === "/api/bff" || pathname.startsWith("/api/bff/")) {
      if (
        process.env.NODE_ENV === "production" &&
        isSuspiciousScraperUA(request.headers.get("user-agent"))
      ) {
        return NextResponse.json(
          { error: "Forbidden: automated scraping blocked" },
          { status: 403 },
        );
      }
    }
    if (requiresSameOriginMutation(method, pathname)) {
      const check = validateSameOrigin(request);
      if (!check.ok) {
        return NextResponse.json(
          { error: check.reason || "同源校验失败" },
          { status: 403 },
        );
      }
    }
    return NextResponse.next();
  }

  if (decision.kind === "fastapi") {
    if (decision.public) {
      return forwardToFastApi(request).response;
    }

    if (requiresSameOriginMutation(method, pathname)) {
      const check = validateSameOrigin(request);
      if (!check.ok) {
        return NextResponse.json(
          { error: check.reason || "同源校验失败" },
          { status: 403 },
        );
      }
    }

    const guard = await guardBffRequest(request);
    if (!guard.ok) return guard.response;

    const forwarded = forwardToFastApi(request);
    if (!forwarded.ok) return forwarded.response;
    for (const [key, value] of Object.entries(guard.headers)) {
      forwarded.response.headers.set(key, value);
    }
    return forwarded.response;
  }

  const response = NextResponse.next();

  if (isBrowserPageNavigation(request)) {
    const existing = request.cookies.get(BFF_SIG_COOKIE)?.value;
    // 签名密钥缺失/配置异常时：页面导航不应 500，跳过签发（后续 BFF 请求由 guard 返回干净 403）。
    try {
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
    } catch (error) {
      console.error("[proxy] bp_bff_sig signing unavailable:", error);
    }
  }

  return response;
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

export const config = {
  matcher: [
    "/((?!_next/static|_next/image|favicon.ico|icon|opengraph-image).*)",
  ],
};
