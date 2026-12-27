import { randomBytes } from "node:crypto";
import { NextRequest, NextResponse } from "next/server";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { GITHUB_SESSION_COOKIE, signGitHubSessionCookie } from "@/lib/auth-github";
import {
  MCP_REQUIRED_SCOPES,
  hashApiToken,
  verifyApiToken,
} from "@/lib/bff/api-token";
import { BFF_SIG_COOKIE, signBffCookie } from "@/lib/bff/crypto-sig";
import { pool } from "@/lib/db";
import {
  OAUTH_BROWSER_COOKIE,
  OAUTH_SCOPE,
  handleAuthorizeGet,
  handleAuthorizePost,
  handleRegister,
  handleToken,
  mcpResourceForOrigin,
  normalizeLoopbackRedirectUri,
  pkceChallengeS256,
  validateOAuthOrigin,
  validateRegistration,
  verifyPkceS256,
} from "./authorization";

describe("MCP OAuth PKCE and origin binding", () => {
  it("matches the RFC 7636 S256 vector", () => {
    const verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk";
    const challenge = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM";
    expect(pkceChallengeS256(verifier)).toBe(challenge);
    expect(verifyPkceS256(verifier, challenge)).toBe(true);
    expect(verifyPkceS256(`${verifier}x`, challenge)).toBe(false);
    expect(verifyPkceS256("short", challenge)).toBe(false);
  });

  it("requires the canonical production origin and localhost in non-production", () => {
    expect(validateOAuthOrigin("https://xushilu.com", true)).toBe("https://xushilu.com");
    expect(validateOAuthOrigin("http://xushilu.com", true)).toBeNull();
    expect(validateOAuthOrigin("https://evil.example", true)).toBeNull();
    expect(validateOAuthOrigin("https://xushilu.com/", true)).toBeNull();
    expect(validateOAuthOrigin("http://localhost:3000", false)).toBe("http://localhost:3000");
    expect(validateOAuthOrigin("https://xushilu.com", false)).toBe("https://xushilu.com");
    expect(mcpResourceForOrigin("https://xushilu.com")).toBe("https://xushilu.com/mcp");
    expect(mcpResourceForOrigin("http://localhost:3000")).toBe("http://localhost:3000/mcp");
  });

  it("accepts only explicit loopback callbacks", () => {
    expect(normalizeLoopbackRedirectUri("http://127.0.0.1:1455/auth/callback")).toBe(
      "http://127.0.0.1:1455/auth/callback",
    );
    expect(normalizeLoopbackRedirectUri("http://localhost:3333/cb")).toBe(
      "http://localhost:3333/cb",
    );
    expect(normalizeLoopbackRedirectUri("http://[::1]:8080/oauth/callback")).toBe(
      "http://[::1]:8080/oauth/callback",
    );

    for (const bad of [
      "https://localhost:3333/cb",
      "http://evil.example:3333/cb",
      "http://user@localhost:3333/cb",
      "http://localhost/cb",
      "http://localhost:3333",
      "http://localhost:3333/",
      "http://localhost:3333/cb?x=1",
      "http://localhost:3333/cb#frag",
      "http://localhost:3333/a*b",
      "http://localhost:3333/a%2fb",
      "http://localhost:0333/cb",
      "http://127.0.0.1.evil:3333/cb",
    ]) {
      expect(normalizeLoopbackRedirectUri(bad), bad).toBeNull();
    }
  });

  it("rejects duplicate, secret-bearing, or overlong DCR metadata", () => {
    const valid = { redirect_uris: ["http://127.0.0.1:1455/auth/callback"], client_name: "Codex CLI" };
    expect(validateRegistration(valid)).toMatchObject({
      name: "Codex CLI",
      grantTypes: ["authorization_code", "refresh_token"],
    });
    expect(validateRegistration({ ...valid, client_secret: "x" })).toBeNull();
    expect(validateRegistration({ ...valid, client_id: "chosen" })).toBeNull();
    expect(validateRegistration({ ...valid, client_name: "x".repeat(81) })).toBeNull();
    expect(
      validateRegistration({
        redirect_uris: [
          "http://127.0.0.1:1455/auth/callback",
          "http://127.0.0.1:1455/auth/callback",
        ],
      }),
    ).toBeNull();
    expect(
      validateRegistration({ redirect_uris: ["http://localhost:3333/callback*"] }),
    ).toBeNull();
  });
});

