import { createHash, timingSafeEqual } from "node:crypto";
import { and, eq, sql } from "drizzle-orm";
import { NextRequest } from "next/server";
import { db } from "@/lib/db";
import {
  bpApiRequestLog,
  bpApiToken,
  bpGithubUser,
  bpMcpQuotaDaily,
} from "@/lib/db/schema";
import {
  acquireConcurrencySlot,
  checkRedisDailyQuota,
  checkSlidingWindowLimit,
  shanghaiDateString,
  type ConcurrencySlot,
  type RateLimitResult,
} from "@/lib/rate-limit";

const PEPPER_FALLBACK_DOMAIN = "bp-api-token-pepper:v1:";
const LIVE_TOKEN_RE = /^bp_live_[0-9a-f]{32}$/;
const MCP_TOKEN_RE = /^bp_mcp_[0-9a-f]{32}$/;
const MIN_GITHUB_AGE_DAYS = 90;
const ELIGIBILITY_MAX_AGE_MS = 24 * 60 * 60 * 1000;
const ELIGIBILITY_FUTURE_SKEW_MS = 5 * 60 * 1000;

export type ApiTokenScheme = "live" | "mcp";
export const MCP_REQUIRED_SCOPES = [
  "quotes",
  "valuation",
  "percentile",
] as const;

export interface VerifyApiTokenOptions {
  expectedScheme?: ApiTokenScheme;
}

export interface VerifiedApiToken {
  tokenId: string;
  name: string;
  scheme: "live" | "mcp";
  scopes: string[];
  userId: number | null;
  githubId: number | null;
  dailyQuota: number;
}

export interface TokenGateSuccess {
  ok: true;
  token: VerifiedApiToken;
  rateLimit: RateLimitResult;
  dailyRemaining: number | null;
  slot: ConcurrencySlot;
}

export interface TokenGateFailure {
  ok: false;
  status: number;
  code: string;
  message: string;
  headers?: Record<string, string>;
}

export type TokenGateResult = TokenGateSuccess | TokenGateFailure;

export function getTokenPepper(): string {
  const pepper = process.env.BP_API_TOKEN_PEPPER?.trim();
  if (pepper) return pepper;
  const jwtSecret = process.env.BP_JWT_SECRET?.trim();
  if (jwtSecret) {
    return createHash("sha256")
      .update(`${PEPPER_FALLBACK_DOMAIN}${jwtSecret}`, "utf8")
      .digest("hex");
  }
  if (process.env.NODE_ENV === "production") {
    throw new Error("BP_API_TOKEN_PEPPER or BP_JWT_SECRET must be set");
  }
  return createHash("sha256")
    .update(`${PEPPER_FALLBACK_DOMAIN}dev-local-fallback`, "utf8")
    .digest("hex");
}

export function hashApiToken(plain: string, pepper = getTokenPepper()): string {
  return createHash("sha256")
    .update(`${plain}${pepper}`, "utf8")
    .digest("hex");
}

export function parseTokenPrefix(plain: string): {
  scheme: "live" | "mcp";
  prefix: string;
} | null {
  const trimmed = plain.trim();
  if (LIVE_TOKEN_RE.test(trimmed)) {
    return { scheme: "live", prefix: trimmed.slice(8, 16) };
  }
  if (MCP_TOKEN_RE.test(trimmed)) {
    return { scheme: "mcp", prefix: trimmed.slice(7, 15) };
  }
  return null;
}

export function extractApiTokenFromRequest(request: NextRequest): string | null {
  const auth = (request.headers.get("authorization") || "").trim();
  if (auth) {
    const idx = auth.indexOf(" ");
    if (idx <= 0) return "";
    const scheme = auth.slice(0, idx).toLowerCase();
    const val = auth.slice(idx + 1).trim();
    if (scheme !== "bearer" || !val) return "";
    return val;
  }
  const apiKey = (request.headers.get("x-api-key") || "").trim();
  return apiKey || null;
}

