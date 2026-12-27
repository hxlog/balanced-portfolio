import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  createOAuthStateCookieValue,
  evaluateGitHubEligibility,
  verifyOAuthState,
} from "@/lib/auth-github";
import { resetMemoryRateLimiters } from "@/lib/rate-limit";
import { clampDateWindow3Y, computeSampleVolAndBeta } from "./tools";
import type { McpReservation } from "./quota";

const hoisted = vi.hoisted(() => ({
  auditValues: vi.fn(() => Promise.resolve([])),
}));

vi.mock("@/lib/bff/api-token", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/bff/api-token")>();
  return {
    ...actual,
    verifyApiToken: vi.fn(),
    consumeDailyQuotaAtomic: vi.fn(),
  };
});

vi.mock("./quota", () => ({
  reserveMcp: vi.fn(),
  releaseMcp: vi.fn(),
}));

vi.mock("./tools", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./tools")>();
  return {
    ...actual,
    executeMcpTool: vi.fn(),
    validateMcpArguments: vi.fn((_name: string, args: unknown) => args ?? {}),
  };
});

vi.mock("@/lib/db", () => ({
  db: {
    insert: () => ({
      values: hoisted.auditValues,
    }),
  },
}));

import * as apiTokenMod from "@/lib/bff/api-token";
import * as quotaMod from "./quota";
import * as toolsMod from "./tools";
import {
  handleMcpPost,
  handleMcpHttpRequest,
  MCP_ACCOUNT_RPM_LIMIT,
  type JsonRpcResponse,
  type McpHandleOutcome,
} from "./server";

const mcpToken: apiTokenMod.VerifiedApiToken = {
  tokenId: "00000000-0000-0000-0000-000000000001",
  name: "Claude Code",
  scheme: "mcp",
  scopes: ["quotes", "valuation", "percentile"],
  userId: null,
  githubId: 123456,
  dailyQuota: 100,
};

function makeReservation(
  allowed: boolean,
  kind: "tool" | "protocol" = "tool",
  reason: "second" | "minute" | "day" | "concurrent" | null = null,
  retryAfter = 0,
): McpReservation {
  const now = Math.floor(Date.now() / 1000);
  const win = (limit: number, remaining: number, reset: number) => ({
    used: Math.max(0, limit - remaining),
    limit,
    remaining,
    resetAt: new Date(reset * 1000).toISOString(),
    resetEpoch: reset,
    recoverAt: new Date(reset * 1000).toISOString(),
    recoverEpoch: reset,
  });
  const usage = {
    githubId: 123456,
    subjectKey: "gh:123456",
    serverTime: new Date().toISOString(),
    serverEpoch: now,
    serverEpochMs: Date.now(),
    limits: {
      tool: { perSecond: 2, perMinute: 15, perDay: 100 },
      protocol: { perSecond: 5, perMinute: 30 },
      concurrent: 2,
    },
    tool: {
      canCall: allowed && kind === "tool",
      reason: kind === "tool" ? reason : null,
      retryAfter: kind === "tool" ? retryAfter : 0,
      nextEligibleAt: new Date(now * 1000).toISOString(),
      nextEligibleEpoch: now,
      second: win(2, allowed ? 1 : 0, now + 1),
      minute: win(15, allowed ? 14 : 0, now + 60),
      day: { date: "2026-01-01", ...win(100, allowed ? 99 : 0, now + 3600) },
    },
    protocol: {
      canCall: allowed && kind === "protocol",
      reason: kind === "protocol" ? reason : null,
      retryAfter: kind === "protocol" ? retryAfter : 0,
      nextEligibleAt: new Date(now * 1000).toISOString(),
      nextEligibleEpoch: now,
      second: win(5, allowed ? 4 : 0, now + 1),
      minute: win(30, allowed ? 29 : 0, now + 60),
    },
    concurrency: {
      active: 1,
      limit: 2,
      remaining: allowed ? 1 : 0,
      earliestExpiresAt: null,
      earliestExpireEpoch: null,
      recoverAt: new Date((now + 2) * 1000).toISOString(),
      recoverEpoch: now + 2,
    },
    canCall: allowed,
    reason,
    retryAfter,
  };
  return {
    allowed,
    leaseId: allowed ? "11111111-1111-1111-1111-111111111111" : null,
    usage,
    reason,
    retryAfter,
  } as McpReservation;
}