describe("MCP OAuth malformed request handling", () => {
  it("rejects duplicate token parameters before touching state", async () => {
    const req = new NextRequest("https://xushilu.com/oauth/token", {
      method: "POST",
      headers: { "content-type": "application/x-www-form-urlencoded" },
      body: "grant_type=authorization_code&grant_type=refresh_token",
    });
    const res = await handleToken(req);
    const body = (await res.json()) as { error?: string };
    expect(res.status).toBe(400);
    expect(body.error).toBe("invalid_request");
    expect(res.headers.get("cache-control")).toContain("no-store");
  });

  it("rejects unsupported grants, oversized bodies, and mismatched Origin", async () => {
    const unsupported = await handleToken(
      new NextRequest("https://xushilu.com/oauth/token", {
        method: "POST",
        headers: { "content-type": "application/x-www-form-urlencoded" },
        body: "grant_type=password",
      }),
    );
    expect(unsupported.status).toBe(400);
    expect(((await unsupported.json()) as { error?: string }).error).toBe(
      "unsupported_grant_type",
    );

    const oversized = await handleToken(
      new NextRequest("https://xushilu.com/oauth/token", {
        method: "POST",
        headers: { "content-type": "application/x-www-form-urlencoded" },
        body: `grant_type=authorization_code&code=${"a".repeat(9000)}`,
      }),
    );
    expect(oversized.status).toBe(413);

    const badOrigin = await handleToken(
      new NextRequest("https://xushilu.com/oauth/token", {
        method: "POST",
        headers: {
          "content-type": "application/x-www-form-urlencoded",
          origin: "https://evil.example",
        },
        body: "grant_type=authorization_code",
      }),
    );
    expect(badOrigin.status).toBe(403);
  });

  it("rejects malformed DCR, invalid callbacks, and duplicate authorize args", async () => {
    const badDcr = await handleRegister(
      new NextRequest("https://xushilu.com/oauth/register", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ redirect_uris: ["https://evil.example/cb"], client_name: "x" }),
      }),
    );
    expect(badDcr.status).toBe(400);
    expect(((await badDcr.json()) as { error?: string }).error).toBe("invalid_client_metadata");

    const duplicate = await handleAuthorizeGet(
      new NextRequest(
        "https://xushilu.com/oauth/authorize?client_id=a&client_id=b",
      ),
    );
    expect(duplicate.status).toBe(400);
    expect(duplicate.headers.get("content-security-policy")).toContain("frame-ancestors 'none'");
    expect(duplicate.headers.get("x-frame-options")).toBe("DENY");

    const badResource = await handleAuthorizeGet(
      new NextRequest(
        "https://xushilu.com/oauth/authorize?response_type=code&client_id=bp_mcp_client_0123456789abcdef0123456789abcdef&redirect_uri=http%3A%2F%2Flocalhost%3A3333%2Fcallback&state=s&code_challenge=abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQ&code_challenge_method=S256&resource=https%3A%2F%2Fevil.example%2Fmcp",
      ),
    );
    expect(badResource.status).toBe(400);
  });
});

function integrationDatabaseAllowed(): boolean {
  if (process.env.BP_OAUTH_INTEGRATION !== "1") return false;
  try {
    const url = new URL(process.env.DATABASE_URL || "");
    if (url.protocol !== "postgres:" && url.protocol !== "postgresql:") return false;
    if (!["localhost", "127.0.0.1", "[::1]"].includes(url.hostname.toLowerCase())) return false;
    const db = decodeURIComponent(url.pathname.replace(/^\/+/, ""));
    return /^bp_next(?:_|$)/.test(db);
  } catch {
    return false;
  }
}

function hiddenValue(page: string, name: string): string {
  const match = new RegExp(`name="${name}" value="([^"]+)"`).exec(page);
  return match?.[1] ?? "";
}