function safeEqualHash(a: string, b: string): boolean {
  const ba = Buffer.from(a.trim(), "utf8");
  const bb = Buffer.from(b.trim(), "utf8");
  if (ba.length !== 64 || bb.length !== 64 || ba.length !== bb.length) {
    return false;
  }
  return timingSafeEqual(ba, bb);
}

function toMillis(value: unknown): number | null {
  if (value instanceof Date) {
    const ms = value.getTime();
    return Number.isFinite(ms) ? ms : null;
  }
  if (typeof value === "string" || typeof value === "number") {
    const ms = new Date(value).getTime();
    return Number.isFinite(ms) ? ms : null;
  }
  return null;
}

export async function verifyApiToken(
  plain: string,
  options: VerifyApiTokenOptions = {},
): Promise<{
  token: VerifiedApiToken | null;
  errorCode?: string;
  errorMessage?: string;
  status?: number;
}> {
  const trimmed = typeof plain === "string" ? plain.trim() : "";
  const parsed = parseTokenPrefix(trimmed);
  if (!parsed) {
    return {
      token: null,
      status: 401,
      errorCode: "unauthorized",
      errorMessage: "API Token 格式无效或缺失",
    };
  }
  if (options.expectedScheme && parsed.scheme !== options.expectedScheme) {
    return {
      token: null,
      status: 403,
      errorCode: "wrong_token_scheme",
      errorMessage:
        options.expectedScheme === "mcp"
          ? "MCP 接口仅接受 GitHub OAuth 签发的 bp_mcp_ 令牌"
          : "通用 API 仅接受 bp_live_ 令牌",
    };
  }

  const candidateHash = hashApiToken(trimmed);
  const rows = await db
    .select({
      tokenId: bpApiToken.tokenId,
      name: bpApiToken.name,
      tokenHash: bpApiToken.tokenHash,
      scopes: bpApiToken.scopes,
      userId: bpApiToken.userId,
      githubId: bpApiToken.githubId,
      dailyQuota: bpApiToken.dailyQuota,
      expiresAt: bpApiToken.expiresAt,
      revokedAt: bpApiToken.revokedAt,
    })
    .from(bpApiToken)
    .where(eq(bpApiToken.prefix, parsed.prefix))
    .limit(8);

  let row: (typeof rows)[number] | null = null;
  for (const candidate of rows) {
    if (safeEqualHash(candidate.tokenHash, candidateHash)) row = candidate;
  }
  if (!row) {
    return {
      token: null,
      status: 401,
      errorCode: "unauthorized",
      errorMessage: "API Token 无效",
    };
  }
  if (row.revokedAt) {
    return {
      token: null,
      status: 401,
      errorCode: "token_revoked",
      errorMessage: "API Token 已被撤销",
    };
  }
  const nowMs = Date.now();
  if (row.expiresAt) {
    const expiresMs = toMillis(row.expiresAt);
    if (expiresMs === null || expiresMs <= nowMs) {
      return {
        token: null,
        status: 401,
        errorCode: "token_expired",
        errorMessage: "API Token 已过期",
      };
    }
  }

  if (parsed.scheme === "mcp") {
    if (
      !row.githubId ||
      !Number.isSafeInteger(row.githubId) ||
      row.githubId <= 0
    ) {
      return {
        token: null,
        status: 403,
        errorCode: "forbidden",
        errorMessage: "MCP Token 未绑定 GitHub 账号",
      };
    }
    const ghRows = await db
      .select({
        isEligible: bpGithubUser.isEligible,
        eligibilityReason: bpGithubUser.eligibilityReason,
        githubCreatedAt: bpGithubUser.githubCreatedAt,
        publicRepos: bpGithubUser.publicRepos,
        recentPublicEvents: bpGithubUser.recentPublicEvents,
        lastCheckedAt: bpGithubUser.lastCheckedAt,
      })
      .from(bpGithubUser)
      .where(eq(bpGithubUser.githubId, row.githubId))
      .limit(1);
    const gh = ghRows[0];
    if (!gh || !gh.isEligible) {
      return {
        token: null,
        status: 403,
        errorCode: "github_ineligible",
        errorMessage: gh?.eligibilityReason || "GitHub 账号不符合 MCP 接入条件",
      };
    }
    const checkedMs = toMillis(gh.lastCheckedAt);
    if (
      checkedMs === null ||
      nowMs - checkedMs > ELIGIBILITY_MAX_AGE_MS ||
      checkedMs - nowMs > ELIGIBILITY_FUTURE_SKEW_MS
    ) {
      return {
        token: null,
        status: 403,
        errorCode: "github_eligibility_stale",
        errorMessage: "GitHub 资格校验已过期，请重新登录以刷新资格",
      };
    }
    const createdMs = toMillis(gh.githubCreatedAt);
    const ageDays =
      createdMs === null
        ? 0
        : Math.floor(Math.max(0, nowMs - createdMs) / 86_400_000);
    const hasActivity =
      (gh.publicRepos ?? 0) >= 1 || (gh.recentPublicEvents ?? 0) >= 1;
    if (ageDays < MIN_GITHUB_AGE_DAYS || !hasActivity) {
      return {
        token: null,
        status: 403,
        errorCode: "github_ineligible",
        errorMessage: "GitHub 账号不符合 MCP 接入条件",
      };
    }
    const scopes = Array.isArray(row.scopes) ? row.scopes : [];
    if (MCP_REQUIRED_SCOPES.some((scope) => !scopes.includes(scope))) {
      return {
        token: null,
        status: 403,
        errorCode: "insufficient_scope",
        errorMessage: "MCP Token 缺少必要权限",
      };
    }
  }

  await db
    .update(bpApiToken)
    .set({ lastUsedAt: new Date() })
    .where(eq(bpApiToken.tokenId, row.tokenId));

  return {
    token: {
      tokenId: row.tokenId,
      name: row.name,
      scheme: parsed.scheme,
      scopes: Array.isArray(row.scopes) ? row.scopes : [],
      userId: row.userId ?? null,
      githubId: row.githubId ?? null,
      dailyQuota: row.dailyQuota ?? 100,
    },
  };
}

