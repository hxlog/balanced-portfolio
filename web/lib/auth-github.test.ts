import { createHash } from "node:crypto";
import type { NextRequest } from "next/server";
import { describe, expect, it } from "vitest";
import {
  createOAuthStateCookieValue,
  evaluateGitHubEligibility,
  GITHUB_SESSION_COOKIE,
  readGitHubSession,
  sanitizeReturnTo,
  signGitHubSessionCookie,
  verifyOAuthPkceCookie,
  verifyOAuthState,
} from "./auth-github";

function requestWithCookie(name: string, value: string): NextRequest {
  return {
    cookies: {
      get: (cookieName: string) =>
        cookieName === name ? { name, value } : undefined,
    },
  } as unknown as NextRequest;
}

describe("GitHub OAuth returnTo", () => {
  it("keeps same-site paths", () => {
    expect(sanitizeReturnTo("/mcp")).toBe("/mcp");
    expect(sanitizeReturnTo("/mcp?tab=tokens")).toBe("/mcp?tab=tokens");
    expect(sanitizeReturnTo("/oauth/authorize?request=abc_123-XYZ")).toBe(
      "/oauth/authorize?request=abc_123-XYZ",
    );
  });

  it("rejects open redirects, encoded tricks and control characters", () => {
    expect(sanitizeReturnTo("//evil.example")).toBe("/mcp");
    expect(sanitizeReturnTo("/\\evil.example")).toBe("/mcp");
    expect(sanitizeReturnTo("https://evil.example")).toBe("/mcp");
    expect(sanitizeReturnTo("/mcp\r\nSet-Cookie: x=1")).toBe("/mcp");
    expect(sanitizeReturnTo("/%2f%2fevil.example")).toBe("/mcp");
    expect(sanitizeReturnTo("/%5cevil.example")).toBe("/mcp");
    expect(sanitizeReturnTo("/%252f%252fevil.example")).toBe("/mcp");
    expect(sanitizeReturnTo("/mcp?next=//evil.example")).toBe("/mcp");
    expect(sanitizeReturnTo("/mcp?next=https%3A%2F%2Fevil.example")).toBe("/mcp");
    expect(sanitizeReturnTo("/oauth/authorize")).toBe("/mcp");
    expect(sanitizeReturnTo("/oauth/authorize?request=abc&next=evil")).toBe("/mcp");
    expect(sanitizeReturnTo("/oauth/authorize?request=https%3A%2F%2Fevil")).toBe("/mcp");
    expect(sanitizeReturnTo("/oauth/authorize?request=abc%2fdef")).toBe("/mcp");
    expect(sanitizeReturnTo("/mcp#//evil.example")).toBe("/mcp");
    expect(sanitizeReturnTo(null)).toBe("/mcp");
  });
});

describe("GitHub eligibility", () => {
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

  it("accepts accounts >= 90 days with verified public repo or meaningful event count", () => {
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

  it("rejects bots and organizations", () => {
    const created = new Date(now.getTime() - 365 * 86_400_000);
    for (const accountType of ["Bot", "Organization", "Mannequin"]) {
      const res = evaluateGitHubEligibility({
        createdAt: created,
        publicRepos: 10,
        recentPublicEvents: 10,
        accountType,
        now,
      });
      expect(res.eligible).toBe(false);
      expect(res.reason).toContain("个人账号");
    }
  });
});

describe("GitHub OAuth state, PKCE and replay protection", () => {
  it("creates S256 PKCE challenge and verifies state and verifier cookies", async () => {
    const created = await createOAuthStateCookieValue("/mcp?tab=tokens");
    expect(created.codeVerifier.length).toBeGreaterThanOrEqual(43);
    expect(created.codeChallenge).toBe(
      createHash("sha256")
        .update(created.codeVerifier, "utf8")
        .digest("base64url"),
    );

    const wrongState = await verifyOAuthState(created.cookieVal, "wrong-state");
    expect(wrongState.valid).toBe(false);

    const stateCheck = await verifyOAuthState(created.cookieVal, created.state);
    expect(stateCheck.valid).toBe(true);
    expect(stateCheck.returnTo).toBe("/mcp?tab=tokens");
    expect(stateCheck.codeChallenge).toBe(created.codeChallenge);

    const pkceCheck = await verifyOAuthPkceCookie(
      created.pkceCookieVal,
      created.state,
      created.codeChallenge,
    );
    expect(pkceCheck.valid).toBe(true);
    expect(pkceCheck.codeVerifier).toBe(created.codeVerifier);

    const replay = await verifyOAuthState(created.cookieVal, created.state);
    expect(replay.valid).toBe(false);
  });

  it("rejects tampered verifier cookies", async () => {
    const created = await createOAuthStateCookieValue("/oauth/authorize?request=abc123");
    const tampered = `${created.pkceCookieVal.slice(0, -1)}${
      created.pkceCookieVal.endsWith("a") ? "b" : "a"
    }`;
    const pkceCheck = await verifyOAuthPkceCookie(
      tampered,
      created.state,
      created.codeChallenge,
    );
    expect(pkceCheck.valid).toBe(false);
  });
});

describe("GitHub signed session", () => {
  it("reads a server-signed session identity and rejects tampering", async () => {
    const raw = await signGitHubSessionCookie(12345678, "octocat");
    const claims = await readGitHubSession(
      requestWithCookie(GITHUB_SESSION_COOKIE, raw),
    );
    expect(claims?.githubId).toBe(12345678);
    expect(claims?.login).toBe("octocat");
    expect(claims?.sessionId).toBeTruthy();
    expect(claims?.exp).toBeGreaterThan(Math.floor(Date.now() / 1000));

    const tampered = await readGitHubSession(
      requestWithCookie(GITHUB_SESSION_COOKIE, `${raw}x`),
    );
    expect(tampered).toBeNull();
  });
});
