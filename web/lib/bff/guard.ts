import { NextRequest, NextResponse } from "next/server";
import {
  checkSlidingWindowLimit,
  rateLimitHeaders,
  type RateLimitResult,
} from "@/lib/rate-limit";
import { apiBase, internalHeaders, SESSION_COOKIE } from "@/lib/session-server";
import { BFF_SIG_COOKIE, verifyBffCookie } from "./crypto-sig";

export interface BffSessionUser {
  userId: number | null;
  email: string;
  role: string;
  isSuperAdmin: boolean;
  canManageAssets: boolean;
  token: string;
}

export interface BffGuardSuccess {
  ok: true;
  ip: string;
  authenticated: boolean;
  rateLimit: RateLimitResult;
  headers: Record<string, string>;
  sessionToken: string | null;
}

export interface BffGuardFailure {
  ok: false;
  response: NextResponse;
}

export type BffGuardResult = BffGuardSuccess | BffGuardFailure;

export const BFF_ANON_RPM = 60;
export const BFF_AUTH_RPM = 180;
export const BFF_MAX_LIMIT = 50;

const SCRAPER_UA_RE =
  /\b(python-requests|python-urllib|httpx|aiohttp|scrapy|curl\/|wget\/|go-http-client|httpclient|java\/|libwww-perl|nikto|sqlmap)\b/i;

export function extractClientIp(request: NextRequest): string {
  const realIp = request.headers.get("x-real-ip")?.trim();
  if (realIp) return realIp;
  const fwd = request.headers.get("x-forwarded-for");
  if (fwd) {
    // Nginx 在客户端自带列表右侧追加真实对端地址；左侧值不可信。
    const parts = fwd.split(",").map((part) => part.trim()).filter(Boolean);
    const last = parts.at(-1);
    if (last) return last;
  }
  return "127.0.0.1";
}

export function isSuspiciousScraperUA(ua: string | null | undefined): boolean {
  if (!ua || !ua.trim()) return true;
  return SCRAPER_UA_RE.test(ua);
}

function allowedHostnames(request: NextRequest): Set<string> {
  const hosts = new Set<string>();
  const reqHost =
    request.headers.get("x-forwarded-host") || request.headers.get("host");
  if (reqHost) {
    hosts.add(reqHost.split(":")[0]!.toLowerCase());
  }
  try {
    const reqUrl = new URL(request.url);
    hosts.add(reqUrl.hostname.toLowerCase());
  } catch {
    /* ignore */
  }
  const siteUrl = process.env.BP_SITE_URL?.trim();
  if (siteUrl) {
    try {
      hosts.add(new URL(siteUrl).hostname.toLowerCase());
    } catch {
      /* ignore */
    }
  }
  if (process.env.NODE_ENV !== "production") {
    hosts.add("localhost");
    hosts.add("127.0.0.1");
  }
  return hosts;
}

export function validateSameOrigin(request: NextRequest): {
  ok: boolean;
  reason?: string;
} {
  const secFetchSite = request.headers.get("sec-fetch-site");
  if (
    process.env.NODE_ENV === "production" &&
    secFetchSite &&
    secFetchSite !== "same-origin" &&
    secFetchSite !== "same-site" &&
    secFetchSite !== "none"
  ) {
    return { ok: false, reason: "禁止跨站调用 BFF 接口" };
  }

  const origin = request.headers.get("origin");
  const referer = request.headers.get("referer");
  const hosts = allowedHostnames(request);

  if (origin) {
    try {
      const originHost = new URL(origin).hostname.toLowerCase();
      if (!hosts.has(originHost)) {
        return { ok: false, reason: "Origin 不匹配同源策略" };
      }
      return { ok: true };
    } catch {
      return { ok: false, reason: "Origin 格式非法" };
    }
  }

  if (referer) {
    try {
      const refHost = new URL(referer).hostname.toLowerCase();
      if (!hosts.has(refHost)) {
        return { ok: false, reason: "Referer 不匹配同源策略" };
      }
      return { ok: true };
    } catch {
      return { ok: false, reason: "Referer 格式非法" };
    }
  }

  // In production, GET/POST to /api/bff/* must carry Origin or Referer from browser
  if (process.env.NODE_ENV === "production") {
    return { ok: false, reason: "缺少同源请求头（Origin/Referer）" };
  }

  return { ok: true };
}

export function extractBearerOrSessionToken(request: NextRequest): string | null {
  const auth = request.headers.get("authorization") || "";
  if (auth.toLowerCase().startsWith("bearer ")) {
    const t = auth.slice(7).trim();
    if (t) return t;
  }
  return request.cookies.get(SESSION_COOKIE)?.value ?? null;
}

export function clampLimit(
  raw: string | number | null | undefined,
  defaultLimit = 30,
  maxLimit = BFF_MAX_LIMIT,
): number {
  const n = typeof raw === "number" ? raw : Number(raw);
  if (!Number.isFinite(n) || n <= 0) return defaultLimit;
  return Math.min(maxLimit, Math.max(1, Math.trunc(n)));
}

