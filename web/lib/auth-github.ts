import {
  createHash,
  createHmac,
  randomBytes,
  timingSafeEqual,
} from "node:crypto";
import { and, desc, eq, isNull } from "drizzle-orm";
import { NextRequest, NextResponse } from "next/server";
import { db } from "@/lib/db";
import { bpApiToken, bpGithubUser } from "@/lib/db/schema";
import { hashApiToken } from "@/lib/bff/api-token";

export const GITHUB_SESSION_COOKIE = "bp_gh_session";
export const GITHUB_STATE_COOKIE = "bp_gh_oauth_state";
export const GITHUB_PKCE_COOKIE = "bp_gh_oauth_pkce";
export const MIN_GITHUB_AGE_DAYS = 90;
export const MAX_MCP_TOKENS_PER_USER = 2;
export const MCP_DAILY_QUOTA = 100;
export const MCP_TOKEN_TTL_DAYS = 90;
export const GITHUB_ELIGIBILITY_STALE_MS = 24 * 60 * 60 * 1000;
export const GITHUB_OAUTH_STATE_TTL_SEC = 600;
export const GITHUB_SESSION_TTL_SEC = 7 * 24 * 60 * 60;

const GITHUB_OAUTH_COOKIE_PATH = "/api/auth/github";
const PRODUCTION_SITE_ORIGIN = "https://xushilu.com";
const GITHUB_API_ORIGIN = "https://api.github.com";
const GITHUB_OAUTH_AUTHORIZE_URL = "https://github.com/login/oauth/authorize";
const GITHUB_OAUTH_TOKEN_URL = "https://github.com/login/oauth/access_token";
const MCP_TOKEN_SCOPES: string[] = ["quotes", "valuation", "percentile"];
const SIGNING_SECRET_MIN_LENGTH = 32;
const DEFAULT_RETURN_TO = "/mcp";

const MEANINGFUL_EVENT_TYPES = new Set([
  "PushEvent",
  "PullRequestEvent",
  "IssuesEvent",
  "IssueCommentEvent",
  "PullRequestReviewEvent",
  "PullRequestReviewCommentEvent",
  "CreateEvent",
  "ReleaseEvent",
  "CommitCommentEvent",
  "DiscussionEvent",
]);

declare global {
  // eslint-disable-next-line no-var
  var __bpGithubAuthEphemeralSecret: string | undefined;
}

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
  issuedAt?: number;
  sessionId?: string;
}

export interface GitHubProfileData {
  githubId: number;
  login: string;
  avatarUrl: string | null;
  htmlUrl: string | null;
  githubCreatedAt: Date;
  publicRepos: number;
  recentPublicEvents: number;
  accountType: string;
  eligibility: GitHubEligibilityResult;
}

function isProduction(): boolean {
  return process.env.NODE_ENV === "production";
}

function getEnvSiteOrigin(): string | null {
  const raw = process.env.BP_SITE_URL?.trim();
  if (!raw) return null;
  try {
    const url = new URL(raw);
    if (url.protocol !== "http:" && url.protocol !== "https:") return null;
    if (url.username || url.password) return null;
    return url.origin;
  } catch {
    return null;
  }
}

export function getGitHubOAuthConfig() {
  const clientId = process.env.BP_GITHUB_CLIENT_ID?.trim() || "";
  const clientSecret = process.env.BP_GITHUB_CLIENT_SECRET?.trim() || "";
  const siteUrl =
    getEnvSiteOrigin() ?? (isProduction() ? PRODUCTION_SITE_ORIGIN : "");
  return {
    configured: Boolean(clientId && clientSecret),
    clientId,
    clientSecret,
    siteUrl,
  };
}

/**
 * 解析站点源：生产环境只信任 BP_SITE_URL，未配置时固定回退
 * https://xushilu.com，绝不信任 X-Forwarded-Host / X-Forwarded-Proto。
 */
