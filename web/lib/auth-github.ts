import { randomBytes } from "node:crypto";
import { and, desc, eq, isNull } from "drizzle-orm";
import { NextRequest, NextResponse } from "next/server";
import { db } from "@/lib/db";
import { bpApiToken, bpGithubUser } from "@/lib/db/schema";
import { hashApiToken, readDailyQuotaUsage } from "@/lib/bff/api-token";
import {
  randomHex,
  signPayloadToken,
  verifyPayloadToken,
} from "@/lib/bff/crypto-sig";

export const GITHUB_SESSION_COOKIE = "bp_gh_session";
export const GITHUB_STATE_COOKIE = "bp_gh_oauth_state";
export const MIN_GITHUB_AGE_DAYS = 90;
export const MAX_MCP_TOKENS_PER_USER = 2;
export const MCP_DAILY_QUOTA = 100;

export interface GitHubEligibilityResult {
  eligible: boolean;
  accountAgeDays: number;
  publicRepos: number;
  recentPublicEvents: number;
  reason: string;
}

export interface GitHubSessionClaims {
  githubId: number;
  login: string;
  exp: number;
}

export function getGitHubOAuthConfig() {
  const clientId = process.env.BP_GITHUB_CLIENT_ID?.trim() || "";
  const clientSecret = process.env.BP_GITHUB_CLIENT_SECRET?.trim() || "";
  const siteUrl = (process.env.BP_SITE_URL?.trim() || "").replace(/\/+$/, "");
  return {
    configured: Boolean(clientId && clientSecret),
    clientId,
    clientSecret,
    siteUrl,
  };
}

export function resolveSiteOrigin(request: NextRequest): string {
  const { siteUrl } = getGitHubOAuthConfig();
  if (siteUrl) return siteUrl;
  const proto =
    request.headers.get("x-forwarded-proto") ||
    request.nextUrl.protocol.replace(":", "") ||
    "http";
  const host =
    request.headers.get("x-forwarded-host") ||
    request.headers.get("host") ||
    request.nextUrl.host;
  return `${proto}://${host}`;
}

export function evaluateGitHubEligibility(input: {
  createdAt: Date | string;
  publicRepos: number;
  recentPublicEvents: number;
  now?: Date;
}): GitHubEligibilityResult {
  const now = input.now ?? new Date();
  const created =
    input.createdAt instanceof Date
      ? input.createdAt
      : new Date(input.createdAt);
  const ageMs = Math.max(0, now.getTime() - created.getTime());
  const accountAgeDays = Number.isFinite(ageMs)
    ? Math.floor(ageMs / 86_400_000)
    : 0;
  const publicRepos = Math.max(0, Math.trunc(input.publicRepos || 0));
  const recentPublicEvents = Math.max(
    0,
    Math.trunc(input.recentPublicEvents || 0),
  );

  const ageOk = accountAgeDays >= MIN_GITHUB_AGE_DAYS;
  const activityOk = publicRepos >= 1 || recentPublicEvents >= 1;
  const eligible = ageOk && activityOk;

  if (eligible) {
    return {
      eligible: true,
      accountAgeDays,
      publicRepos,
      recentPublicEvents,
      reason: `已通过校验（注册 ${accountAgeDays} 天，公开仓库 ${publicRepos} 个，近期公开活动 ${recentPublicEvents} 条）`,
    };
  }

  const failures: string[] = [];
  if (!ageOk) {
    failures.push(
      `GitHub 账号注册时间需满 ${MIN_GITHUB_AGE_DAYS} 天（当前仅 ${accountAgeDays} 天）`,
    );
  }
  if (!activityOk) {
    failures.push("账号需至少包含 1 个公开仓库或 1 条近期公开活动记录");
  }
  return {
    eligible: false,
    accountAgeDays,
    publicRepos,
    recentPublicEvents,
    reason: `暂不符合 MCP 接入条件：${failures.join("；")}（用于防止空号与机器号刷量）。`,
  };
}

export async function createOAuthStateCookieValue(
  returnTo = "/mcp",
): Promise<{ state: string; cookieVal: string }> {
  const state = randomHex(16);
  const cookieVal = await signPayloadToken(
    {
      state,
      returnTo,
      exp: Math.floor(Date.now() / 1000) + 600,
    },
    "bp-gh-state:v1",
  );
  return { state, cookieVal };
}

export async function verifyOAuthState(
  cookieVal: string | undefined,
  stateParam: string | null,
): Promise<{ valid: boolean; returnTo: string }> {
  if (!cookieVal || !stateParam) return { valid: false, returnTo: "/mcp" };
  const payload = await verifyPayloadToken<{
    state?: string;
    returnTo?: string;
  }>(cookieVal, "bp-gh-state:v1");
  if (!payload || payload.state !== stateParam) {
    return { valid: false, returnTo: "/mcp" };
  }
  const rt =
    typeof payload.returnTo === "string" && payload.returnTo.startsWith("/")
      ? payload.returnTo
      : "/mcp";
  return { valid: true, returnTo: rt };
}