beforeEach(() => {
  vi.mocked(apiTokenMod.verifyApiToken).mockResolvedValue({ token: mcpToken });
  vi.mocked(quotaMod.releaseMcp).mockResolvedValue(undefined);
  vi.mocked(quotaMod.reserveMcp).mockImplementation(async (_githubId, kind) =>
    makeReservation(true, kind),
  );
  vi.mocked(toolsMod.validateMcpArguments).mockImplementation(
    (_name, args) => args ?? {},
  );
  vi.mocked(toolsMod.executeMcpTool).mockResolvedValue({ ok: true });
  hoisted.auditValues.mockClear();
});

afterEach(() => {
  resetMemoryRateLimiters();
  vi.clearAllMocks();
  vi.unstubAllEnvs();
});

describe("GitHub OAuth eligibility & state", () => {
  const now = new Date("2026-12-23T00:00:00Z");

  it("rejects accounts younger than 90 days", () => {
    const created = new Date(now.getTime() - 89 * 86_400_000);
    const res = evaluateGitHubEligibility({
      createdAt: created,
      publicRepos: 5,
      recentPublicEvents: 3,
      now,
    });
    expect(res.eligible).toBe(false);
    expect(res.accountAgeDays).toBe(89);
    expect(res.reason).toContain("90 天");
  });

  it("rejects accounts >= 90 days with zero public repos and zero public events", () => {
    const created = new Date(now.getTime() - 120 * 86_400_000);
    const res = evaluateGitHubEligibility({
      createdAt: created,
      publicRepos: 0,
      recentPublicEvents: 0,
      now,
    });
    expect(res.eligible).toBe(false);
    expect(res.reason).toContain("公开仓库");
  });

  it("accepts accounts >= 90 days with public repo or recent public event", () => {
    const created = new Date(now.getTime() - 90 * 86_400_000);
    expect(
      evaluateGitHubEligibility({
        createdAt: created,
        publicRepos: 1,
        recentPublicEvents: 0,
        now,
      }).eligible,
    ).toBe(true);
    expect(
      evaluateGitHubEligibility({
        createdAt: created,
        publicRepos: 0,
        recentPublicEvents: 2,
        now,
      }).eligible,
    ).toBe(true);
  });

  it("creates and verifies signed OAuth state cookie", async () => {
    const { state, cookieVal } = await createOAuthStateCookieValue("/mcp");
    expect((await verifyOAuthState(cookieVal, state)).valid).toBe(true);
    expect((await verifyOAuthState(cookieVal, "wrong-state")).valid).toBe(false);
  });
});

describe("MCP tool helpers", () => {
  it("clamps quote date window to max 3 years (1095 days)", () => {
    const clamped = clampDateWindow3Y("2015-01-01", "2026-12-23");
    expect(clamped.end).toBe("2026-12-23");
    const diffDays =
      (Date.parse(`${clamped.end}T00:00:00Z`) -
        Date.parse(`${clamped.start}T00:00:00Z`)) /
      86_400_000;
    expect(diffDays).toBe(1095);
  });

  it("computes sample annualized volatility and beta", () => {
    const asset = Array.from({ length: 80 }, (_, i) => ({
      date: `2026-01-${String((i % 28) + 1).padStart(2, "0")}_${i}`,
      close: 100 * Math.pow(1.001 + (i % 2 === 0 ? 0.01 : -0.008), 1) * (1 + i * 0.002),
    }));
    const bench = asset.map((p, i) => ({
      date: p.date,
      close: 4000 * (1 + i * 0.0015),
    }));
    const res = computeSampleVolAndBeta(asset, bench, 60);
    expect(res.obs).toBe(60);
    expect(res.vol_ann_pct).not.toBeNull();
    expect(res.beta).not.toBeNull();
  });
});