export function resolveSiteOrigin(request: NextRequest): string {
  const envOrigin = getEnvSiteOrigin();
  if (envOrigin) return envOrigin;
  if (isProduction()) return PRODUCTION_SITE_ORIGIN;
  try {
    const origin = request.nextUrl?.origin;
    if (origin && /^https?:\/\//i.test(origin)) return origin;
  } catch {
    /* ignore */
  }
  return "http://localhost:3000";
}

export function applyNoStore(response: NextResponse): NextResponse {
  response.headers.set(
    "Cache-Control",
    "no-store, no-cache, must-revalidate, max-age=0",
  );
  response.headers.set("Pragma", "no-cache");
  response.headers.set("Expires", "0");
  return response;
}

function useSecureCookies(): boolean {
  if (isProduction()) return true;
  const envOrigin = getEnvSiteOrigin();
  return Boolean(envOrigin && envOrigin.startsWith("https://"));
}

function getSigningSecret(): string {
  const configured =
    process.env.BP_GITHUB_SESSION_SECRET?.trim() ||
    process.env.BP_BFF_SECRET?.trim() ||
    process.env.BP_JWT_SECRET?.trim() ||
    "";
  if (configured) {
    if (isProduction() && configured.length < SIGNING_SECRET_MIN_LENGTH) {
      throw new Error("GitHub OAuth signing secret is too short");
    }
    return configured;
  }
  if (isProduction()) {
    throw new Error("GitHub OAuth signing secret is not configured");
  }
  if (!globalThis.__bpGithubAuthEphemeralSecret) {
    globalThis.__bpGithubAuthEphemeralSecret = randomBytes(32).toString("hex");
  }
  return globalThis.__bpGithubAuthEphemeralSecret;
}

function hmacHex(payload: string, domain: string, secret: string): string {
  return createHmac("sha256", secret)
    .update(`${domain}:${payload}`, "utf8")
    .digest("hex");
}

function safeEqualStrings(a: string, b: string): boolean {
  const ba = Buffer.from(a, "utf8");
  const bb = Buffer.from(b, "utf8");
  if (ba.length !== bb.length || ba.length === 0) return false;
  return timingSafeEqual(ba, bb);
}

async function signPayload(
  payload: Record<string, unknown>,
  domain: string,
): Promise<string> {
  const b64 = Buffer.from(JSON.stringify(payload), "utf8").toString("base64url");
  const sig = hmacHex(b64, domain, getSigningSecret());
  return `${b64}.${sig}`;
}

function verifySignedPayload<T extends Record<string, unknown>>(
  raw: string | undefined | null,
  domain: string,
): { payload: T; nowSec: number } | null {
  if (!raw) return null;
  const dot = raw.lastIndexOf(".");
  if (dot <= 0 || dot === raw.length - 1) return null;
  const b64 = raw.slice(0, dot);
  const sig = raw.slice(dot + 1);

  let secret: string;
  try {
    secret = getSigningSecret();
  } catch {
    return null;
  }
  const expected = hmacHex(b64, domain, secret);
  if (!safeEqualStrings(sig, expected)) return null;

  let parsed: unknown;
  try {
    parsed = JSON.parse(Buffer.from(b64, "base64url").toString("utf8"));
  } catch {
    return null;
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return null;
  }

  const record = parsed as Record<string, unknown>;
  const nowSec = Math.floor(Date.now() / 1000);
  const exp = record.exp;
  const iat = record.iat;
  if (typeof exp !== "number" || !Number.isFinite(exp) || nowSec >= exp) {
    return null;
  }
  if (typeof iat === "number") {
    if (!Number.isFinite(iat) || iat > nowSec + 60) return null;
  }
  return { payload: record as T, nowSec };
}

function sha256Base64Url(value: string): string {
  return createHash("sha256").update(value, "utf8").digest("base64url");
}

function hasUnsafeReturnChars(value: string): boolean {
  return /[\u0000-\u001f\u007f\\]/.test(value);
}

function decodeRepeated(raw: string, times = 2): string | null {
  let current = raw;
  for (let i = 0; i < times; i += 1) {
    let next: string;
    try {
      next = decodeURIComponent(current);
    } catch {
      return null;
    }
    if (next === current) break;
    current = next;
  }
  return current;
}

/**
 * 只允许站内安全路径：
 * - /mcp（可带安全查询参数，兼容 /mcp?tab=tokens）
 * - /oauth/authorize?request=<url-safe opaque value>
 * 拒绝 //、反斜杠、控制字符、重复编码、协议地址与开放重定向技巧。
 */
export function sanitizeReturnTo(raw: unknown): string {
  if (typeof raw !== "string") return DEFAULT_RETURN_TO;
  const value = raw.trim();
  if (!value || value.length > 4096) return DEFAULT_RETURN_TO;
  if (!value.startsWith("/") || value.startsWith("//")) return DEFAULT_RETURN_TO;
  if (hasUnsafeReturnChars(value)) return DEFAULT_RETURN_TO;

  const decoded = decodeRepeated(value);
  if (!decoded || !decoded.startsWith("/") || decoded.startsWith("//")) {
    return DEFAULT_RETURN_TO;
  }
  if (hasUnsafeReturnChars(decoded) || decoded.includes("#")) {
    return DEFAULT_RETURN_TO;
  }

  let url: URL;
  try {
    url = new URL(decoded, "https://bp.invalid");
  } catch {
    return DEFAULT_RETURN_TO;
  }
  if (
    url.origin !== "https://bp.invalid" ||
    url.username ||
    url.password
  ) {
    return DEFAULT_RETURN_TO;
  }

  if (url.pathname === "/mcp") {
    for (const [key, val] of url.searchParams.entries()) {
      if (hasUnsafeReturnChars(key) || hasUnsafeReturnChars(val)) {
        return DEFAULT_RETURN_TO;
      }
      if (
        key.startsWith("//") ||
        val.startsWith("//") ||
        val.includes("//") ||
        val.includes("://")
      ) {
        return DEFAULT_RETURN_TO;
      }
    }
    return `${url.pathname}${url.search}` || DEFAULT_RETURN_TO;
  }

  if (url.pathname === "/oauth/authorize") {
    const entries = Array.from(url.searchParams.entries());
    if (entries.length !== 1 || entries[0]?.[0] !== "request") {
      return DEFAULT_RETURN_TO;
    }
    const requestValue = entries[0][1];
    if (!/^[A-Za-z0-9._~-]{1,2048}$/.test(requestValue)) {
      return DEFAULT_RETURN_TO;
    }
    return `/oauth/authorize?request=${requestValue}`;
  }

  return DEFAULT_RETURN_TO;
}

/**
 * 站内变异请求（POST/DELETE 等）的同源校验。
 * 生产环境要求 Origin（或 Referer）与 resolveSiteOrigin 完全一致；
 * 不信任转发头，也不接受 same-site / cross-site。
 */
export function validateMutationOrigin(request: NextRequest): {
  ok: boolean;
  reason?: string;
} {
  const allowedOrigin = resolveSiteOrigin(request);

  const secFetchSite = request.headers.get("sec-fetch-site")?.trim().toLowerCase();
  if (secFetchSite && secFetchSite !== "same-origin" && secFetchSite !== "none") {
    return { ok: false, reason: "cross_site" };
  }

  const origin = request.headers.get("origin");
  if (origin !== null) {
    if (!origin || origin === "null") {
      return { ok: false, reason: "origin_invalid" };
    }
    try {
      const parsed = new URL(origin);
      if (
        (parsed.protocol !== "http:" && parsed.protocol !== "https:") ||
        parsed.origin !== allowedOrigin
      ) {
        return { ok: false, reason: "origin_mismatch" };
      }
      return { ok: true };
    } catch {
      return { ok: false, reason: "origin_invalid" };
    }
  }

  const referer = request.headers.get("referer");
  if (referer) {
    try {
      const parsed = new URL(referer);
      if (
        (parsed.protocol !== "http:" && parsed.protocol !== "https:") ||
        parsed.origin !== allowedOrigin
      ) {
        return { ok: false, reason: "referer_mismatch" };
      }
      return { ok: true };
    } catch {
      return { ok: false, reason: "referer_invalid" };
    }
  }

  if (isProduction()) return { ok: false, reason: "origin_missing" };
  return { ok: true };
}

export function evaluateGitHubEligibility(input: {
  createdAt: Date | string;
  publicRepos: number;
  recentPublicEvents: number;
  now?: Date;
  accountType?: string;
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
  const publicRepos = Math.max(
    0,
    Math.trunc(Number(input.publicRepos) || 0),
  );
  const recentPublicEvents = Math.max(
    0,
    Math.trunc(Number(input.recentPublicEvents) || 0),
  );
  const accountType =
    typeof input.accountType === "string" && input.accountType.trim()
      ? input.accountType.trim()
      : "User";

  const typeOk = accountType === "User";
  const ageOk = accountAgeDays >= MIN_GITHUB_AGE_DAYS;
  const activityOk = publicRepos >= 1 || recentPublicEvents >= 1;
  const eligible = typeOk && ageOk && activityOk;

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
  if (!typeOk) {
    failures.push("仅支持 GitHub 个人账号（User 类型）");
  }
  if (!ageOk) {
    failures.push(
      `GitHub 账号注册时间需满 ${MIN_GITHUB_AGE_DAYS} 天（当前仅 ${accountAgeDays} 天）`,
    );
  }
  if (!activityOk) {
    failures.push("账号需至少包含 1 个非 Fork 公开仓库或 1 条有意义的公开活动记录");
  }
  return {
    eligible: false,
    accountAgeDays,
    publicRepos,
    recentPublicEvents,
    reason: `暂不符合 MCP 接入条件：${failures.join("；")}（用于防止空号与机器号刷量）。`,
  };
}

const usedStateJtis = new Map<string, number>();

function pruneUsedStateJtis(nowSec: number): void {
  if (usedStateJtis.size < 2000) return;
  for (const [jti, exp] of usedStateJtis) {
    if (exp <= nowSec) usedStateJtis.delete(jti);
  }
}

export async function createOAuthStateCookieValue(
  returnTo = "/mcp",
): Promise<{
  state: string;
  cookieVal: string;
  codeVerifier: string;
  codeChallenge: string;
  pkceCookieVal: string;
}> {
  const nowSec = Math.floor(Date.now() / 1000);
  const state = randomBytes(24).toString("hex");
  const codeVerifier = randomBytes(48).toString("base64url");
  const codeChallenge = sha256Base64Url(codeVerifier);
  const safeReturnTo = sanitizeReturnTo(returnTo);
  const expires = nowSec + GITHUB_OAUTH_STATE_TTL_SEC;

  const statePayload = {
    v: 1,
    typ: "gh_oauth_state",
    state,
    returnTo: safeReturnTo,
    codeChallenge,
    iat: nowSec,
    exp: expires,
    jti: randomBytes(16).toString("hex"),
  };
  const pkcePayload = {
    v: 1,
    typ: "gh_oauth_pkce",
    state,
    codeVerifier,
    iat: nowSec,
    exp: expires,
    jti: randomBytes(16).toString("hex"),
  };

  const [cookieVal, pkceCookieVal] = await Promise.all([
    signPayload(statePayload, "bp-gh-state:v2"),
    signPayload(pkcePayload, "bp-gh-pkce:v1"),
  ]);

  return { state, cookieVal, codeVerifier, codeChallenge, pkceCookieVal };
}

export async function verifyOAuthState(
  cookieVal: string | undefined,
  stateParam: string | null,
): Promise<{ valid: boolean; returnTo: string; codeChallenge?: string }> {
  if (!cookieVal || !stateParam) {
    return { valid: false, returnTo: DEFAULT_RETURN_TO };
  }
  const verified = verifySignedPayload<Record<string, unknown>>(
    cookieVal,
    "bp-gh-state:v2",
  );
  if (!verified) return { valid: false, returnTo: DEFAULT_RETURN_TO };

  const payload = verified.payload;
  if (payload.typ !== "gh_oauth_state") {
    return { valid: false, returnTo: DEFAULT_RETURN_TO };
  }
  if (
    typeof payload.state !== "string" ||
    payload.state.length === 0 ||
    !safeEqualStrings(payload.state, stateParam)
  ) {
    return { valid: false, returnTo: DEFAULT_RETURN_TO };
  }
  if (typeof payload.jti !== "string" || payload.jti.length < 8) {
    return { valid: false, returnTo: DEFAULT_RETURN_TO };
  }

  const exp = typeof payload.exp === "number" ? payload.exp : 0;
  pruneUsedStateJtis(verified.nowSec);
  if (usedStateJtis.has(payload.jti)) {
    return { valid: false, returnTo: DEFAULT_RETURN_TO };
  }
  usedStateJtis.set(payload.jti, exp);

  return {
    valid: true,
    returnTo: sanitizeReturnTo(payload.returnTo),
    ...(typeof payload.codeChallenge === "string" && payload.codeChallenge
      ? { codeChallenge: payload.codeChallenge }
      : {}),
  };
}

export async function verifyOAuthPkceCookie(
  pkceCookieVal: string | undefined,
  stateParam: string,
  codeChallenge: string,
): Promise<{ valid: boolean; codeVerifier?: string }> {
  if (!pkceCookieVal || !stateParam || !codeChallenge) {
    return { valid: false };
  }
  const verified = verifySignedPayload<Record<string, unknown>>(
    pkceCookieVal,
    "bp-gh-pkce:v1",
  );
  if (!verified) return { valid: false };

  const payload = verified.payload;
  if (payload.typ !== "gh_oauth_pkce") return { valid: false };
  if (
    typeof payload.state !== "string" ||
    !safeEqualStrings(payload.state, stateParam)
  ) {
    return { valid: false };
  }
  if (
    typeof payload.codeVerifier !== "string" ||
    payload.codeVerifier.length < 43 ||
    payload.codeVerifier.length > 128
  ) {
    return { valid: false };
  }
  const computedChallenge = sha256Base64Url(payload.codeVerifier);
  if (!safeEqualStrings(computedChallenge, codeChallenge)) {
    return { valid: false };
  }
  return { valid: true, codeVerifier: payload.codeVerifier };
}

function oauthCookieBase() {
  return {
    httpOnly: true,
    sameSite: "lax" as const,
    secure: useSecureCookies(),
    path: GITHUB_OAUTH_COOKIE_PATH,
  };
}

export function attachGitHubOAuthCookies(
  response: NextResponse,
  stateCookieVal: string,
  pkceCookieVal: string,
): void {
  const base = oauthCookieBase();
  response.cookies.set(GITHUB_STATE_COOKIE, stateCookieVal, {
    ...base,
    maxAge: GITHUB_OAUTH_STATE_TTL_SEC,
  });
  response.cookies.set(GITHUB_PKCE_COOKIE, pkceCookieVal, {
    ...base,
    maxAge: GITHUB_OAUTH_STATE_TTL_SEC,
  });
}

export function clearGitHubOAuthCookies(response: NextResponse): void {
  const base = oauthCookieBase();
  response.cookies.set(GITHUB_STATE_COOKIE, "", {
    ...base,
    maxAge: 0,
    expires: new Date(0),
  });
  response.cookies.set(GITHUB_PKCE_COOKIE, "", {
    ...base,
    maxAge: 0,
    expires: new Date(0),
  });
}

export async function signGitHubSessionCookie(
  githubId: number,
  login: string,
): Promise<string> {
  if (
    !Number.isSafeInteger(githubId) ||
    githubId <= 0 ||
    typeof login !== "string" ||
    login.length === 0 ||
    login.length > 100
  ) {
    throw new Error("Invalid GitHub identity");
  }
  const nowSec = Math.floor(Date.now() / 1000);
  return signPayload(
    {
      v: 1,
      typ: "gh_session",
      githubId,
      login,
      iat: nowSec,
      exp: nowSec + GITHUB_SESSION_TTL_SEC,
      jti: randomBytes(16).toString("hex"),
    },
    "bp-gh-session:v2",
  );
}

export async function readGitHubSession(
  request: NextRequest,
): Promise<GitHubSessionClaims | null> {
  const raw = request.cookies.get(GITHUB_SESSION_COOKIE)?.value;
  if (!raw) return null;
  const verified = verifySignedPayload<Record<string, unknown>>(
    raw,
    "bp-gh-session:v2",
  );
  if (!verified) return null;

  const payload = verified.payload;
  if (payload.typ !== "gh_session") return null;
  if (
    typeof payload.githubId !== "number" ||
    !Number.isSafeInteger(payload.githubId) ||
    payload.githubId <= 0
  ) {
    return null;
  }
  if (
    typeof payload.login !== "string" ||
    payload.login.length === 0 ||
    payload.login.length > 100
  ) {
    return null;
  }
  if (
    typeof payload.exp !== "number" ||
    typeof payload.iat !== "number" ||
    payload.iat > payload.exp
  ) {
    return null;
  }
  if (typeof payload.jti !== "string" || payload.jti.length < 8) {
    return null;
  }
  return {
    githubId: payload.githubId,
    login: payload.login,
    exp: payload.exp,
    issuedAt: payload.iat,
    sessionId: payload.jti,
  };
}

export function attachGitHubSessionCookie(
  response: NextResponse,
  cookieVal: string,
): void {
  response.cookies.set(GITHUB_SESSION_COOKIE, cookieVal, {
    httpOnly: true,
    sameSite: "lax",
    secure: useSecureCookies(),
    path: "/",
    maxAge: GITHUB_SESSION_TTL_SEC,
  });
}

export function clearGitHubSessionCookie(response: NextResponse): void {
  response.cookies.set(GITHUB_SESSION_COOKIE, "", {
    httpOnly: true,
    sameSite: "lax",
    secure: useSecureCookies(),
    path: "/",
    maxAge: 0,
    expires: new Date(0),
  });
}

export async function exchangeGitHubOAuthCode(
  code: string,
  redirectUri: string,
  codeVerifier?: string,
): Promise<string> {
  const { clientId, clientSecret, configured } = getGitHubOAuthConfig();
  if (!configured) {
    throw new Error("GitHub OAuth configuration is incomplete");
  }

  const form = new URLSearchParams();
  form.set("client_id", clientId);
  form.set("client_secret", clientSecret);
  form.set("code", code);
  form.set("redirect_uri", redirectUri);
  if (codeVerifier) form.set("code_verifier", codeVerifier);

  let res: Response;
  try {
    res = await fetch(GITHUB_OAUTH_TOKEN_URL, {
      method: "POST",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/x-www-form-urlencoded",
        "User-Agent": "xushilu-mcp-oauth",
      },
      body: form.toString(),
      cache: "no-store",
      signal: AbortSignal.timeout(10_000),
    });
  } catch {
    throw new Error("GitHub OAuth token exchange failed");
  }

  let data: unknown;
  try {
    data = await res.json();
  } catch {
    throw new Error("GitHub OAuth token exchange failed");
  }
  if (!res.ok || !data || typeof data !== "object" || Array.isArray(data)) {
    throw new Error("GitHub OAuth token exchange failed");
  }
  const accessToken = (data as Record<string, unknown>).access_token;
  if (typeof accessToken !== "string" || accessToken.length < 8) {
    throw new Error("GitHub OAuth token exchange failed");
  }
  return accessToken;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  return value as Record<string, unknown>;
}

function safeString(value: unknown, maxLength: number): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > maxLength) return null;
  return trimmed;
}

