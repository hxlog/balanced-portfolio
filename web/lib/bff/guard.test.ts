import { afterEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import {
  BFF_SIG_COOKIE,
  signBffCookie,
  verifyBffCookie,
} from "./crypto-sig";
import {
  clampLimit,
  guardBffRequest,
  isSuspiciousScraperUA,
  sanitizePublicRecord,
  validateSameOrigin,
} from "./guard";
import { hashApiToken, parseTokenPrefix } from "./api-token";
import { resetMemoryRateLimiters } from "@/lib/rate-limit";
import { GET as assetsSearchGet } from "@/app/api/bff/assets/search/route";

afterEach(() => {
  resetMemoryRateLimiters();
  vi.unstubAllEnvs();
});

describe("BFF HMAC signature cookie", () => {
  it("signs and verifies a valid BFF cookie", async () => {
    const now = 1_750_000_000;
    const cookie = await signBffCookie(now);
    const res = await verifyBffCookie(cookie, now + 60);
    expect(res.valid).toBe(true);
    expect(res.needsRefresh).toBe(false);
    expect(res.nonce).toHaveLength(24);
  });

  it("flags tampered or expired BFF cookies as invalid", async () => {
    const now = 1_750_000_000;
    const cookie = await signBffCookie(now);
    const tampered = cookie.slice(0, -1) + (cookie.endsWith("0") ? "1" : "0");
    expect((await verifyBffCookie(tampered, now + 10)).valid).toBe(false);
    expect((await verifyBffCookie(cookie, now + 3 * 3600)).valid).toBe(false);
  });

  it("requests refresh after 15 minutes", async () => {
    const now = 1_750_000_000;
    const cookie = await signBffCookie(now);
    const res = await verifyBffCookie(cookie, now + 16 * 60);
    expect(res.valid).toBe(true);
    expect(res.needsRefresh).toBe(true);
  });
});

describe("Same-origin & anti-scraper guard", () => {
  it("detects automated scraper user agents", () => {
    expect(isSuspiciousScraperUA("python-requests/2.31.0")).toBe(true);
    expect(isSuspiciousScraperUA("curl/8.4.0")).toBe(true);
    expect(isSuspiciousScraperUA("")).toBe(true);
    expect(
      isSuspiciousScraperUA(
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
      ),
    ).toBe(false);
  });

  it("blocks cross-origin and cross-site requests in production", () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.stubEnv("BP_SITE_URL", "https://xushilu.com");

    const badOrigin = new NextRequest("https://xushilu.com/api/bff/home", {
      headers: {
        host: "xushilu.com",
        origin: "https://evil.example.com",
      },
    });
    expect(validateSameOrigin(badOrigin).ok).toBe(false);

    const badSecFetch = new NextRequest("https://xushilu.com/api/bff/home", {
      headers: {
        host: "xushilu.com",
        origin: "https://xushilu.com",
        "sec-fetch-site": "cross-site",
      },
    });
    expect(validateSameOrigin(badSecFetch).ok).toBe(false);

    const goodReq = new NextRequest("https://xushilu.com/api/bff/home", {
      headers: {
        host: "xushilu.com",
        origin: "https://xushilu.com",
        "sec-fetch-site": "same-origin",
      },
    });
    expect(validateSameOrigin(goodReq).ok).toBe(true);
  });

  it("rejects requests without BFF cookie or session and enforces rate limits", async () => {
    const noCookie = new NextRequest("http://localhost:3000/api/bff/home", {
      headers: {
        "user-agent": "Mozilla/5.0",
        origin: "http://localhost:3000",
      },
    });
    const blocked = await guardBffRequest(noCookie);
    expect(blocked.ok).toBe(false);
    if (!blocked.ok) {
      expect(blocked.response.status).toBe(403);
    }

    const sig = await signBffCookie();
    for (let i = 0; i < 3; i += 1) {
      const okReq = new NextRequest("http://localhost:3000/api/bff/home", {
        headers: {
          "user-agent": "Mozilla/5.0",
          origin: "http://localhost:3000",
          cookie: `${BFF_SIG_COOKIE}=${sig}`,
        },
      });
      const res = await guardBffRequest(okReq, { rpmAnon: 3 });
      expect(res.ok).toBe(true);
    }

    const overReq = new NextRequest("http://localhost:3000/api/bff/home", {
      headers: {
        "user-agent": "Mozilla/5.0",
        origin: "http://localhost:3000",
        cookie: `${BFF_SIG_COOKIE}=${sig}`,
      },
    });
    const overRes = await guardBffRequest(overReq, { rpmAnon: 3 });
    expect(overRes.ok).toBe(false);
    if (!overRes.ok) {
      expect(overRes.response.status).toBe(429);
      expect(overRes.response.headers.get("Retry-After")).toBeTruthy();
      expect(overRes.response.headers.get("X-RateLimit-Limit")).toBe("3");
    }
  });
});

describe("Projection caps, sanitization & token parsing", () => {
  it("clamps limit and strips internal calc_src/raw fields", () => {
    expect(clampLimit("200", 30, 50)).toBe(50);
    expect(clampLimit("-5", 30, 50)).toBe(30);
    expect(clampLimit("12", 30, 50)).toBe(12);

    const cleaned = sanitizePublicRecord({
      index_code: "000300",
      pe_ttm: 12.5,
      calc_src: "pingan_index",
      raw: { internal: true },
    });
    expect(cleaned).toEqual({ index_code: "000300", pe_ttm: 12.5 });
  });

  it("parses both bp_live_ and bp_mcp_ tokens and hashes consistently", () => {
    const live = "bp_live_" + "a1b2c3d4" + "0".repeat(24);
    const mcp = "bp_mcp_" + "f0e1d2c3" + "9".repeat(24);
    expect(parseTokenPrefix(live)).toEqual({ scheme: "live", prefix: "a1b2c3d4" });
    expect(parseTokenPrefix(mcp)).toEqual({ scheme: "mcp", prefix: "f0e1d2c3" });
    expect(parseTokenPrefix("invalid")).toBeNull();
    expect(hashApiToken(live, "pepper-1")).toHaveLength(64);
  });

  it("blocks unfiltered bulk dump on /api/bff/assets/search", async () => {
    const sig = await signBffCookie();
    const reqEmpty = new NextRequest(
      "http://localhost:3000/api/bff/assets/search",
      {
        headers: {
          "user-agent": "Mozilla/5.0",
          origin: "http://localhost:3000",
          cookie: `${BFF_SIG_COOKIE}=${sig}`,
        },
      },
    );
    const resEmpty = await assetsSearchGet(reqEmpty);
    expect(resEmpty.status).toBe(400);

    const reqShort = new NextRequest(
      "http://localhost:3000/api/bff/assets/search?q=a",
      {
        headers: {
          "user-agent": "Mozilla/5.0",
          origin: "http://localhost:3000",
          cookie: `${BFF_SIG_COOKIE}=${sig}`,
        },
      },
    );
    const resShort = await assetsSearchGet(reqShort);
    expect(resShort.status).toBe(400);
  });
});