export async function signGitHubSessionCookie(
  githubId: number,
  login: string,
): Promise<string> {
  return signPayloadToken(
    {
      githubId,
      login,
      exp: Math.floor(Date.now() / 1000) + 7 * 24 * 60 * 60,
    },
    "bp-gh-session:v1",
  );
}

export async function readGitHubSession(
  request: NextRequest,
): Promise<GitHubSessionClaims | null> {
  const raw = request.cookies.get(GITHUB_SESSION_COOKIE)?.value;
  if (!raw) return null;
  const payload = await verifyPayloadToken<{
    githubId?: number;
    login?: string;
    exp?: number;
  }>(raw, "bp-gh-session:v1");
  if (!payload || typeof payload.githubId !== "number" || !payload.login) {
    return null;
  }
  return {
    githubId: payload.githubId,
    login: payload.login,
    exp: payload.exp ?? 0,
  };
}

export function attachGitHubSessionCookie(
  response: NextResponse,
  cookieVal: string,
): void {
  response.cookies.set(GITHUB_SESSION_COOKIE, cookieVal, {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production",
    path: "/",
    maxAge: 7 * 24 * 60 * 60,
  });
}

export function clearGitHubSessionCookie(response: NextResponse): void {
  response.cookies.delete(GITHUB_SESSION_COOKIE);
}

export async function exchangeGitHubOAuthCode(
  code: string,
  redirectUri: string,
): Promise<string> {
  const { clientId, clientSecret } = getGitHubOAuthConfig();
  const res = await fetch("https://github.com/login/oauth/access_token", {
    method: "POST",
    headers: {
      Accept: "application/json",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      client_id: clientId,
      client_secret: clientSecret,
      code,
      redirect_uri: redirectUri,
    }),
    signal: AbortSignal.timeout(10_000),
  });
  const data = (await res.json().catch(() => ({}))) as {
    access_token?: string;
    error_description?: string;
    error?: string;
  };
  if (!res.ok || !data.access_token) {
    throw new Error(
      data.error_description || data.error || "GitHub OAuth 换取令牌失败",
    );
  }
  return data.access_token;
}

export async function fetchGitHubProfileAndEvents(accessToken: string) {
  const headers = {
    Authorization: `Bearer ${accessToken}`,
    Accept: "application/vnd.github+json",
    "User-Agent": "Balanced-Portfolio-MCP",
  };
  const userRes = await fetch("https://api.github.com/user", {
    headers,
    signal: AbortSignal.timeout(10_000),
  });
  if (!userRes.ok) {
    throw new Error(`获取 GitHub 用户信息失败 (${userRes.status})`);
  }
  const user = (await userRes.json()) as {
    id: number;
    login: string;
    avatar_url?: string;
    html_url?: string;
    created_at: string;
    public_repos?: number;
  };

  let recentPublicEvents = 0;
  try {
    const eventsRes = await fetch(
      `https://api.github.com/users/${encodeURIComponent(user.login)}/events/public?per_page=30`,
      { headers, signal: AbortSignal.timeout(8_000) },
    );
    if (eventsRes.ok) {
      const events = (await eventsRes.json().catch(() => [])) as unknown[];
      if (Array.isArray(events)) {
        recentPublicEvents = events.length;
      }
    }
  } catch {
    /* 若公开事件拉取超时，回退到 /user/events/public 或仅按 public_repos 判定 */
  }

  const eligibility = evaluateGitHubEligibility({
    createdAt: user.created_at,
    publicRepos: user.public_repos ?? 0,
    recentPublicEvents,
  });

  return {
    githubId: user.id,
    login: user.login,
    avatarUrl: user.avatar_url ?? null,
    htmlUrl: user.html_url ?? null,
    githubCreatedAt: new Date(user.created_at),
    publicRepos: user.public_repos ?? 0,
    recentPublicEvents,
    eligibility,
  };
}

export async function upsertGitHubUserRecord(profile: {
  githubId: number;
  login: string;
  avatarUrl: string | null;
  htmlUrl: string | null;
  githubCreatedAt: Date;
  publicRepos: number;
  recentPublicEvents: number;
  eligibility: GitHubEligibilityResult;
}) {
  await db
    .insert(bpGithubUser)
    .values({
      githubId: profile.githubId,
      login: profile.login,
      avatarUrl: profile.avatarUrl,
      htmlUrl: profile.htmlUrl,
      githubCreatedAt: profile.githubCreatedAt,
      publicRepos: profile.publicRepos,
      recentPublicEvents: profile.recentPublicEvents,
      isEligible: profile.eligibility.eligible,
      eligibilityReason: profile.eligibility.reason,
      lastCheckedAt: new Date(),
    })
    .onConflictDoUpdate({
      target: bpGithubUser.githubId,
      set: {
        login: profile.login,
        avatarUrl: profile.avatarUrl,
        htmlUrl: profile.htmlUrl,
        githubCreatedAt: profile.githubCreatedAt,
        publicRepos: profile.publicRepos,
        recentPublicEvents: profile.recentPublicEvents,
        isEligible: profile.eligibility.eligible,
        eligibilityReason: profile.eligibility.reason,
        lastCheckedAt: new Date(),
      },
    });
}

