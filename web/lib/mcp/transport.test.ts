import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import type { VerifiedApiToken } from "@/lib/bff/api-token";
import type { McpReservation } from "./quota";

const hoisted = vi.hoisted(() => ({
  auditValues: vi.fn(() => Promise.resolve([])),
}));

vi.mock("@/lib/db", () => ({
  db: {
    insert: () => ({
      values: hoisted.auditValues,
    }),
  },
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

import * as apiTokenMod from "@/lib/bff/api-token";
import * as quotaMod from "./quota";
import * as toolsMod from "./tools";
import { DELETE, GET, POST } from "@/app/api/mcp/route";

const token: VerifiedApiToken = {
  tokenId: "00000000-0000-0000-0000-000000000001",
  name: "Claude Code",
  scheme: "mcp",
  scopes: ["quotes", "valuation", "percentile"],
  userId: null,
  githubId: 123456,
  dailyQuota: 100,
};
const authHeader = "Bearer bp_mcp_" + "a".repeat(32);

function makeReservation(kind: "tool" | "protocol"): McpReservation {
  const now = Math.floor(Date.now() / 1000);
  const win = (limit: number, remaining: number, reset: number) => ({
    used: limit - remaining,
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
      canCall: kind === "tool",
      reason: null,
      retryAfter: 0,
      nextEligibleAt: new Date(now * 1000).toISOString(),
      nextEligibleEpoch: now,
      second: win(2, 1, now + 1),
      minute: win(15, 14, now + 60),
      day: { date: "2026-01-01", ...win(100, 99, now + 3600) },
    },
    protocol: {
      canCall: kind === "protocol",
      reason: null,
      retryAfter: 0,
      nextEligibleAt: new Date(now * 1000).toISOString(),
      nextEligibleEpoch: now,
      second: win(5, 4, now + 1),
      minute: win(30, 29, now + 60),
    },
    concurrency: {
      active: 1,
      limit: 2,
      remaining: 1,
      earliestExpiresAt: null,
      earliestExpireEpoch: null,
      recoverAt: new Date((now + 2) * 1000).toISOString(),
      recoverEpoch: now + 2,
    },
    canCall: true,
    reason: null,
    retryAfter: 0,
  };
  return {
    allowed: true,
    leaseId: "22222222-2222-2222-2222-222222222222",
    usage,
    reason: null,
    retryAfter: 0,
  } as McpReservation;
}

function makeRequest(
  headers: Record<string, string>,
  body: string = JSON.stringify({ jsonrpc: "2.0", id: 1, method: "ping" }),
): NextRequest {
  return new NextRequest("https://xushilu.com/api/mcp", {
    method: "POST",
    headers,
    body,
  });
}

beforeEach(() => {
  vi.stubEnv("BP_SITE_URL", "https://xushilu.com");
  vi.mocked(apiTokenMod.verifyApiToken).mockResolvedValue({ token });
  vi.mocked(quotaMod.releaseMcp).mockResolvedValue(undefined);
  vi.mocked(quotaMod.reserveMcp).mockImplementation(async (_gid, kind) =>
    makeReservation(kind),
  );
  vi.mocked(toolsMod.validateMcpArguments).mockImplementation(
    (_name, args) => args ?? {},
  );
  hoisted.auditValues.mockClear();
});

afterEach(() => {
  vi.clearAllMocks();
  vi.unstubAllEnvs();
});

describe("MCP HTTP transport", () => {
  it("keeps protocol GET/DELETE as 405 with no-store, and rejects invalid origins", async () => {
    const badOriginGet = await GET(
      new NextRequest("https://xushilu.com/api/mcp", {
        headers: { origin: "https://evil.example" },
      }),
    );
    expect(badOriginGet.status).toBe(403);
    expect(badOriginGet.headers.get("access-control-allow-origin")).toBeNull();

    const getRes = await GET(
      new NextRequest("https://xushilu.com/api/mcp", {
        headers: { origin: "https://xushilu.com" },
      }),
    );
    expect(getRes.status).toBe(405);
    expect(getRes.headers.get("allow")).toBe("POST");
    expect(getRes.headers.get("cache-control")).toBe("no-store");
    expect(getRes.headers.get("access-control-allow-origin")).toBeNull();

    const delRes = await DELETE(
      new NextRequest("https://xushilu.com/api/mcp"),
    );
    expect(delRes.status).toBe(405);
    expect(delRes.headers.get("cache-control")).toBe("no-store");
  });

  it("returns 401 with trusted-site protected-resource metadata and no CORS", async () => {
    const res = await POST(
      makeRequest(
        {
          origin: "https://xushilu.com",
          "content-type": "application/json",
          accept: "application/json",
        },
        JSON.stringify({ jsonrpc: "2.0", id: 1, method: "ping" }),
      ),
    );
    expect(res.status).toBe(401);
    expect(res.headers.get("www-authenticate")).toBe(
      'Bearer resource_metadata="https://xushilu.com/.well-known/oauth-protected-resource/mcp", scope="market.read"',
    );
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(res.headers.get("access-control-allow-origin")).toBeNull();

    vi.stubEnv("BP_SITE_URL", "https://staging.example.test");
    const custom = await POST(
      makeRequest(
        {
          origin: "https://staging.example.test",
          "content-type": "application/json",
          accept: "application/json",
        },
        "{}",
      ),
    );
    expect(custom.status).toBe(401);
    expect(custom.headers.get("www-authenticate")).toContain(
      "https://staging.example.test/.well-known/oauth-protected-resource/mcp",
    );
  });

  it("enforces Origin 403 before auth quota and content headers", async () => {
    const res = await POST(
      makeRequest(
        {
          authorization: authHeader,
          origin: "https://evil.example",
          "content-type": "application/json",
          accept: "application/json",
        },
        "{}",
      ),
    );
    expect(res.status).toBe(403);
    expect(apiTokenMod.verifyApiToken).not.toHaveBeenCalled();
    expect(quotaMod.reserveMcp).not.toHaveBeenCalled();
  });

  it("checks Content-Type, Accept, JSON parse and no batch before quota", async () => {
    const badType = await POST(
      makeRequest({
        authorization: authHeader,
        origin: "https://xushilu.com",
        "content-type": "text/plain",
        accept: "application/json",
      }),
    );
    expect(badType.status).toBe(415);
    expect(badType.headers.get("cache-control")).toBe("no-store");

    const badAccept = await POST(
      makeRequest({
        authorization: authHeader,
        origin: "https://xushilu.com",
        "content-type": "application/json",
        accept: "text/html",
      }),
    );
    expect(badAccept.status).toBe(406);

    const malformed = await POST(
      makeRequest(
        {
          authorization: authHeader,
          origin: "https://xushilu.com",
          "content-type": "application/json",
          accept: "application/json",
        },
        "{not-json",
      ),
    );
    expect(malformed.status).toBe(400);
    expect(malformed.headers.get("cache-control")).toBe("no-store");
    const malformedBody = (await malformed.json()) as {
      error?: { code?: number };
    };
    expect(malformedBody.error?.code).toBe(-32700);

    const batch = await POST(
      makeRequest(
        {
          authorization: authHeader,
          origin: "https://xushilu.com",
          "content-type": "application/json",
          accept: "application/json",
        },
        "[]",
      ),
    );
    expect(batch.status).toBe(400);
    const batchBody = (await batch.json()) as { error?: { code?: number } };
    expect(batchBody.error?.code).toBe(-32600);
    expect(quotaMod.reserveMcp).not.toHaveBeenCalled();
  });

  it("enforces 32KiB streamed body limit before quota", async () => {
    const huge = JSON.stringify({
      jsonrpc: "2.0",
      id: 1,
      method: "ping",
      params: { pad: "x".repeat(32 * 1024) },
    });
    expect(Buffer.byteLength(huge)).toBeGreaterThan(32 * 1024);
    const res = await POST(
      makeRequest(
        {
          authorization: authHeader,
          origin: "https://xushilu.com",
          "content-type": "application/json",
          accept: "application/json",
        },
        huge,
      ),
    );
    expect(res.status).toBe(413);
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(quotaMod.reserveMcp).not.toHaveBeenCalled();
  });

  it("serves stateless JSON initialize with negotiated version, no-store and release", async () => {
    const res = await POST(
      makeRequest(
        {
          authorization: authHeader,
          origin: "https://xushilu.com",
          "content-type": "application/json; charset=utf-8",
          accept: "application/json, text/event-stream",
        },
        JSON.stringify({
          jsonrpc: "2.0",
          id: 1,
          method: "initialize",
          params: { protocolVersion: "2025-03-26" },
        }),
      ),
    );
    expect(res.status).toBe(200);
    expect(res.headers.get("content-type")).toContain("application/json");
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(res.headers.get("mcp-protocol-version")).toBe("2025-03-26");
    expect(res.headers.get("access-control-allow-origin")).toBeNull();
    const body = (await res.json()) as {
      result?: { protocolVersion?: string };
    };
    expect(body.result?.protocolVersion).toBe("2025-03-26");
    expect(quotaMod.reserveMcp).toHaveBeenCalledWith(123456, "protocol");
    expect(quotaMod.releaseMcp).toHaveBeenCalledWith(
      "22222222-2222-2222-2222-222222222222",
    );
    expect(toolsMod.executeMcpTool).not.toHaveBeenCalled();
  });

  it("returns 202 with no body for notifications and rejects unsupported protocol header", async () => {
    const notification = await POST(
      makeRequest(
        {
          authorization: authHeader,
          origin: "https://xushilu.com",
          "content-type": "application/json",
          accept: "application/json",
        },
        JSON.stringify({
          jsonrpc: "2.0",
          method: "notifications/initialized",
        }),
      ),
    );
    expect(notification.status).toBe(202);
    expect(await notification.text()).toBe("");

    const unsupported = await POST(
      makeRequest({
        authorization: authHeader,
        origin: "https://xushilu.com",
        "content-type": "application/json",
        accept: "application/json",
        "mcp-protocol-version": "2026-07-28",
      }),
    );
    expect(unsupported.status).toBe(400);
    expect(unsupported.headers.get("cache-control")).toBe("no-store");
    const body = (await unsupported.json()) as {
      error?: { code?: number };
    };
    expect(body.error?.code).toBe(-32000);
  });
});