function safeGithubUrl(value: unknown): string | null {
  if (typeof value !== "string" || !value.trim()) return null;
  try {
    const url = new URL(value);
    if (url.protocol !== "https:") return null;
    if (url.hostname.toLowerCase() !== "github.com") return null;
    if (url.username || url.password) return null;
    return url.toString();
  } catch {
    return null;
  }
}

function safeAvatarUrl(value: unknown): string | null {
  if (typeof value !== "string" || !value.trim()) return null;
  try {
    const url = new URL(value);
    if (url.protocol !== "https:") return null;
    const host = url.hostname.toLowerCase();
    if (host !== "avatars.githubusercontent.com" && host !== "github.com") {
      return null;
    }
    if (url.username || url.password) return null;
    return url.toString();
  } catch {
    return null;
  }
}

function isRealPublicRepo(value: unknown): boolean {
  const repo = asRecord(value);
  if (!repo) return false;
  if (
    repo.fork === true ||
    repo.private === true ||
    repo.archived === true ||
    repo.disabled === true
  ) {
    return false;
  }
  const size = typeof repo.size === "number" ? repo.size : 0;
  const stars =
    typeof repo.stargazers_count === "number" ? repo.stargazers_count : 0;
  const forks = typeof repo.forks_count === "number" ? repo.forks_count : 0;
  const issues =
    typeof repo.open_issues_count === "number" ? repo.open_issues_count : 0;
  const hasDescription =
    typeof repo.description === "string" && repo.description.trim().length > 0;
  const hasLanguage =
    typeof repo.language === "string" && repo.language.trim().length > 0;
  const hasPushed =
    typeof repo.pushed_at === "string" && repo.pushed_at.trim().length > 0;
  return (
    size > 0 ||
    stars > 0 ||
    forks > 0 ||
    issues > 0 ||
    hasDescription ||
    hasLanguage ||
    hasPushed
  );
}

