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
  shanghaiMidnightResetEpochSec,
  type ConcurrencySlot,
  type RateLimitResult,
} from "@/lib/rate-limit";

const PEPPER_FALLBACK_DOMAIN = "bp-api-token-pepper:v1:";
const LIVE_TOKEN_RE = /^bp_live_[0-9a-f]{32}$/;
const MCP_TOKEN_RE = /^bp_mcp_[0-9a-f]{32}$/;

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

function safeEqualHex(a: string, b: string): boolean {
  const ba = Buffer.from(a.trim(), "utf8");
  const bb = Buffer.from(b.trim(), "utf8");
  if (ba.length !== bb.length || ba.length === 0) return false;
  return timingSafeEqual(ba, bb);
}

export async function verifyApiToken(plain: string): Promise<{
  token: VerifiedApiToken | null;
  errorCode?: string;
  errorMessage?: string;
  status?: number;
}> {
  const parsed = parseTokenPrefix(plain);
  if (!parsed) {
    return {
      token: null,
      status: 401,
      errorCode: "unauthorized",
      errorMessage: "API Token 格式无效或缺失",
    };
  }

  const candidateHash = hashApiToken(plain.trim());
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
    .limit(1);

  const row = rows[0];
  if (!row || !safeEqualHex(row.tokenHash, candidateHash)) {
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
  if (row.expiresAt && row.expiresAt.getTime() <= Date.now()) {
    return {
      token: null,
      status: 401,
      errorCode: "token_expired",
      errorMessage: "API Token 已过期",
    };
  }

  if (parsed.scheme === "mcp") {
    if (!row.githubId) {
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
        errorMessage:
          gh?.eligibilityReason ||
          "GitHub 账号需注册满 90 天且具备公开活动记录方可使用 MCP/API",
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
      message: "API token 格式不正确（应为 Authorization: Bearer bp_live_... 或 bp_mcp_...）",
      headers: { "WWW-Authenticate": "Bearer" },
    };
  }

  const verified = await verifyApiToken(raw);
  if (!verified.token) {
    return {
      ok: false,
      status: verified.status ?? 401,
      code: verified.errorCode ?? "unauthorized",
      message: verified.errorMessage ?? "API token 无效",
      headers: (verified.status ?? 401) === 401 ? { "WWW-Authenticate": "Bearer" } : undefined,
    };
  }

  const token = verified.token;
  if (requiredScope && !token.scopes.includes(requiredScope)) {
    return {
      ok: false,
      status: 403,
      code: "forbidden",
      message: `API token 缺少 ${requiredScope} 权限`,
    };
  }

  const isMcp = token.scheme === "mcp";
  const subjectKey = isMcp ? `gh:${token.githubId}` : `tok:${token.tokenId}`;
  const rpm = isMcp ? 15 : Number(process.env.BP_API_RATE_LIMIT_RPM || 60);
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

  const maxConcurrent = isMcp ? 2 : 8;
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

  let dailyRemaining: number | null = null;
  if (isMcp) {
    const quota = await consumeDailyQuotaAtomic(subjectKey, token.dailyQuota || 100);
    if (!quota.allowed) {
      await slot.release();
      const resetSec = shanghaiMidnightResetEpochSec();
      return {
        ok: false,
        status: 429,
        code: "daily_quota_exceeded",
        message: `已达到每日 ${token.dailyQuota || 100} 次调用限额（北京时间 00:00 重置）`,
        headers: {
          "X-RateLimit-Limit": String(token.dailyQuota || 100),
          "X-RateLimit-Remaining": "0",
          "X-RateLimit-Reset": String(resetSec),
          "Retry-After": String(Math.max(1, resetSec - Math.floor(Date.now() / 1000))),
        },
      };
    }
    dailyRemaining = quota.remaining;
  }

  return {
    ok: true,
    token,
    rateLimit: rl,
    dailyRemaining,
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
