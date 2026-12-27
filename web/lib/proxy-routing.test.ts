import { describe, expect, it } from "vitest";
import {
  buildFastApiUrl,
  decideProxyRoute,
  evaluateFastApiAccess,
  isNextOwnedApi,
  isSafePathname,
  isSafeSearch,
  requiresSameOriginMutation,
  resolveTrustedApiBase,
  sanitizeForwardHeaders,
  wellKnownRewritePath,
} from "./proxy-routing";

function route(
  method: string,
  pathname: string,
  headers: Record<string, string> = {},
) {
  return decideProxyRoute({
    method,
    pathname,
    headers: new Headers(headers),
  });
}

describe("well-known metadata rewrites", () => {
  it("maps OAuth metadata paths to Next handlers", () => {
    expect(wellKnownRewritePath("/.well-known/oauth-protected-resource/mcp")).toBe(
      "/well-known/mcp-resource",
    );
    expect(wellKnownRewritePath("/.well-known/oauth-protected-resource")).toBe(
      "/well-known/mcp-resource",
    );
    expect(wellKnownRewritePath("/.well-known/oauth-authorization-server")).toBe(
      "/well-known/auth-server",
    );
    expect(route("GET", "/.well-known/oauth-authorization-server")).toEqual({
      kind: "well-known",
      target: "/well-known/auth-server",
    });
  });

  it("rejects non-read methods on metadata paths", () => {
    expect(route("POST", "/.well-known/oauth-protected-resource")).toMatchObject({
      kind: "deny",
      status: 405,
    });
  });
});

describe("MCP routing", () => {
  it("rewrites protocol requests to the API route", () => {
    expect(route("POST", "/mcp")).toEqual({ kind: "mcp-api" });
    expect(route("DELETE", "/mcp")).toEqual({ kind: "mcp-api" });
    expect(route("GET", "/mcp", { accept: "text/event-stream" })).toEqual({
      kind: "mcp-api",
    });
    expect(route("GET", "/mcp", { accept: "application/json, text/plain" })).toEqual({
      kind: "mcp-api",
    });
    expect(route("GET", "/mcp", { authorization: "Bearer token" })).toEqual({
      kind: "mcp-api",
    });
    expect(route("GET", "/mcp", { "mcp-protocol-version": "2025-06-18" })).toEqual({
      kind: "mcp-api",
    });
  });

  it("keeps HTML portal navigation on the Next page", () => {
    expect(route("GET", "/mcp", { accept: "text/html,application/xhtml+xml" })).toEqual({
      kind: "next",
    });
    expect(route("GET", "/mcp", { accept: "*/*" })).toEqual({ kind: "next" });
    expect(
      route("GET", "/mcp", { accept: "application/json, text/html" }),
    ).toEqual({ kind: "next" });
  });

  it("passes direct /api/mcp requests to the Next handler", () => {
    expect(route("GET", "/api/mcp")).toEqual({ kind: "next-owned" });
    expect(route("POST", "/api/mcp")).toEqual({ kind: "next-owned" });
  });
});

describe("Next-owned routes and v1 protection", () => {
  it("retains OAuth, GitHub, BFF, session, MCP, revalidate and v1 gateway routes", () => {
    for (const pathname of [
      "/api/session",
      "/api/session/refresh",
      "/api/bff/dashboard",
      "/api/auth/github/login",
      "/api/auth/github/callback",
      "/api/revalidate",
      "/api/v1/market/mvi",
      "/api/v1/market/data-health",
      "/api/v1/valuation/indices",
      "/api/v1/valuation/000300/history",
      "/api/v1/market/last",
      "/api/v1/market/history",
      "/api/v1/market/fx",
      "/api/v1/fund/nav",
    ]) {
      expect(route("GET", pathname)).toEqual({ kind: "next-owned" });
    }
    expect(isNextOwnedApi("/api/v1/valuation/000300/history")).toBe(true);
  });

  it("does not allow unknown v1 paths to bypass through the legacy proxy", () => {
    expect(route("GET", "/api/v1/unknown")).toMatchObject({ kind: "deny", status: 404 });
    expect(route("POST", "/api/v1/unknown")).toMatchObject({ kind: "deny", status: 404 });
    expect(route("GET", "/api/v1/valuation/indices/export")).toMatchObject({
      kind: "deny",
      status: 404,
    });
    expect(isNextOwnedApi("/api/v1/unknown")).toBe(false);
  });
});