export async function consumeDailyQuotaAtomic(
  subjectKey: string,
  dailyLimit: number,
): Promise<{ allowed: boolean; used: number; remaining: number }> {
  const today = shanghaiDateString();

  // Atomic Postgres counter: INSERT or UPDATE only when used_count < dailyLimit
  const res = await db.execute<{ used_count: number }>(sql`
    INSERT INTO bp_mcp_quota_daily (subject_key, usage_date, used_count, last_call_at)
    VALUES (${subjectKey}, ${today}::date, 1, now())
    ON CONFLICT (subject_key, usage_date) DO UPDATE
      SET used_count = bp_mcp_quota_daily.used_count + 1,
          last_call_at = now()
      WHERE bp_mcp_quota_daily.used_count < ${dailyLimit}
    RETURNING used_count
  `);

  const row = res.rows?.[0];
  if (!row) {
    const existing = await db
      .select({ usedCount: bpMcpQuotaDaily.usedCount })
      .from(bpMcpQuotaDaily)
      .where(
        and(
          eq(bpMcpQuotaDaily.subjectKey, subjectKey),
          eq(bpMcpQuotaDaily.usageDate, today),
        ),
      )
      .limit(1);
    const used = existing[0]?.usedCount ?? dailyLimit;
    return { allowed: false, used, remaining: 0 };
  }

  // Optional best-effort Redis sync
  await checkRedisDailyQuota(subjectKey, dailyLimit).catch(() => null);

  return {
    allowed: true,
    used: row.used_count,
    remaining: Math.max(0, dailyLimit - row.used_count),
  };
}