describe("Streamable HTTP MCP protocol, auth, quota & rate-limit", () => {
  const authHeader = "Bearer bp_mcp_" + "a".repeat(32);

  it("returns 401 with protected-resource challenge and 403 for live tokens", async () => {
    vi.stubEnv("BP_SITE_URL", "https://xushilu.com");
    const unauth = await handleMcpPost({
      authorizationHeader: null,
      rawBody: { jsonrpc: "2.0", id: 1, method: "initialize" },
    });
    expect(unauth.status).toBe(401);
    expect(unauth.headers["WWW-Authenticate"]).toBe(
      'Bearer resource_metadata="https://xushilu.com/.well-known/oauth-protected-resource/mcp", scope="market.read"',
    );
    expect(quotaMod.reserveMcp).not.toHaveBeenCalled();

    vi.mocked(apiTokenMod.verifyApiToken).mockResolvedValueOnce({
      token: { ...mcpToken, scheme: "live", githubId: null },
    });
    const wrongScheme = await handleMcpPost({
      authorizationHeader: "Bearer bp_live_" + "a".repeat(32),
      rawBody: { jsonrpc: "2.0", id: 1, method: "initialize" },
    });
    expect(wrongScheme.status).toBe(403);
    expect(quotaMod.reserveMcp).not.toHaveBeenCalled();
  });

  it("rejects stale or missing MCP scopes before quota", async () => {
    vi.mocked(apiTokenMod.verifyApiToken).mockResolvedValueOnce({
      token: { ...mcpToken, scopes: ["quotes", "valuation"] },
    });
    const res = await handleMcpPost({
      authorizationHeader: authHeader,
      rawBody: { jsonrpc: "2.0", id: 2, method: "initialize" },
    });
    expect(res.status).toBe(403);
    expect(res.headers["WWW-Authenticate"]).toContain("insufficient_scope");
    expect(quotaMod.reserveMcp).not.toHaveBeenCalled();
  });

  it("handles initialize, ping, tools/list free daily and tools/call with tool quota + release", async () => {
    vi.mocked(quotaMod.reserveMcp).mockImplementation(async (_gid, kind) =>
      makeReservation(true, kind),
    );
    vi.mocked(toolsMod.validateMcpArguments).mockReturnValueOnce({ days: 30 });
    vi.mocked(toolsMod.executeMcpTool).mockResolvedValue({
      latest: { mvi: 32.5, regime: "偏低估" },
    });

    const initRes = await handleMcpPost({
      authorizationHeader: authHeader,
      rawBody: {
        jsonrpc: "2.0",
        id: 1,
        method: "initialize",
        params: { protocolVersion: "2099-01-01" },
      },
    });
    expect(initRes.status).toBe(200);
    expect((initRes.body as JsonRpcResponse).result).toMatchObject({
      protocolVersion: "2025-11-25",
    });
    expect(quotaMod.reserveMcp).toHaveBeenLastCalledWith(123456, "protocol");
    expect(quotaMod.releaseMcp).toHaveBeenLastCalledWith(
      "11111111-1111-1111-1111-111111111111",
    );

    const pingRes = await handleMcpPost({
      authorizationHeader: authHeader,
      rawBody: { jsonrpc: "2.0", id: 2, method: "ping" },
    });
    expect(pingRes.status).toBe(200);

    const listRes = await handleMcpPost({
      authorizationHeader: authHeader,
      rawBody: { jsonrpc: "2.0", id: 3, method: "tools/list" },
    });
    expect(listRes.status).toBe(200);
    const toolNames = (
      (listRes.body as JsonRpcResponse).result as {
        tools: Array<{ name: string }>;
      }
    ).tools.map((tool) => tool.name);
    expect(toolNames).toContain("get_market_mvi");
    expect(toolNames).not.toContain("hidden_research");
    expect(
      vi
        .mocked(quotaMod.reserveMcp)
        .mock.calls.some(([, kind]) => kind === "tool"),
    ).toBe(false);

    const callRes = await handleMcpPost({
      authorizationHeader: authHeader,
      rawBody: {
        jsonrpc: "2.0",
        id: 4,
        method: "tools/call",
        params: {
          name: "get_market_mvi",
          arguments: { days: 30, api_key: "secret-arg" },
        },
      },
    });
    expect(callRes.status).toBe(200);
    expect(toolsMod.validateMcpArguments).toHaveBeenCalledWith(
      "get_market_mvi",
      { days: 30, api_key: "secret-arg" },
    );
    expect(quotaMod.reserveMcp).toHaveBeenLastCalledWith(123456, "tool");
    expect(toolsMod.executeMcpTool).toHaveBeenCalledWith("get_market_mvi", {
      days: 30,
    });
    expect(callRes.headers["X-Daily-Quota-Remaining"]).toBe("99");
    expect(quotaMod.releaseMcp).toHaveBeenCalledTimes(
      vi.mocked(quotaMod.reserveMcp).mock.calls.length,
    );
    expect(hoisted.auditValues).toHaveBeenCalledWith(
      expect.objectContaining({
        toolName: "get_market_mvi",
        argsSummary: {},
      }),
    );
    expect(JSON.stringify(hoisted.auditValues.mock.calls)).not.toContain(
      "secret-arg",
    );
  });

  it("does not consume quota for invalid args, unknown hidden research tools or batches", async () => {
    vi.mocked(toolsMod.validateMcpArguments).mockImplementationOnce(() => {
      throw new Error("bad args");
    });
    const invalid = await handleMcpPost({
      authorizationHeader: authHeader,
      rawBody: {
        jsonrpc: "2.0",
        id: 4,
        method: "tools/call",
        params: { name: "get_market_mvi", arguments: { days: 9999 } },
      },
    });
    expect(invalid.status).toBe(200);
    expect((invalid.body as JsonRpcResponse).error?.code).toBe(-32602);
    expect(quotaMod.reserveMcp).not.toHaveBeenCalled();
    expect(toolsMod.executeMcpTool).not.toHaveBeenCalled();

    const hidden = await handleMcpPost({
      authorizationHeader: authHeader,
      rawBody: {
        jsonrpc: "2.0",
        id: 5,
        method: "tools/call",
        params: { name: "hidden_research", arguments: {} },
      },
    });
    expect(hidden.status).toBe(200);
    expect((hidden.body as JsonRpcResponse).error?.code).toBe(-32602);
    expect(quotaMod.reserveMcp).not.toHaveBeenCalled();

    const batch = await handleMcpPost({
      authorizationHeader: authHeader,
      rawBody: [],
    });
    expect(batch.status).toBe(400);
    expect((batch.body as JsonRpcResponse).error?.code).toBe(-32600);
    expect(quotaMod.reserveMcp).not.toHaveBeenCalled();
  });

  it("bounds invalid MCP requests with a per-account rate limit shared by the HTTP handler", async () => {
    vi.mocked(toolsMod.validateMcpArguments).mockImplementation(() => {
      throw new Error("bad args");
    });
    const invalidBody = {
      jsonrpc: "2.0",
      id: 1,
      method: "tools/call",
      params: { name: "get_market_mvi", arguments: { days: -1 } },
    };
    for (let i = 0; i < MCP_ACCOUNT_RPM_LIMIT; i += 1) {
      const res = await handleMcpPost({
        authorizationHeader: authHeader,
        rawBody: invalidBody,
      });
      expect(res.status).toBe(200);
    }
    const blocked = await handleMcpPost({
      authorizationHeader: authHeader,
      rawBody: [],
    });
    expect(blocked.status).toBe(429);
    expect(blocked.headers["Retry-After"]).toBeTruthy();
    expect((blocked.body as JsonRpcResponse).error?.code).toBe(-32029);
    expect(quotaMod.reserveMcp).not.toHaveBeenCalled();

    const httpBlocked = await handleMcpHttpRequest(
      new Request("https://xushilu.com/api/mcp", {
        method: "POST",
        headers: {
          authorization: authHeader,
          "content-type": "application/json",
          accept: "application/json",
          origin: "https://xushilu.com",
        },
        body: "{not json",
      }),
    );
    expect(httpBlocked.status).toBe(429);
    expect(httpBlocked.headers.get("Retry-After")).toBeTruthy();
    expect(quotaMod.reserveMcp).not.toHaveBeenCalled();
  });

  it("releases reservation in finally and returns sanitized isError for tool failures", async () => {
    vi.mocked(toolsMod.executeMcpTool).mockRejectedValueOnce(
      new Error("DB password super-secret-password"),
    );
    vi.mocked(quotaMod.reserveMcp).mockResolvedValueOnce(
      makeReservation(true, "tool"),
    );
    const res = await handleMcpPost({
      authorizationHeader: authHeader,
      rawBody: {
        jsonrpc: "2.0",
        id: 6,
        method: "tools/call",
        params: { name: "get_market_mvi", arguments: { days: 30 } },
      },
    });
    expect(res.status).toBe(200);
    const result = (res.body as JsonRpcResponse).result as {
      isError?: boolean;
      content?: Array<{ text?: string }>;
      structuredContent?: unknown;
    };
    expect(result.isError).toBe(true);
    expect(result.structuredContent).toBeDefined();
    expect(result.content?.[0]?.text).not.toContain("super-secret-password");
    expect(quotaMod.releaseMcp).toHaveBeenCalledWith(
      "11111111-1111-1111-1111-111111111111",
    );
    const audit = JSON.stringify(hoisted.auditValues.mock.calls);
    expect(audit).not.toContain("super-secret-password");
    expect(audit).not.toContain("days");
  });

  it("returns 429 with exact reason, Retry-After and rate-limit headers, without release", async () => {
    vi.mocked(quotaMod.reserveMcp).mockResolvedValueOnce(
      makeReservation(false, "tool", "day", 42),
    );
    const dayBlocked = await handleMcpPost({
      authorizationHeader: authHeader,
      rawBody: {
        jsonrpc: "2.0",
        id: 10,
        method: "tools/call",
        params: { name: "get_market_mvi", arguments: {} },
      },
    });
    expect(dayBlocked.status).toBe(429);
    const err = (dayBlocked.body as JsonRpcResponse).error;
    expect(err?.code).toBe(-32029);
    expect((err?.data as { reason?: string })?.reason).toBe("day");
    expect(dayBlocked.headers["Retry-After"]).toBe("42");
    expect(dayBlocked.headers["X-RateLimit-Limit"]).toBe("100");
    expect(dayBlocked.headers["X-RateLimit-Remaining"]).toBe("0");
    expect(dayBlocked.headers["X-RateLimit-Reset"]).toBeTruthy();
    expect(dayBlocked.headers["X-RateLimit-Reason"]).toBe("day");
    expect(quotaMod.releaseMcp).not.toHaveBeenCalled();

    vi.mocked(quotaMod.reserveMcp).mockResolvedValueOnce(
      makeReservation(false, "tool", "minute", 7),
    );
    const minuteBlocked = await handleMcpPost({
      authorizationHeader: authHeader,
      rawBody: {
        jsonrpc: "2.0",
        id: 11,
        method: "tools/call",
        params: { name: "get_market_mvi", arguments: {} },
      },
    });
    expect(minuteBlocked.status).toBe(429);
    expect(minuteBlocked.headers["Retry-After"]).toBe("7");
    expect(minuteBlocked.headers["X-RateLimit-Limit"]).toBe("15");
    expect(minuteBlocked.headers["X-RateLimit-Remaining"]).toBe("0");
    expect(quotaMod.releaseMcp).not.toHaveBeenCalled();

    vi.mocked(quotaMod.reserveMcp).mockResolvedValueOnce(
      makeReservation(false, "protocol", "second", 1),
    );
    const pingBlocked = await handleMcpPost({
      authorizationHeader: authHeader,
      rawBody: { jsonrpc: "2.0", id: 12, method: "ping" },
    });
    expect(pingBlocked.status).toBe(429);
    expect(pingBlocked.headers["Retry-After"]).toBe("1");
    expect(pingBlocked.headers["X-RateLimit-Limit"]).toBe("5");
    expect(pingBlocked.headers["X-RateLimit-Remaining"]).toBe("0");

    vi.mocked(quotaMod.reserveMcp).mockResolvedValueOnce(
      makeReservation(false, "tool", "concurrent", 2),
    );
    const concurrentBlocked = await handleMcpPost({
      authorizationHeader: authHeader,
      rawBody: {
        jsonrpc: "2.0",
        id: 13,
        method: "tools/call",
        params: { name: "get_market_mvi", arguments: {} },
      },
    });
    expect(concurrentBlocked.status).toBe(429);
    expect(concurrentBlocked.headers["Retry-After"]).toBe("2");
    expect(concurrentBlocked.headers["X-RateLimit-Limit"]).toBe("2");
    expect(concurrentBlocked.headers["X-RateLimit-Remaining"]).toBe("0");
  });

  it("negotiates supported protocol versions and rejects unsupported non-legacy headers", async () => {
    vi.mocked(quotaMod.reserveMcp).mockImplementation(async (_gid, kind) =>
      makeReservation(true, kind),
    );
    const supported = await handleMcpPost({
      authorizationHeader: authHeader,
      rawBody: {
        jsonrpc: "2.0",
        id: 20,
        method: "initialize",
        params: { protocolVersion: "2025-06-18" },
      },
    });
    expect((supported.body as JsonRpcResponse).result).toMatchObject({
      protocolVersion: "2025-06-18",
    });
    expect(supported.headers["MCP-Protocol-Version"]).toBe("2025-06-18");

    const unsupported = await handleMcpPost({
      authorizationHeader: authHeader,
      protocolVersionHeader: "2026-07-28",
      rawBody: { jsonrpc: "2.0", id: 21, method: "tools/list" },
    });
    expect(unsupported.status).toBe(400);
    expect((unsupported.body as JsonRpcResponse).error?.code).toBe(-32000);
    expect(quotaMod.reserveMcp).toHaveBeenCalledTimes(1);
  });

  it("fails closed with 503 when reservation DB errors occur", async () => {
    vi.mocked(quotaMod.reserveMcp).mockRejectedValueOnce(new Error("pg down"));
    const res = await handleMcpPost({
      authorizationHeader: authHeader,
      rawBody: { jsonrpc: "2.0", id: 30, method: "ping" },
    });
    expect(res.status).toBe(503);
    expect((res.body as JsonRpcResponse).error?.message).not.toContain("pg down");
    expect(toolsMod.executeMcpTool).not.toHaveBeenCalled();
  });
});