export async function getGitHubUserOverview(githubId: number) {
  const rows = await db
    .select()
    .from(bpGithubUser)
    .where(eq(bpGithubUser.githubId, githubId))
    .limit(1);
  const user = rows[0];
  if (!user) return null;

  const quota = await readDailyQuotaUsage(`gh:${githubId}`, MCP_DAILY_QUOTA);
  const tokens = await listMcpTokensForGitHubUser(githubId);

  const accountAgeDays = Math.floor(
    Math.max(0, Date.now() - user.githubCreatedAt.getTime()) / 86_400_000,
  );

  return {
    user: {
      github_id: user.githubId,
      login: user.login,
      avatar_url: user.avatarUrl,
      html_url: user.htmlUrl,
      github_created_at: user.githubCreatedAt.toISOString(),
      account_age_days: accountAgeDays,
      public_repos: user.publicRepos,
      recent_public_events: user.recentPublicEvents,
      is_eligible: user.isEligible,
      eligibility_reason: user.eligibilityReason,
    },
    quota,
    tokens,
  };
}

export async function listMcpTokensForGitHubUser(githubId: number) {
  const rows = await db
    .select({
      tokenId: bpApiToken.tokenId,
      name: bpApiToken.name,
      prefix: bpApiToken.prefix,
      scopes: bpApiToken.scopes,
      dailyQuota: bpApiToken.dailyQuota,
      lastUsedAt: bpApiToken.lastUsedAt,
      revokedAt: bpApiToken.revokedAt,
      createdAt: bpApiToken.createdAt,
    })
    .from(bpApiToken)
    .where(eq(bpApiToken.githubId, githubId))
    .orderBy(desc(bpApiToken.createdAt));

  return rows.map((r) => ({
    token_id: r.tokenId,
    name: r.name,
    prefix: r.prefix.trim(),
    scopes: r.scopes,
    daily_quota: r.dailyQuota,
    last_used_at: r.lastUsedAt ? r.lastUsedAt.toISOString() : null,
    revoked_at: r.revokedAt ? r.revokedAt.toISOString() : null,
    created_at: r.createdAt.toISOString(),
  }));
}

export async function createMcpTokenForGitHubUser(
  githubId: number,
  rawName: string,
): Promise<{
  ok: boolean;
  status: number;
  error?: string;
  token?: {
    token_id: string;
    name: string;
    prefix: string;
    plain_text: string;
    daily_quota: number;
    scopes: string[];
  };
}> {
  const userRows = await db
    .select({
      isEligible: bpGithubUser.isEligible,
      eligibilityReason: bpGithubUser.eligibilityReason,
    })
    .from(bpGithubUser)
    .where(eq(bpGithubUser.githubId, githubId))
    .limit(1);

  const ghUser = userRows[0];
  if (!ghUser) {
    return { ok: false, status: 401, error: "GitHub 账号信息不存在，请重新登录" };
  }
  if (!ghUser.isEligible) {
    return {
      ok: false,
      status: 403,
      error:
        ghUser.eligibilityReason ||
        "GitHub 账号注册时间需满 90 天且包含公开活动记录方可创建 MCP Token",
    };
  }

  const activeTokens = await db
    .select({ tokenId: bpApiToken.tokenId })
    .from(bpApiToken)
    .where(
      and(eq(bpApiToken.githubId, githubId), isNull(bpApiToken.revokedAt)),
    );

  if (activeTokens.length >= MAX_MCP_TOKENS_PER_USER) {
    return {
      ok: false,
      status: 400,
      error: `每个 GitHub 账号最多保留 ${MAX_MCP_TOKENS_PER_USER} 个有效 MCP Token，请先撤销旧 Token`,
    };
  }

  const name = rawName.trim().slice(0, 60) || "MCP Research Token";
  const secretHex = randomBytes(16).toString("hex");
  const plainText = `bp_mcp_${secretHex}`;
  const prefix = secretHex.slice(0, 8);
  const tokenHash = hashApiToken(plainText);
  const scopes = ["quotes", "valuation", "percentile"];

  const inserted = await db
    .insert(bpApiToken)
    .values({
      name,
      prefix,
      tokenHash,
      scopes,
      githubId,
      dailyQuota: MCP_DAILY_QUOTA,
    })
    .returning({ tokenId: bpApiToken.tokenId });

  return {
    ok: true,
    status: 201,
    token: {
      token_id: inserted[0]!.tokenId,
      name,
      prefix,
      plain_text: plainText,
      daily_quota: MCP_DAILY_QUOTA,
      scopes,
    },
  };
}

export async function revokeMcpTokenForGitHubUser(
  githubId: number,
  tokenId: string,
): Promise<boolean> {
  const res = await db
    .update(bpApiToken)
    .set({ revokedAt: new Date() })
    .where(
      and(
        eq(bpApiToken.tokenId, tokenId),
        eq(bpApiToken.githubId, githubId),
        isNull(bpApiToken.revokedAt),
      ),
    )
    .returning({ tokenId: bpApiToken.tokenId });
  return res.length > 0;
}