describe("explicit FastAPI allowlist", () => {
  it("allows dynamic owned portfolios, demo, OTP, OTC, admin assets and roles", () => {
    const allowed: Array<[string, string]> = [
      ["GET", "/api/portfolios/123"],
      ["GET", "/api/portfolios/123/result"],
      ["PUT", "/api/portfolios/123"],
      ["DELETE", "/api/portfolios/123"],
      ["PATCH", "/api/portfolios/123/meta"],
      ["PATCH", "/api/portfolios/123/demo"],
      ["POST", "/api/portfolios/123/recompute"],
      ["POST", "/api/portfolios/123/copy"],
      ["PATCH", "/api/portfolios/order"],
      ["GET", "/api/portfolios/demo"],
      ["GET", "/api/auth/me"],
      ["POST", "/api/auth/change-password"],
      ["POST", "/api/auth/2fa/setup"],
      ["POST", "/api/auth/2fa/verify"],
      ["POST", "/api/auth/2fa/disable"],
      ["GET", "/api/otc/deals/42"],
      ["PUT", "/api/otc/deals/42"],
      ["DELETE", "/api/otc/deals/42"],
      ["PATCH", "/api/otc/deals/42/example"],
      ["POST", "/api/otc/deals/42/reprice"],
      ["PATCH", "/api/otc/deals/order"],
      ["POST", "/api/otc/price"],
      ["POST", "/api/otc/observation-dates"],
      ["GET", "/api/otc/tasks/task-1"],
      ["GET", "/api/quotes/latest"],
      ["GET", "/api/admin/users"],
      ["POST", "/api/admin/users"],
      ["PATCH", "/api/admin/users/user%40example.com"],
      ["DELETE", "/api/admin/users/user%40example.com"],
      ["GET", "/api/admin/data-sources"],
      ["GET", "/api/admin/assets"],
      ["POST", "/api/admin/assets"],
      ["GET", "/api/admin/assets/portfolio-refs"],
      ["POST", "/api/admin/assets/refresh-status"],
      ["POST", "/api/admin/assets/sync-all"],
      ["PATCH", "/api/admin/assets/eastmoney/000300"],
      ["DELETE", "/api/admin/assets/eastmoney/000300"],
      ["POST", "/api/admin/assets/eastmoney/000300/probe"],
      ["POST", "/api/admin/assets/eastmoney/000300/sync"],
      ["PATCH", "/api/admin/assets/eastmoney/000300/selectable"],
      ["POST", "/api/admin/portfolios/enqueue-ready"],
      ["POST", "/api/admin/portfolios/recompute-all"],
      ["GET", "/api/admin/data-health/overview"],
      ["POST", "/api/admin/data-health/replay"],
      ["GET", "/api/data-health/summary"],
      ["GET", "/api/baskets"],
      ["POST", "/api/baskets"],
      ["PATCH", "/api/baskets/9"],
      ["POST", "/api/baskets/9/copy"],
      ["POST", "/api/baskets/9/recompute"],
      ["POST", "/api/basket/optimize"],
      ["GET", "/api/stocks/search"],
      ["GET", "/api/valuation/overview"],
      ["GET", "/api/valuation/000300/history"],
    ];
    for (const [method, pathname] of allowed) {
      expect(route(method, pathname)).toEqual({ kind: "fastapi", public: false });
    }
  });

  it("marks only health as public", () => {
    expect(route("GET", "/api/health")).toEqual({ kind: "fastapi", public: true });
    expect(route("GET", "/api/assets")).toEqual({ kind: "fastapi", public: false });
  });

  it("enforces exact HTTP methods", () => {
    expect(route("POST", "/api/health")).toMatchObject({ kind: "deny", status: 405 });
    expect(route("POST", "/api/portfolios/demo")).toMatchObject({
      kind: "deny",
      status: 405,
    });
    expect(route("PUT", "/api/admin/assets/foo/bar")).toMatchObject({
      kind: "deny",
      status: 405,
    });
    expect(route("GET", "/api/otc/deals/order")).toMatchObject({
      kind: "deny",
      status: 405,
    });
    expect(evaluateFastApiAccess("GET", "/api/nope")).toEqual({ ok: false, status: 404 });
    expect(evaluateFastApiAccess("POST", "/api/health")).toMatchObject({
      ok: false,
      status: 405,
    });
  });
});