export function sanitizePublicRecord<T extends Record<string, unknown>>(
  row: T,
): Omit<T, "calc_src" | "calcSrc" | "raw"> {
  const out = { ...row };
  delete (out as Record<string, unknown>).calc_src;
  delete (out as Record<string, unknown>).calcSrc;
  delete (out as Record<string, unknown>).raw;
  return out;
}

export async function guardBffRequest(
  request: NextRequest,
  options?: {
    requireAuth?: boolean;
    rpmAnon?: number;
    rpmAuth?: number;
  },
): Promise<BffGuardResult> {
  const ua = request.headers.get("user-agent");
  if (process.env.NODE_ENV === "production" && isSuspiciousScraperUA(ua)) {
    return {
      ok: false,
      response: NextResponse.json(
        { error: "请通过浏览器访问页面，禁止自动化抓取内部接口" },
        { status: 403 },
      ),
    };
  }

  const originCheck = validateSameOrigin(request);
  if (!originCheck.ok) {
    return {
      ok: false,
      response: NextResponse.json(
        { error: originCheck.reason || "同源校验失败" },
        { status: 403 },
      ),
    };
  }

  const sessionToken = extractBearerOrSessionToken(request);
  const sigCookie = request.cookies.get(BFF_SIG_COOKIE)?.value;
  let sigValid = false;
  try {
    sigValid = (await verifyBffCookie(sigCookie)).valid;
  } catch (error) {
    // 签名密钥缺失等配置异常 → 干净 403（而非 500）。
    console.error("[bff] bp_bff_sig verification unavailable:", error);
    sigValid = false;
  }

  if (!sigValid) {
    return {
      ok: false,
      response: NextResponse.json(
        { error: "缺少或已过期的页面安全签名，请刷新页面后重试" },
        { status: 403 },
      ),
    };
  }

  if (options?.requireAuth && !sessionToken) {
    return {
      ok: false,
      response: NextResponse.json({ error: "请先登录" }, { status: 401 }),
    };
  }

  const ip = extractClientIp(request);
  const isAuthed = Boolean(sessionToken);
  // 页面签名可由任何匿名 GET 领取，因此它不是身份凭证，也不能用来提升限额档位。
  // 浏览器数据接口统一按 IP 计数，避免换 Cookie/nonce 重置桶。
  const rpm = options?.rpmAnon ?? BFF_ANON_RPM;
  const rlKey = `bff:ip:${ip}`;
  const rl = await checkSlidingWindowLimit(rlKey, rpm, 60);
  const headers = rateLimitHeaders(rl);

  if (!rl.allowed) {
    return {
      ok: false,
      response: NextResponse.json(
        {
          error: "请求过于频繁，请稍后再试",
          retry_after: rl.retryAfterSec,
        },
        { status: 429, headers },
      ),
    };
  }

  return {
    ok: true,
    ip,
    authenticated: isAuthed,
    rateLimit: rl,
    headers,
    sessionToken,
  };
}

export async function resolveSessionUser(
  request: NextRequest,
): Promise<BffSessionUser | null> {
  const token = extractBearerOrSessionToken(request);
  if (!token) return null;
  try {
    const res = await fetch(`${apiBase()}/api/auth/me`, {
      headers: internalHeaders({ Authorization: `Bearer ${token}` }),
      cache: "no-store",
      signal: AbortSignal.timeout(5_000),
    });
    if (!res.ok) return null;
    const data = (await res.json()) as {
      user_id?: number | null;
      email?: string;
      role?: string;
      is_super_admin?: boolean;
      can_manage_assets?: boolean;
    };
    if (!data.email) return null;
    return {
      userId: data.user_id ?? null,
      email: data.email,
      role: data.role ?? "user",
      isSuperAdmin: Boolean(data.is_super_admin || data.role === "admin"),
      canManageAssets: Boolean(data.can_manage_assets || data.is_super_admin),
      token,
    };
  } catch {
    return null;
  }
}

export async function requireSessionUser(
  request: NextRequest,
): Promise<
  | { ok: true; user: BffSessionUser }
  | { ok: false; response: NextResponse }
> {
  const user = await resolveSessionUser(request);
  if (!user) {
    return {
      ok: false,
      response: NextResponse.json(
        { error: "登录已失效或未登录，请重新登录" },
        { status: 401 },
      ),
    };
  }
  return { ok: true, user };
}

export async function requireSuperAdminUser(
  request: NextRequest,
): Promise<
  | { ok: true; user: BffSessionUser }
  | { ok: false; response: NextResponse }
> {
  const res = await requireSessionUser(request);
  if (!res.ok) return res;
  if (!res.user.isSuperAdmin) {
    return {
      ok: false,
      response: NextResponse.json(
        { error: "需要超级管理员权限" },
        { status: 403 },
      ),
    };
  }
  return res;
}