function extractCookie(res: NextResponse, name: string): string {
  const headers = res.headers as Headers & { getSetCookie?: () => string[] };
  const lines = headers.getSetCookie
    ? headers.getSetCookie()
    : [res.headers.get("set-cookie") || ""].filter(Boolean);
  for (const line of lines) {
    const first = (line.split(";")[0] || "").trim();
    if (first.startsWith(`${name}=`)) return first.slice(name.length + 1);
  }
  return "";
}

interface TokenResponse {
  access_token: string;
  refresh_token?: string;
  scope?: string;
}
interface ClientResponse {
  client_id?: string;
}

const runIntegration = integrationDatabaseAllowed();
const describeIntegration = runIntegration ? describe : describe.skip;

describeIntegration("MCP OAuth AS integration (guarded localhost bp_next*)", () => {
  const githubId = 8_000_000_000 + (process.pid % 1_000_000);
  const login = "oauth-integration-user";
  const redirectUri = "http://127.0.0.1:1455/auth/callback";
  const baseOrigin = (() => {
    const raw = process.env.BP_SITE_URL?.trim();
    if (raw) {
      const valid = validateOAuthOrigin(raw);
      if (valid) return valid;
    }
    return "http://localhost:3000";
  })();
  const resource = mcpResourceForOrigin(baseOrigin);
  let clientId = "";
  let browserCookie = "";
  let sessionCookie = "";
  let bffCookie = "";

  const tokenCall = async (fields: Record<string, string>): Promise<NextResponse> =>
    handleToken(
      new NextRequest(new URL("/oauth/token", baseOrigin), {
        method: "POST",
        headers: { "content-type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams(fields).toString(),
      }),
    );

  beforeAll(async () => {
    await pool.query("DELETE FROM bp_api_token WHERE github_id = $1", [githubId]);
    await pool.query("DELETE FROM bp_github_user WHERE github_id = $1", [githubId]);
    await pool.query(
      `INSERT INTO bp_github_user
         (github_id, login, github_created_at, public_repos, recent_public_events,
          is_eligible, eligibility_reason, last_checked_at)
       VALUES ($1, $2, $3, 1, 1, true, 'integration test', now())`,
      [githubId, login, new Date(Date.now() - 365 * 86_400_000)],
    );
    sessionCookie = `${GITHUB_SESSION_COOKIE}=${await signGitHubSessionCookie(githubId, login)}`;
    bffCookie = `${BFF_SIG_COOKIE}=${await signBffCookie()}`;
  });

  afterAll(async () => {
    try {
      await pool.query("DELETE FROM bp_api_token WHERE github_id = $1", [githubId]);
      if (clientId) {
        await pool.query("DELETE FROM bp_oauth_client WHERE client_id = $1", [clientId]);
      }
      await pool.query("DELETE FROM bp_github_user WHERE github_id = $1", [githubId]);
    } catch {
      /* integration cleanup best effort */
    }
  });

  it("runs consent, code exchange, code replay rejection, and refresh reuse detection", async () => {
    const registration = await handleRegister(
      new NextRequest(new URL("/oauth/register", baseOrigin), {
        method: "POST",
        headers: { "content-type": "application/json", origin: baseOrigin },
        body: JSON.stringify({
          client_name: "Codex CLI Test",
          redirect_uris: [redirectUri],
          grant_types: ["authorization_code", "refresh_token"],
          response_types: ["code"],
          token_endpoint_auth_method: "none",
          scope: OAUTH_SCOPE,
        }),
      }),
    );
    expect(registration.status).toBe(201);
    const clientBody = (await registration.json()) as ClientResponse;
    clientId = clientBody.client_id || "";
    expect(clientId).toMatch(/^bp_mcp_client_[0-9a-f]{32}$/);

    const verifier = randomBytes(48).toString("base64url");
    const challenge = pkceChallengeS256(verifier);
    const state = randomBytes(16).toString("hex");
    const authorizeUrl = new URL("/oauth/authorize", baseOrigin);
    authorizeUrl.searchParams.set("response_type", "code");
    authorizeUrl.searchParams.set("client_id", clientId);
    authorizeUrl.searchParams.set("redirect_uri", redirectUri);
    authorizeUrl.searchParams.set("scope", OAUTH_SCOPE);
    authorizeUrl.searchParams.set("state", state);
    authorizeUrl.searchParams.set("code_challenge", challenge);
    authorizeUrl.searchParams.set("code_challenge_method", "S256");
    authorizeUrl.searchParams.set("resource", resource);

    const authorizeRes = await handleAuthorizeGet(
      new NextRequest(authorizeUrl, {
        headers: { cookie: `${sessionCookie}; ${bffCookie}` },
      }),
    );
    expect(authorizeRes.status).toBe(200);
    const page = await authorizeRes.text();
    const requestId = hiddenValue(page, "request");
    const csrf = hiddenValue(page, "csrf");
    expect(requestId).toMatch(/^[A-Za-z0-9_-]{43}$/);
    expect(csrf).toMatch(/^[A-Za-z0-9_-]{43}$/);
    browserCookie = extractCookie(authorizeRes, OAUTH_BROWSER_COOKIE);
    expect(browserCookie).toMatch(/^[A-Za-z0-9_-]{43}$/);

    const consent = await handleAuthorizePost(
      new NextRequest(new URL("/oauth/authorize", baseOrigin), {
        method: "POST",
        headers: {
          "content-type": "application/x-www-form-urlencoded",
          origin: baseOrigin,
          "sec-fetch-site": "same-origin",
          cookie: `${sessionCookie}; ${bffCookie}; ${OAUTH_BROWSER_COOKIE}=${browserCookie}`,
        },
        body: new URLSearchParams({ request: requestId, csrf, decision: "approve" }).toString(),
      }),
    );
    expect(consent.status).toBe(303);
    const location = consent.headers.get("location") || "";
    const redirect = new URL(location);
    expect(`${redirect.origin}${redirect.pathname}`).toBe(redirectUri);
    expect(redirect.searchParams.get("state")).toBe(state);
    expect(redirect.searchParams.get("iss")).toBe(baseOrigin);
    const code = redirect.searchParams.get("code") || "";
    expect(code).toMatch(/^[A-Za-z0-9_-]{43}$/);

    const exchangeFields = {
      grant_type: "authorization_code",
      code,
      redirect_uri: redirectUri,
      client_id: clientId,
      code_verifier: verifier,
      resource,
    };
    const exchange = await tokenCall(exchangeFields);
    expect(exchange.status).toBe(200);
    const tokens = (await exchange.json()) as TokenResponse;
    expect(tokens.access_token).toMatch(/^bp_mcp_[0-9a-f]{32}$/);
    expect(tokens.refresh_token).toMatch(/^bp_mcp_r_[0-9a-f]{64}$/);
    expect(tokens.scope).toBe(OAUTH_SCOPE);

    const verified = await verifyApiToken(tokens.access_token);
    expect(verified.token?.scheme).toBe("mcp");
    expect(verified.token?.scopes).toEqual([...MCP_REQUIRED_SCOPES]);

    const replay = await tokenCall(exchangeFields);
    expect(replay.status).toBe(400);
    expect(((await replay.json()) as { error?: string }).error).toBe("invalid_grant");

    const refreshed = await tokenCall({
      grant_type: "refresh_token",
      refresh_token: tokens.refresh_token || "",
      client_id: clientId,
      resource,
    });
    expect(refreshed.status).toBe(200);
    const nextTokens = (await refreshed.json()) as TokenResponse;
    expect(nextTokens.refresh_token).not.toBe(tokens.refresh_token);

    const reuse = await tokenCall({
      grant_type: "refresh_token",
      refresh_token: tokens.refresh_token || "",
      client_id: clientId,
      resource,
    });
    expect(reuse.status).toBe(400);
    expect(((await reuse.json()) as { error?: string }).error).toBe("invalid_grant");

    const revoked = await pool.query<{ revoked_at: Date | null }>(
      `SELECT revoked_at FROM bp_api_token WHERE prefix = $1 AND token_hash = $2`,
      [nextTokens.access_token.slice(7, 15), hashApiToken(nextTokens.access_token)],
    );
    expect(revoked.rows[0]?.revoked_at).not.toBeNull();

    const deadFamily = await tokenCall({
      grant_type: "refresh_token",
      refresh_token: nextTokens.refresh_token || "",
      client_id: clientId,
      resource,
    });
    expect(deadFamily.status).toBe(400);
  });
});