describe("blocked docs, dumps, unknown paths and malformed URLs", () => {
  it("blocks docs, unknown legacy APIs and non-frontend endpoints", () => {
    for (const pathname of [
      "/api/docs",
      "/api/redoc",
      "/api/openapi.json",
      "/api/unknown",
      "/api/auth/login",
      "/api/auth/refresh",
    ]) {
      expect(route("GET", pathname)).toMatchObject({ kind: "deny", status: 404 });
    }
  });

  it("routes super-admin API token management (docs/API.md §1) through the guarded FastAPI path", () => {
    expect(route("GET", "/api/admin/api-tokens")).toMatchObject({ kind: "fastapi", public: false });
    expect(route("POST", "/api/admin/api-tokens")).toMatchObject({ kind: "fastapi", public: false });
    expect(route("DELETE", "/api/admin/api-tokens/8f14e45f-ceea-467f-a1b2-1234567890ab")).toMatchObject({
      kind: "fastapi",
      public: false,
    });
    expect(route("GET", "/api/admin/api-tokens/8f14e45f-ceea-467f-a1b2-1234567890ab")).toMatchObject({
      kind: "deny",
      status: 405,
    });
    expect(route("POST", "/api/admin/api-tokens/8f14e45f-ceea-467f-a1b2-1234567890ab")).toMatchObject({
      kind: "deny",
      status: 405,
    });
  });

  it("blocks traversal and malformed paths", () => {
    for (const pathname of [
      "/api/portfolios/../admin",
      "/api/portfolios/%2e%2e/admin",
      "/api//portfolios",
      "/api/admin/assets/a%2fb/c",
      "/api/portfolios/%E0%A4%A",
      "/api/%2e%2e/%2e%2e/etc/passwd",
    ]) {
      expect(isSafePathname(pathname)).toBe(false);
      expect(route("GET", pathname)).toMatchObject({ kind: "deny", status: 400 });
    }
    expect(isSafePathname("/api/portfolios/123")).toBe(true);
    expect(isSafePathname("/api/admin/users/user%40example.com")).toBe(true);
  });

  it("validates query strings", () => {
    expect(isSafeSearch("")).toBe(true);
    expect(isSafeSearch("?a=1&b=%40")).toBe(true);
    expect(isSafeSearch("a=1")).toBe(false);
    expect(isSafeSearch("?a=%0d%0a")).toBe(false);
    expect(isSafeSearch("?a=%ZZ")).toBe(false);
    expect(isSafeSearch(`?a=${"x".repeat(5000)}`)).toBe(false);
  });
});

describe("trusted loopback FastAPI base", () => {
  it("accepts loopback http origins only", () => {
    expect(resolveTrustedApiBase("")).toBe("http://127.0.0.1:8000");
    expect(resolveTrustedApiBase("http://127.0.0.1:8000")).toBe(
      "http://127.0.0.1:8000",
    );
    expect(resolveTrustedApiBase("http://localhost:8000/")).toBe(
      "http://localhost:8000",
    );
    expect(resolveTrustedApiBase("http://[::1]:8000")).toBe("http://[::1]:8000");
  });

  it("rejects non-loopback, non-http, credentialed or pathful bases", () => {
    for (const raw of [
      "https://127.0.0.1:8000",
      "http://10.0.0.5:8000",
      "http://127.0.0.1.evil.com:8000",
      "http://user:pass@127.0.0.1:8000",
      "http://127.0.0.1:8000/api",
      "http://127.0.0.1:8000?x=1",
      "not a url",
    ]) {
      expect(resolveTrustedApiBase(raw)).toBeNull();
    }
  });

  it("builds destinations only under the trusted origin", () => {
    expect(
      buildFastApiUrl("http://127.0.0.1:8000", "/api/portfolios/1", "?x=1")?.href,
    ).toBe("http://127.0.0.1:8000/api/portfolios/1?x=1");
    expect(
      buildFastApiUrl("http://127.0.0.1:8000", "//evil.com/x", ""),
    ).toBeNull();
    expect(
      buildFastApiUrl("https://127.0.0.1:8000", "/api/health", ""),
    ).toBeNull();
  });
});