function isMeaningfulPublicEvent(value: unknown): boolean {
  const event = asRecord(value);
  if (!event) return false;
  const type = event.type;
  if (typeof type !== "string" || !MEANINGFUL_EVENT_TYPES.has(type)) {
    return false;
  }
  const payload = asRecord(event.payload);
  if (type === "PushEvent") {
    if (!payload) return true;
    const size = typeof payload.size === "number" ? payload.size : null;
    const distinct =
      typeof payload.distinct_size === "number" ? payload.distinct_size : null;
    if (size === 0 && (distinct === null || distinct === 0)) return false;
    if (size === null && distinct === 0) return false;
  }
  return true;
}

async function fetchGitHubApiJson(
  path: string,
  accessToken: string,
  timeoutMs: number,
): Promise<unknown> {
  const url = new URL(path, GITHUB_API_ORIGIN);
  if (url.origin !== GITHUB_API_ORIGIN) {
    throw new Error("GitHub API request failed");
  }
  let res: Response;
  try {
    res = await fetch(url.toString(), {
      headers: {
        Authorization: `Bearer ${accessToken}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "xushilu-mcp-oauth",
      },
      cache: "no-store",
      signal: AbortSignal.timeout(timeoutMs),
    });
  } catch {
    throw new Error("GitHub API request failed");
  }
  if (!res.ok) {
    throw new Error("GitHub API request failed");
  }
  try {
    return await res.json();
  } catch {
    throw new Error("GitHub API response invalid");
  }
}

export async function fetchGitHubProfileAndEvents(
  accessToken: string,
): Promise<GitHubProfileData> {
  const userRaw = await fetchGitHubApiJson("/user", accessToken, 10_000);
  const user = asRecord(userRaw);
  if (!user) throw new Error("GitHub profile invalid");

  const id = user.id;
  if (typeof id !== "number" || !Number.isSafeInteger(id) || id <= 0) {
    throw new Error("GitHub profile invalid");
  }
  const login = safeString(user.login, 100);
  if (!login || !/^[A-Za-z0-9-]+$/.test(login)) {
    throw new Error("GitHub profile invalid");
  }
  const createdRaw = safeString(user.created_at, 64);
  if (!createdRaw) throw new Error("GitHub profile invalid");
  const createdAt = new Date(createdRaw);
  if (!Number.isFinite(createdAt.getTime())) {
    throw new Error("GitHub profile invalid");
  }
  const accountType = safeString(user.type, 32) ?? "Unknown";
  const isUserType = accountType === "User";

  let realPublicRepos = 0;
  let meaningfulEvents = 0;

  if (isUserType) {
    const encodedLogin = encodeURIComponent(login);
    const [reposResult, eventsResult] = await Promise.allSettled([
      fetchGitHubApiJson(
        `/users/${encodedLogin}/repos?type=owner&sort=pushed&per_page=100`,
        accessToken,
        8_000,
      ),
      fetchGitHubApiJson(
        `/users/${encodedLogin}/events/public?per_page=100`,
        accessToken,
        8_000,
      ),
    ]);

    if (reposResult.status === "fulfilled" && Array.isArray(reposResult.value)) {
      realPublicRepos = reposResult.value.filter(isRealPublicRepo).length;
    }
    if (
      eventsResult.status === "fulfilled" &&
      Array.isArray(eventsResult.value)
    ) {
      meaningfulEvents = eventsResult.value.filter(isMeaningfulPublicEvent).length;
    }
  }

  const eligibility = evaluateGitHubEligibility({
    createdAt,
    publicRepos: realPublicRepos,
    recentPublicEvents: meaningfulEvents,
    accountType,
  });

  return {
    githubId: id,
    login,
    avatarUrl: safeAvatarUrl(user.avatar_url),
    htmlUrl: safeGithubUrl(user.html_url),
    githubCreatedAt: createdAt,
    publicRepos: realPublicRepos,
    recentPublicEvents: meaningfulEvents,
    accountType,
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
  const now = new Date();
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
      lastCheckedAt: now,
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
        lastCheckedAt: now,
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

  const { readMcpUsage } = await import("@/lib/mcp/quota");
  const usage = await readMcpUsage(githubId);
  const tokens = await listMcpTokensForGitHubUser(githubId);

  const accountAgeDays = Math.floor(
    Math.max(0, Date.now() - user.githubCreatedAt.getTime()) / 86_400_000,
  );

  return {
    user: {
      github_id: user.githubId,
      login: user.login,
      avatar_url: safeAvatarUrl(user.avatarUrl),
      html_url: safeGithubUrl(user.htmlUrl),
      github_created_at: user.githubCreatedAt.toISOString(),
      account_age_days: accountAgeDays,
      public_repos: user.publicRepos,
      recent_public_events: user.recentPublicEvents,
      is_eligible: user.isEligible,
      eligibility_reason: user.eligibilityReason,
      last_checked_at: user.lastCheckedAt
        ? user.lastCheckedAt.toISOString()
        : null,
    },
    quota: {
      date: usage.tool.day.date,
      used: usage.tool.day.used,
      limit: usage.tool.day.limit,
      remaining: usage.tool.day.remaining,
    },
    usage,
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
      expiresAt: bpApiToken.expiresAt,
      lastUsedAt: bpApiToken.lastUsedAt,
      revokedAt: bpApiToken.revokedAt,
      createdAt: bpApiToken.createdAt,
    })
    .from(bpApiToken)
    .where(eq(bpApiToken.githubId, githubId))
    .orderBy(desc(bpApiToken.createdAt));

  const nowMs = Date.now();
  return rows.map((r) => {
    const isExpired = r.expiresAt ? r.expiresAt.getTime() <= nowMs : false;
    const isActive = !r.revokedAt && !isExpired;
    return {
      token_id: r.tokenId,
      name: r.name,
      prefix: r.prefix.trim(),
      scopes: r.scopes,
      daily_quota: r.dailyQuota,
      expires_at: r.expiresAt ? r.expiresAt.toISOString() : null,
      is_expired: isExpired,
      is_active: isActive,
      last_used_at: r.lastUsedAt ? r.lastUsedAt.toISOString() : null,
      revoked_at: r.revokedAt ? r.revokedAt.toISOString() : null,
      created_at: r.createdAt.toISOString(),
    };
  });
}

function sanitizeTokenName(rawName: string): string {
  const cleaned = rawName
    .replace(/[\u0000-\u001f\u007f]/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 60);
  return cleaned || "MCP Research Token";
}

interface GitHubEligibilityRow {
  is_eligible: boolean;
  eligibility_reason: string | null;
  github_created_at: Date | string;
  public_repos: number;
  recent_public_events: number;
  last_checked_at: Date | string;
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
    expires_at: string;
  };
}> {
  const { pool } = await import("@/lib/db");
  const client = await pool.connect();
  let inTx = false;

  try {
    await client.query("BEGIN");
    inTx = true;

    const userRes = await client.query<GitHubEligibilityRow>(
      `SELECT is_eligible,
              eligibility_reason,
              github_created_at,
              public_repos,
              recent_public_events,
              last_checked_at
       FROM bp_github_user
       WHERE github_id = $1
       FOR UPDATE`,
      [githubId],
    );
    const ghUser = userRes.rows[0];
    if (!ghUser) {
      await client.query("ROLLBACK");
      inTx = false;
      return {
        ok: false,
        status: 401,
        error: "GitHub 账号信息不存在，请重新登录",
      };
    }

    const now = new Date();
    if (!ghUser.is_eligible) {
      await client.query("ROLLBACK");
      inTx = false;
      return {
        ok: false,
        status: 403,
        error:
          ghUser.eligibility_reason ||
          "GitHub 账号注册时间需满 90 天且具备公开活动记录方可创建 MCP Token",
      };
    }

    const checkedAt =
      ghUser.last_checked_at instanceof Date
        ? ghUser.last_checked_at
        : new Date(ghUser.last_checked_at);
    const checkedMs = checkedAt.getTime();
    if (
      !Number.isFinite(checkedMs) ||
      now.getTime() - checkedMs > GITHUB_ELIGIBILITY_STALE_MS ||
      checkedMs - now.getTime() > 5 * 60 * 1000
    ) {
      await client.query("ROLLBACK");
      inTx = false;
      return {
        ok: false,
        status: 401,
        error: "GitHub 资格校验已过期，请重新登录以刷新资格",
      };
    }

    const createdAt =
      ghUser.github_created_at instanceof Date
        ? ghUser.github_created_at
        : new Date(ghUser.github_created_at);
    const reevaluated = evaluateGitHubEligibility({
      createdAt,
      publicRepos: ghUser.public_repos,
      recentPublicEvents: ghUser.recent_public_events,
      now,
    });
    if (!reevaluated.eligible) {
      await client.query(
        `UPDATE bp_github_user
         SET is_eligible = false,
             eligibility_reason = $2,
             last_checked_at = now()
         WHERE github_id = $1`,
        [githubId, reevaluated.reason],
      );
      await client.query("COMMIT");
      inTx = false;
      return { ok: false, status: 403, error: reevaluated.reason };
    }

    const activeRes = await client.query<{ count: number }>(
      `SELECT COUNT(*)::integer AS count
       FROM bp_api_token
       WHERE github_id = $1
         AND revoked_at IS NULL
         AND (expires_at IS NULL OR expires_at > now())`,
      [githubId],
    );
    const activeCount = activeRes.rows[0]?.count ?? 0;
    if (activeCount >= MAX_MCP_TOKENS_PER_USER) {
      await client.query("ROLLBACK");
      inTx = false;
      return {
        ok: false,
        status: 400,
        error: `每个 GitHub 账号最多保留 ${MAX_MCP_TOKENS_PER_USER} 个有效 MCP Token，请先撤销旧 Token`,
      };
    }

    const name = sanitizeTokenName(rawName);
    const secretHex = randomBytes(16).toString("hex");
    const plainText = `bp_mcp_${secretHex}`;
    const prefix = secretHex.slice(0, 8);
    const tokenHash = hashApiToken(plainText);
    const expiresAt = new Date(
      now.getTime() + MCP_TOKEN_TTL_DAYS * 24 * 60 * 60 * 1000,
    );

    const inserted = await client.query<{ token_id: string }>(
      `INSERT INTO bp_api_token
         (name, prefix, token_hash, scopes, github_id, daily_quota, expires_at)
       VALUES ($1, $2, $3, $4::text[], $5, $6, $7)
       RETURNING token_id`,
      [
        name,
        prefix,
        tokenHash,
        MCP_TOKEN_SCOPES,
        githubId,
        MCP_DAILY_QUOTA,
        expiresAt,
      ],
    );
    const tokenId = inserted.rows[0]?.token_id;
    if (!tokenId) throw new Error("token insert failed");

    await client.query("COMMIT");
    inTx = false;

    return {
      ok: true,
      status: 201,
      token: {
        token_id: tokenId,
        name,
        prefix,
        plain_text: plainText,
        daily_quota: MCP_DAILY_QUOTA,
        scopes: [...MCP_TOKEN_SCOPES],
        expires_at: expiresAt.toISOString(),
      },
    };
  } catch {
    if (inTx) {
      try {
        await client.query("ROLLBACK");
      } catch {
        /* ignore rollback failure */
      }
    }
    return {
      ok: false,
      status: 500,
      error: "创建 MCP Token 失败，请稍后重试",
    };
  } finally {
    client.release();
  }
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
