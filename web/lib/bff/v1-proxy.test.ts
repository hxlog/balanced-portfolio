import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

const hoisted = vi.hoisted(() => ({
  authorize: vi.fn(),
  log: vi.fn(),
}));

vi.mock("./api-token", () => ({
  authorizeApiV1Request: hoisted.authorize,
  logApiV1Request: hoisted.log,
}));

import { handleProxiedV1, proxyV1ToFastApi, V1_PROXY_TIMEOUT_MS } from "./v1-proxy";

const fetchMock = vi.fn();

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  vi.stubEnv("BP_INTERNAL_SECRET", "internal-secret-value");
  vi.stubEnv("BP_API_BASE", "http://127.0.0.1:8000");
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  fetchMock.mockReset();
  hoisted.authorize.mockReset();
  hoisted.log.mockReset();
});

function makeRequest(path: string, headers: Record<string, string> = {}) {
  return new NextRequest(`https://xushilu.com${path}`, { method: "GET", headers });
}

describe("proxyV1ToFastApi", () => {
  it("forwards token headers, query string and the internal secret, and relays status/body", async () => {
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ data: [], meta: {}, error: null }), {
        status: 401,
        headers: { "content-type": "application/json", "retry-after": "7" },
      }),
    );

    const req = makeRequest("/api/v1/market/last?codes=000300%2C510300&format=csv", {
      authorization: "Bearer bp_live_testtoken",
      "x-api-key": "bp_live_testtoken",
      accept: "text/csv",
    });
    const res = await proxyV1ToFastApi(req, "/api/v1/market/last");

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe(
      "http://127.0.0.1:8000/api/v1/market/last?codes=000300%2C510300&format=csv",
    );
    expect(init.method).toBe("GET");
    expect(init.cache).toBe("no-store");
    const headers = init.headers as Record<string, string>;
    expect(headers.Authorization).toBe("Bearer bp_live_testtoken");
    expect(headers["X-API-Key"]).toBe("bp_live_testtoken");
    expect(headers.Accept).toBe("text/csv");
    expect(headers["X-Internal-Secret"]).toBe("internal-secret-value");
    expect(init.signal).toBeInstanceOf(AbortSignal);
    expect(V1_PROXY_TIMEOUT_MS).toBeGreaterThanOrEqual(10_000);

    expect(res.status).toBe(401);
    expect(res.headers.get("content-type")).toContain("application/json");
    expect(res.headers.get("retry-after")).toBe("7");
    expect(await res.json()).toEqual({ data: [], meta: {}, error: null });
  });

  it("does not forward spoofed internal-secret headers from the client", async () => {
    fetchMock.mockResolvedValueOnce(
      new Response("{}", { status: 200, headers: { "content-type": "application/json" } }),
    );
    const req = makeRequest("/api/v1/fund/nav?codes=110020", {
      "x-internal-secret": "evil",
    });
    await proxyV1ToFastApi(req, "/api/v1/fund/nav");
    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    const headers = init.headers as Record<string, string>;
    expect(headers["X-Internal-Secret"]).toBe("internal-secret-value");
    expect(Object.keys(headers).filter((k) => k.toLowerCase() === "x-internal-secret")).toHaveLength(1);
  });

  it("returns 502 upstream_unavailable when the upstream is unreachable", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("fetch failed"));
    const res = await proxyV1ToFastApi(makeRequest("/api/v1/market/fx?pairs=USD/CNY"), "/api/v1/market/fx");
    expect(res.status).toBe(502);
    const body = await res.json();
    expect(body.error.code).toBe("upstream_unavailable");
    expect(body.data).toBeNull();
  });

  it("returns 504 upstream_timeout when the upstream times out", async () => {
    const timeout = new Error("The operation was aborted due to timeout");
    timeout.name = "TimeoutError";
    fetchMock.mockRejectedValueOnce(timeout);
    const res = await proxyV1ToFastApi(makeRequest("/api/v1/market/history?codes=000300"), "/api/v1/market/history");
    expect(res.status).toBe(504);
    const body = await res.json();
    expect(body.error.code).toBe("upstream_timeout");
  });
});

describe("handleProxiedV1 unified Next gate", () => {
  it("rejects unauthenticated requests before proxying", async () => {
    hoisted.authorize.mockResolvedValueOnce({
      ok: false,
      status: 401,
      code: "unauthorized",
      message: "缺少 API token",
      headers: { "WWW-Authenticate": "Bearer" },
    });
    const res = await handleProxiedV1(
      makeRequest("/api/v1/market/last?codes=000300"),
      "quotes",
      "/api/v1/market/last",
    );
    expect(res.status).toBe(401);
    expect(hoisted.authorize).toHaveBeenCalledWith(expect.any(NextRequest), "quotes");
    expect(fetchMock).not.toHaveBeenCalled();
    expect(hoisted.log).not.toHaveBeenCalled();
  });

  it("enforces Next token rate limit, forwards and relays quota headers without duplicate logging", async () => {
    const release = vi.fn().mockResolvedValue(undefined);
    hoisted.authorize.mockResolvedValueOnce({
      ok: true,
      token: { tokenId: "tok-1", name: "t", scheme: "live", scopes: ["quotes"], userId: null, githubId: null },
      rateLimit: { allowed: true, limit: 60, remaining: 59, resetAtSec: 1700000060, retryAfterSec: 0 },
      dailyRemaining: null,
      slot: { release },
    });
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ data: [], meta: {}, error: null }), {
        status: 200,
        headers: { "content-type": "application/json", "x-ratelimit-limit": "60" },
      }),
    );

    const res = await handleProxiedV1(
      makeRequest("/api/v1/market/last?codes=000300", { authorization: "Bearer bp_live_x" }),
      "quotes",
      "/api/v1/market/last",
    );

    expect(res.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(res.headers.get("X-RateLimit-Limit")).toBe("60");
    expect(res.headers.get("X-RateLimit-Remaining")).toBe("59");
    expect(release).toHaveBeenCalledTimes(1);
    expect(hoisted.log).not.toHaveBeenCalled();
  });

  it("surfaces Next rate-limit 429 without calling upstream", async () => {
    const release = vi.fn().mockResolvedValue(undefined);
    hoisted.authorize.mockResolvedValueOnce({
      ok: false,
      status: 429,
      code: "rate_limited",
      message: "超过每分钟 60 次的调用上限",
      headers: { "Retry-After": "12", "X-RateLimit-Limit": "60" },
    });
    const res = await handleProxiedV1(
      makeRequest("/api/v1/fund/nav?codes=110020"),
      "quotes",
      "/api/v1/fund/nav",
    );
    expect(res.status).toBe(429);
    expect(res.headers.get("Retry-After")).toBe("12");
    expect(fetchMock).not.toHaveBeenCalled();
    expect(release).not.toHaveBeenCalled();
  });
});