describe("forwarded header sanitization", () => {
  it("strips spoofable headers, keeps bearer auth and injects server secret", () => {
    const out = sanitizeForwardHeaders(
      new Headers({
        authorization: "Bearer user-token",
        cookie: "bp_session=abc",
        "content-type": "application/json",
        "x-internal-secret": "spoofed",
        "x-internal-token": "spoofed",
        "x-forwarded-for": "1.2.3.4",
        "x-forwarded-host": "evil.test",
        "x-real-ip": "1.2.3.4",
        forwarded: "for=1.2.3.4",
        "x-user-id": "999",
        "x-admin": "1",
        "x-api-token": "leak",
        "x-middleware-rewrite": "/admin",
      }),
      { internalSecret: "real-secret" },
    );

    expect(out.get("authorization")).toBe("Bearer user-token");
    expect(out.get("cookie")).toBe("bp_session=abc");
    expect(out.get("content-type")).toBe("application/json");
    expect(out.get("x-internal-secret")).toBe("real-secret");

    for (const name of [
      "x-internal-token",
      "x-forwarded-for",
      "x-forwarded-host",
      "x-real-ip",
      "forwarded",
      "x-user-id",
      "x-admin",
      "x-api-token",
      "x-middleware-rewrite",
    ]) {
      expect(out.get(name)).toBeNull();
    }
  });

  it("drops non-bearer auth and never preserves a client secret", () => {
    const out = sanitizeForwardHeaders(
      new Headers({
        authorization: "Basic abc",
        "x-internal-secret": "spoofed",
      }),
      {},
    );
    expect(out.get("authorization")).toBeNull();
    expect(out.get("x-internal-secret")).toBeNull();
  });
});

describe("same-origin mutation policy", () => {
  it("requires same-origin for API mutations", () => {
    expect(requiresSameOriginMutation("POST", "/api/portfolios")).toBe(true);
    expect(requiresSameOriginMutation("PATCH", "/api/admin/users/a")).toBe(true);
    expect(requiresSameOriginMutation("DELETE", "/api/admin/assets/a/b")).toBe(true);
    expect(requiresSameOriginMutation("POST", "/api/session")).toBe(true);
    expect(requiresSameOriginMutation("POST", "/api/revalidate")).toBe(true);
  });

  it("allows OAuth, protocol and trusted non-API workflows", () => {
    expect(requiresSameOriginMutation("GET", "/api/portfolios")).toBe(false);
    expect(requiresSameOriginMutation("POST", "/oauth/authorize")).toBe(false);
    expect(requiresSameOriginMutation("POST", "/oauth/token")).toBe(false);
    expect(requiresSameOriginMutation("POST", "/api/mcp")).toBe(false);
    expect(requiresSameOriginMutation("POST", "/mcp")).toBe(false);
    expect(requiresSameOriginMutation("POST", "/api/auth/github/logout")).toBe(false);
    expect(requiresSameOriginMutation("POST", "/dashboard")).toBe(false);
  });

  it("exempts internal-token revalidate callbacks but not other revalidate paths", () => {
    // 后端服务端调用（X-Internal-Token）无 Origin/Referer；路由自身校验令牌。
    expect(requiresSameOriginMutation("POST", "/api/revalidate/crypto")).toBe(false);
    expect(requiresSameOriginMutation("POST", "/api/revalidate/valuation")).toBe(false);
    expect(requiresSameOriginMutation("POST", "/api/revalidate/other")).toBe(true);
  });
});
