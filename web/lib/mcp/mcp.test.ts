import { afterEach, describe, expect, it, vi } from "vitest";
import {
  createOAuthStateCookieValue,
  evaluateGitHubEligibility,
  verifyOAuthState,
} from "@/lib/auth-github";
import { resetMemoryRateLimiters } from "@/lib/rate-limit";
import { clampDateWindow3Y, computeSampleVolAndBeta } from "./tools";

vi.mock("@/lib/bff/api-token", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/bff/api-token")>();
  return {
    ...actual,
    verifyApiToken: vi.fn(),
    consumeDailyQuotaAtomic: vi.fn(),
  };
});

vi.mock("./tools", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./tools")>();
  return {
    ...actual,
    executeMcpTool: vi.fn(),
  };
});

vi.mock("@/lib/db", () => ({
  db: {
    insert: () => ({
      values: () => Promise.resolve([]),
    }),
  },
}));

import * as apiTokenMod from "@/lib/bff/api-token";
import * as toolsMod from "./tools";
import { handleMcpPost } from "./server";

afterEach(() => {
  resetMemoryRateLimiters();
  vi.clearAllMocks();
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
  const mcpToken: apiTokenMod.VerifiedApiToken = {
    tokenId: "00000000-0000-0000-0000-000000000001",
    name: "Claude Code",
    scheme: "mcp",
    scopes: ["quotes", "valuation", "percentile"],
    userId: null,
    githubId: 123456,
    dailyQuota: 100,
  };

  it("returns 401 without Bearer token and 403 for bp_live_ tokens", async () => {
    const unauth = await handleMcpPost({
      authorizationHeader: null,
      rawBody: { jsonrpc: "2.0", id: 1, method: "initialize" },
    });
    expect(unauth.status).toBe(401);

    vi.mocked(apiTokenMod.verifyApiToken).mockResolvedValueOnce({
      token: { ...mcpToken, scheme: "live", githubId: null },
    });
    const wrongScheme = await handleMcpPost({
      authorizationHeader: "Bearer bp_live_" + "a".repeat(32),
      rawBody: { jsonrpc: "2.0", id: 1, method: "initialize" },
    });
    expect(wrongScheme.status).toBe(403);
  });

  it("handles initialize, tools/list, and tools/call without burning quota on handshake", async () => {
    vi.mocked(apiTokenMod.verifyApiToken).mockResolvedValue({ token: mcpToken });
    vi.mocked(apiTokenMod.consumeDailyQuotaAtomic).mockResolvedValue({
      allowed: true,
      used: 1,
      remaining: 99,
    });
    vi.mocked(toolsMod.executeMcpTool).mockResolvedValue({
      latest: { mvi: 32.5, regime: "偏低估" },
    });

    const initRes = await handleMcpPost({
      authorizationHeader: "Bearer bp_mcp_" + "a".repeat(32),
      rawBody: { jsonrpc: "2.0", id: 1, method: "initialize" },
    });
    expect(initRes.status).toBe(200);
    expect(apiTokenMod.consumeDailyQuotaAtomic).not.toHaveBeenCalled();

    const listRes = await handleMcpPost({
      authorizationHeader: "Bearer bp_mcp_" + "a".repeat(32),
      rawBody: { jsonrpc: "2.0", id: 2, method: "tools/list" },
    });
    expect(listRes.status).toBe(200);
    expect(apiTokenMod.consumeDailyQuotaAtomic).not.toHaveBeenCalled();

    const callRes = await handleMcpPost({
      authorizationHeader: "Bearer bp_mcp_" + "a".repeat(32),
      rawBody: {
        jsonrpc: "2.0",
        id: 3,
        method: "tools/call",
        params: { name: "get_market_mvi", arguments: { days: 30 } },
      },
    });
    expect(callRes.status).toBe(200);
    expect(apiTokenMod.consumeDailyQuotaAtomic).toHaveBeenCalledTimes(1);
    expect(callRes.headers["X-Daily-Quota-Remaining"]).toBe("99");
  });

  it("returns 429 JSON-RPC -32029 when daily 100 quota or 15/min RPM exceeded", async () => {
    vi.mocked(apiTokenMod.verifyApiToken).mockResolvedValue({ token: mcpToken });
    vi.mocked(apiTokenMod.consumeDailyQuotaAtomic).mockResolvedValue({
      allowed: false,
      used: 100,
      remaining: 0,
    });

    const quotaExceeded = await handleMcpPost({
      authorizationHeader: "Bearer bp_mcp_" + "b".repeat(32),
      rawBody: {
        jsonrpc: "2.0",
        id: 10,
        method: "tools/call",
        params: { name: "get_market_mvi", arguments: {} },
      },
    });
    expect(quotaExceeded.status).toBe(429);
    expect((quotaExceeded.body as { error?: { code?: number } }).error?.code).toBe(
      -32029,
    );
    expect(quotaExceeded.headers["X-RateLimit-Remaining"]).toBe("0");

    // Exhaust 15 req/min rate limit (1 already used above -> 14 more allowed, 16th blocked)
    for (let i = 0; i < 14; i += 1) {
      const r = await handleMcpPost({
        authorizationHeader: "Bearer bp_mcp_" + "b".repeat(32),
        rawBody: { jsonrpc: "2.0", id: 20 + i, method: "ping" },
      });
      expect(r.status).toBe(200);
    }
    const rpmBlocked = await handleMcpPost({
      authorizationHeader: "Bearer bp_mcp_" + "b".repeat(32),
      rawBody: { jsonrpc: "2.0", id: 99, method: "ping" },
    });
    expect(rpmBlocked.status).toBe(429);
    expect(rpmBlocked.headers["Retry-After"]).toBeTruthy();
  });
});