export async function readDailyQuotaUsage(
  subjectKey: string,
  dailyLimit = 100,
): Promise<{ date: string; used: number; limit: number; remaining: number }> {
  const today = shanghaiDateString();
  const rows = await db
    .select({ usedCount: bpMcpQuotaDaily.usedCount })
    .from(bpMcpQuotaDaily)
    .where(
      and(
        eq(bpMcpQuotaDaily.subjectKey, subjectKey),
        eq(bpMcpQuotaDaily.usageDate, today),
      ),
    )
    .limit(1);
  const used = rows[0]?.usedCount ?? 0;
  return {
    date: today,
    used,
    limit: dailyLimit,
    remaining: Math.max(0, dailyLimit - used),
  };
}

export async function authorizeApiV1Request(
  request: NextRequest,
  requiredScope?: string,
): Promise<TokenGateResult> {
  const raw = extractApiTokenFromRequest(request);
  if (raw === null) {
    return {
      ok: false,
      status: 401,
      code: "unauthorized",
      message: "缺少 API token",
      headers: { "WWW-Authenticate": "Bearer" },
    };
  }
  if (!raw) {
    return {
      ok: false,
      status: 401,
      code: "unauthorized",
      message: "API token 格式不正确（应为 Authorization: Bearer bp_live_...）",
      headers: { "WWW-Authenticate": "Bearer" },
    };
  }

  let verified: Awaited<ReturnType<typeof verifyApiToken>>;
  try {
    verified = await verifyApiToken(raw, { expectedScheme: "live" });
  } catch {
    return {
      ok: false,
      status: 503,
      code: "unavailable",
      message: "认证服务暂不可用",
    };
  }
  if (!verified.token) {
    const status = verified.status ?? 401;
    return {
      ok: false,
      status,
      code: verified.errorCode ?? "unauthorized",
      message: verified.errorMessage ?? "API token 无效",
      headers: status === 401 ? { "WWW-Authenticate": "Bearer" } : undefined,
    };
  }

  const token = verified.token;
  if (token.scheme !== "live") {
    return {
      ok: false,
      status: 403,
      code: "forbidden",
      message: "bp_mcp_ 令牌不能用于通用客户端 API",
    };
  }
  if (requiredScope && !token.scopes.includes(requiredScope)) {
    return {
      ok: false,
      status: 403,
      code: "forbidden",
      message: `API token 缺少 ${requiredScope} 权限`,
    };
  }

  const subjectKey = `tok:${token.tokenId}`;
  const rpm = Number(process.env.BP_API_RATE_LIMIT_RPM || 60);
  const rl = await checkSlidingWindowLimit(`v1:${subjectKey}`, rpm, 60);

  if (!rl.allowed) {
    return {
      ok: false,
      status: 429,
      code: "rate_limited",
      message: `超过每分钟 ${rpm} 次的调用上限`,
      headers: {
        "X-RateLimit-Limit": String(rl.limit),
        "X-RateLimit-Remaining": "0",
        "X-RateLimit-Reset": String(rl.resetAtSec),
        "Retry-After": String(rl.retryAfterSec),
      },
    };
  }

  const maxConcurrent = 8;
  const slot = await acquireConcurrencySlot(`v1:${subjectKey}`, maxConcurrent, 30);
  if (!slot.acquired) {
    return {
      ok: false,
      status: 429,
      code: "concurrency_limit",
      message: `并发请求数已达上限（最多 ${maxConcurrent} 并发）`,
      headers: {
        "X-RateLimit-Limit": String(rl.limit),
        "X-RateLimit-Remaining": String(rl.remaining),
        "X-RateLimit-Reset": String(rl.resetAtSec),
        "Retry-After": "2",
      },
    };
  }

  return {
    ok: true,
    token,
    rateLimit: rl,
    dailyRemaining: null,
    slot,
  };
}

export async function logApiV1Request(params: {
  tokenId: string | null;
  path: string;
  status: number;
  latencyMs: number;
  rows?: number | null;
}): Promise<void> {
  if (process.env.BP_API_LOG_REQUESTS === "0") return;
  try {
    await db.insert(bpApiRequestLog).values({
      tokenId: params.tokenId,
      path: params.path,
      status: params.status,
      latencyMs: params.latencyMs,
      rows: params.rows ?? null,
    });
  } catch {
    /* 审计写库失败绝不阻断正常响应 */
  }
}
