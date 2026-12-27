import {
  createHash,
  createHmac,
  randomBytes,
  randomUUID,
  timingSafeEqual,
} from "node:crypto";
import type { PoolClient } from "pg";
import { NextRequest, NextResponse } from "next/server";
import {
  GITHUB_ELIGIBILITY_STALE_MS,
  MAX_MCP_TOKENS_PER_USER,
  MCP_DAILY_QUOTA,
  applyNoStore,
  evaluateGitHubEligibility,
  readGitHubSession,
  resolveSiteOrigin,
  validateMutationOrigin,
  type GitHubSessionClaims,
} from "@/lib/auth-github";
import {
  MCP_REQUIRED_SCOPES,
  getTokenPepper,
  hashApiToken,
} from "@/lib/bff/api-token";
import { BFF_SIG_COOKIE, verifyBffCookie } from "@/lib/bff/crypto-sig";
import { pool } from "@/lib/db";
import { checkSlidingWindowLimit } from "@/lib/rate-limit";

export const OAUTH_SCOPE = "market.read";
export const ACCESS_TOKEN_TTL_SEC = 3600;
export const OAUTH_BROWSER_COOKIE = "bp_oauth_browser";

const REFRESH_TTL_SEC = 30 * 24 * 60 * 60;
const PENDING_TTL_SEC = 10 * 60;
const CODE_TTL_SEC = 5 * 60;
const PRODUCTION_ORIGIN = "https://xushilu.com";
const PRODUCTION_RESOURCE = `${PRODUCTION_ORIGIN}/mcp`;
const REFRESH_PREFIX = "bp_mcp_r_";
const CLIENT_ID_RE = /^bp_mcp_client_[0-9a-f]{32}$/;
const ACCESS_TOKEN_RE = /^bp_mcp_[0-9a-f]{32}$/;
const REFRESH_TOKEN_RE = /^bp_mcp_r_[0-9a-f]{64}$/;
const CODE_RE = /^[A-Za-z0-9_-]{43}$/;
const VERIFIER_RE = /^[A-Za-z0-9\-._~]{43,128}$/;
const CHALLENGE_RE = /^[A-Za-z0-9_-]{43}$/;
const STATE_RE = /^[\x21-\x7e]{1,512}$/;
const LOOPBACK_REDIRECT_RE =
  /^http:\/\/(127\.0\.0\.1|localhost|\[::1\]):([0-9]{1,5})(\/[A-Za-z0-9._~\/-]*)$/;
const ACCOUNT_COLS =
  "login, user_id, is_eligible, github_created_at, public_repos, recent_public_events, last_checked_at";

const AUTHORIZE_KEYS = new Set([
  "response_type", "client_id", "redirect_uri", "scope", "state",
  "code_challenge", "code_challenge_method", "resource",
]);
const CONSENT_KEYS = new Set(["request", "csrf", "decision"]);
const AUTH_CODE_KEYS = new Set([
  "grant_type", "code", "redirect_uri", "client_id", "code_verifier", "resource", "scope",
]);
const REFRESH_KEYS = new Set([
  "grant_type", "refresh_token", "client_id", "resource", "scope",
]);
const REVOKE_KEYS = new Set(["token", "token_type_hint", "client_id"]);

const HTML_ESC: Record<string, string> = {
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "/": "&#47;",
};

interface AccountRow {
  login: string;
  user_id: string | null;
  is_eligible: boolean;
  github_created_at: Date | string;
  public_repos: number;
  recent_public_events: number;
  last_checked_at: Date | string;
}
interface ClientRow {
  client_id: string;
  client_name: string;
  redirect_uris: string[];
  grant_types: string[];
}
interface PendingRow {
  request_hash: string;
  client_id: string;
  redirect_uri: string;
  scope: string;
  state: string;
  code_challenge: string;
  resource: string;
  browser_hash: string;
  session_hash: string | null;
  github_id: string | null;
  expires_at: Date;
  consumed_at: Date | null;
}
interface AuthCodeRow {
  code_hash: string;
  client_id: string;
  github_id: string;
  redirect_uri: string;
  scope: string;
  resource: string;
  code_challenge: string;
  expires_at: Date;
  consumed_at: Date | null;
}
interface RefreshRow {
  refresh_id: string;
  family_id: string;
  client_id: string;
  github_id: string;
  resource: string;
  scope: string;
  access_token_id: string;
  expires_at: Date;
  rotated_at: Date | null;
  revoked_at: Date | null;
  linked_revoked_at: Date | null;
}
interface IssuedTokens {
  accessToken: string;
  refreshToken: string;
}

function isProd(): boolean {
  return process.env.NODE_ENV === "production";
}
function hashOpaque(value: string): string {
  return createHmac("sha256", getTokenPepper()).update(value, "utf8").digest("hex");
}
function safeEqual(a: string, b: string): boolean {
  const x = Buffer.from(a, "utf8");
  const y = Buffer.from(b, "utf8");
  return x.length === y.length && x.length > 0 && timingSafeEqual(x, y);
}
function tsMs(value: Date | string | null | undefined): number {
  if (value == null) return 0;
  const date = value instanceof Date ? value : new Date(value);
  return date.getTime();
}
function githubIdOf(value: unknown): number | null {
  const n = typeof value === "number" ? value : value == null ? NaN : Number(value);
  return Number.isSafeInteger(n) && n > 0 ? n : null;
}
function esc(value: unknown): string {
  return String(value).replace(/[&<>"'\/]/g, (ch) => HTML_ESC[ch] ?? ch);
}

export function validateOAuthOrigin(origin: string, production = isProd()): string | null {
  let url: URL;
  try {
    url = new URL(origin);
  } catch {
    return null;
  }
  if (url.origin !== origin || url.username || url.password) return null;
  if (production) return origin === PRODUCTION_ORIGIN ? origin : null;
  return url.protocol === "http:" || url.protocol === "https:" ? origin : null;
}
function oauthOrigin(request: NextRequest): string | null {
  return validateOAuthOrigin(resolveSiteOrigin(request));
}
export function mcpResourceForOrigin(origin: string): string {
  return origin === PRODUCTION_ORIGIN ? PRODUCTION_RESOURCE : `${origin}/mcp`;
}

export function pkceChallengeS256(verifier: string): string {
  return createHash("sha256").update(verifier, "utf8").digest("base64url");
}
export function verifyPkceS256(verifier: string, challenge: string): boolean {
  if (!VERIFIER_RE.test(verifier) || !CHALLENGE_RE.test(challenge)) return false;
  return safeEqual(pkceChallengeS256(verifier), challenge);
}

export function normalizeLoopbackRedirectUri(raw: unknown): string | null {
  if (typeof raw !== "string" || raw.length < 12 || raw.length > 512) return null;
  if (/[%*\\?#@\s]/.test(raw)) return null;
  const match = LOOPBACK_REDIRECT_RE.exec(raw);
  if (!match) return null;
  const port = Number(match[2]);
  if (!Number.isInteger(port) || port < 1 || port > 65535) return null;
  const path = match[3] || "";
  if (path.length < 2 || path.length > 256 || path.includes("//")) return null;
  if (/(?:^|\/)\.\.?(?:\/|$)/.test(path)) return null;
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    return null;
  }
  if (url.protocol !== "http:" || url.username || url.password || url.search || url.hash) return null;
  if (!["127.0.0.1", "localhost", "[::1]"].includes(url.hostname)) return null;
  return url.href === raw ? raw : null;
}

function mediaType(request: NextRequest): string {
  return (request.headers.get("content-type") || "").split(";")[0]!.trim().toLowerCase();
}
function originHeaderOk(request: NextRequest, origin: string): boolean {
  const raw = request.headers.get("origin");
  if (raw === null) return true;
  if (!raw || raw === "null") return false;
  try {
    const url = new URL(raw);
    return !url.username && !url.password && url.origin === origin;
  } catch {
    return false;
  }
}
type BodyResult = { ok: true; text: string } | { ok: false; tooLarge: boolean };
async function readBody(request: NextRequest, maxBytes: number): Promise<BodyResult> {
  const declared = Number(request.headers.get("content-length") || "");
  if (Number.isFinite(declared) && declared > maxBytes) return { ok: false, tooLarge: true };
  if (!request.body) return { ok: true, text: "" };
  const reader = request.body.getReader();
  const parts: Buffer[] = [];
  let total = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      if (!value) continue;
      total += value.byteLength;
      if (total > maxBytes) {
        await reader.cancel().catch(() => {});
        return { ok: false, tooLarge: true };
      }
      parts.push(Buffer.from(value));
    }
  } catch {
    return { ok: false, tooLarge: false };
  }
  try {
    return { ok: true, text: new TextDecoder("utf-8", { fatal: true }).decode(Buffer.concat(parts)) };
  } catch {
    return { ok: false, tooLarge: false };
  }
}
function parseSingleParams(raw: string): Map<string, string> | null {
  if (raw.length > 8192 || /%(?![0-9A-Fa-f]{2})/.test(raw)) return null;
  const map = new Map<string, string>();
  for (const [key, value] of new URLSearchParams(raw)) {
    if (!key || map.has(key) || !/^[A-Za-z0-9_.-]{1,64}$/.test(key) || value.length > 4096) return null;
    map.set(key, value);
  }
  return map;
}
function onlyKeys(map: Map<string, string>, allowed: Set<string>): boolean {
  for (const key of map.keys()) if (!allowed.has(key)) return false;
  return true;
}
async function allowRate(
  request: NextRequest,
  bucket: string,
  limit: number,
): Promise<{ ok: boolean; retryAfter: number }> {
  // 客户端 IP：nginx 在 X-Forwarded-For 右侧追加真实对端，左侧可被调用方伪造；优先 x-real-ip，
  // 否则取最右一个 XFF 项（与 web/lib/bff/guard.ts 的 extractClientIp 同口径）。
  const realIp = request.headers.get("x-real-ip")?.trim();
  const xffParts = (request.headers.get("x-forwarded-for") ?? "")
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean);
  const ip = (realIp || xffParts.at(-1) || "local").slice(0, 80) || "local";
  try {
    const result = await checkSlidingWindowLimit(`oauth:${bucket}:${hashOpaque(ip)}`, limit, 60);
    return { ok: result.allowed, retryAfter: Math.max(1, result.retryAfterSec || 1) };
  } catch {
    // 限流后端异常时 fail-closed（拒绝而非放行），避免通过制造后端错误绕过限流。
    return { ok: false, retryAfter: 60 };
  }
}
/** 动态客户端注册（DCR）总量上限：防止匿名注册无限增长。 */
export const MAX_OAUTH_CLIENTS = 2000;
/** 仅清理 30 天前创建且没有任何未过期授权/刷新/待处理请求的闲置客户端。 */
const STALE_OAUTH_CLIENT_SQL = `DELETE FROM bp_oauth_client AS c
  WHERE c.created_at < now() - interval '30 days'
    AND NOT EXISTS (
      SELECT 1 FROM bp_oauth_refresh_token t
       WHERE t.client_id = c.client_id AND t.expires_at > now()
    )
    AND NOT EXISTS (
      SELECT 1 FROM bp_oauth_auth_code a
       WHERE a.client_id = c.client_id AND a.expires_at > now()
    )
    AND NOT EXISTS (
      SELECT 1 FROM bp_oauth_pending_request p
       WHERE p.client_id = c.client_id AND p.expires_at > now()
    )`;

function cleanupSoon(): void {
  if (Math.random() > 0.05) return;
  for (const sql of [
    "DELETE FROM bp_oauth_pending_request WHERE expires_at < now() - interval '1 hour'",
    "DELETE FROM bp_oauth_auth_code WHERE expires_at < now() - interval '1 hour'",
    "DELETE FROM bp_oauth_refresh_token WHERE expires_at < now() - interval '30 days'",
    STALE_OAUTH_CLIENT_SQL,
  ]) {
    void pool.query(sql).catch(() => {});
  }
}

function json(body: unknown, status = 200, headers: Record<string, string> = {}): NextResponse {
  const res = NextResponse.json(body, { status, headers });
  res.headers.set("X-Content-Type-Options", "nosniff");
  res.headers.set("Vary", "Origin");
  return applyNoStore(res);
}
function oauthError(
  status: number,
  error: string,
  description?: string,
  headers: Record<string, string> = {},
): NextResponse {
  const body: Record<string, string> = { error };
  if (description) body.error_description = description;
  return json(body, status, headers);
}
function html(title: string, body: string, status = 200): NextResponse {
  const doc = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer"><title>${esc(title)}</title><style>body{font-family:system-ui,-apple-system,"PingFang SC",sans-serif;max-width:600px;margin:48px auto;padding:0 20px;color:#0f172a;line-height:1.65}h1{font-size:22px}.meta{background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:14px;word-break:break-all}button{font:inherit;padding:10px 18px;margin:10px 10px 0 0;border-radius:8px;border:1px solid #cbd5e1;background:#fff;cursor:pointer}button[value=approve]{background:#0f172a;color:#fff;border-color:#0f172a}small{color:#64748b}</style></head><body>${body}</body></html>`;
  const res = new NextResponse(doc, {
    status,
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Content-Security-Policy":
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
      "X-Frame-Options": "DENY",
      "X-Content-Type-Options": "nosniff",
      "Referrer-Policy": "no-referrer",
      Vary: "Cookie",
    },
  });
  return applyNoStore(res);
}
function errorPage(
  title: string,
  message: string,
  status: number,
  headers?: Record<string, string>,
): NextResponse {
  const res = html(title, `<h1>${esc(title)}</h1><p>${esc(message)}</p>`, status);
  if (headers) for (const [key, value] of Object.entries(headers)) res.headers.set(key, value);
  return res;
}
function redirectTo(uri: string, params: Record<string, string>, status = 303): NextResponse {
  const url = new URL(uri);
  for (const [key, value] of Object.entries(params)) url.searchParams.set(key, value);
  return applyNoStore(NextResponse.redirect(url, status));
}

export function buildAuthServerMetadata(origin: string) {
  return {
    issuer: origin,
    authorization_endpoint: `${origin}/oauth/authorize`,
    token_endpoint: `${origin}/oauth/token`,
    registration_endpoint: `${origin}/oauth/register`,
    revocation_endpoint: `${origin}/oauth/revoke`,
    response_types_supported: ["code"],
    grant_types_supported: ["authorization_code", "refresh_token"],
    code_challenge_methods_supported: ["S256"],
    token_endpoint_auth_methods_supported: ["none"],
    revocation_endpoint_auth_methods_supported: ["none"],
    scopes_supported: [OAUTH_SCOPE],
    authorization_response_iss_parameter_supported: true,
  };
}
export function buildProtectedResourceMetadata(origin: string) {
  return {
    resource: mcpResourceForOrigin(origin),
    authorization_servers: [origin],
    scopes_supported: [OAUTH_SCOPE],
    bearer_methods_supported: ["header"],
  };
}
export async function handleAuthServerMetadata(request: NextRequest): Promise<NextResponse> {
  const origin = oauthOrigin(request);
  if (!origin) return oauthError(503, "temporarily_unavailable");
  if (!originHeaderOk(request, origin)) return oauthError(403, "invalid_request");
  return json(buildAuthServerMetadata(origin));
}
export async function handleProtectedResourceMetadata(request: NextRequest): Promise<NextResponse> {
  const origin = oauthOrigin(request);
  if (!origin) return oauthError(503, "temporarily_unavailable");
  if (!originHeaderOk(request, origin)) return oauthError(403, "invalid_request");
  return json(buildProtectedResourceMetadata(origin));
}

function stringArray(value: unknown, allowed?: Set<string>): string[] | null {
  if (!Array.isArray(value) || value.length === 0 || value.length > 4) return null;
  const out: string[] = [];
  const seen = new Set<string>();
  for (const item of value) {
    if (typeof item !== "string" || item.length === 0 || item.length > 64) return null;
    if (seen.has(item) || (allowed && !allowed.has(item))) return null;
    seen.add(item);
    out.push(item);
  }
  return out;
}
export interface RegistrationMetadata {
  name: string;
  redirectUris: string[];
  grantTypes: string[];
}
export function validateRegistration(input: unknown): RegistrationMetadata | null {
  if (!input || typeof input !== "object" || Array.isArray(input)) return null;
  const obj = input as Record<string, unknown>;
  if (Object.prototype.hasOwnProperty.call(obj, "client_secret")) return null;
  if (Object.prototype.hasOwnProperty.call(obj, "client_id")) return null;
  if (!Array.isArray(obj.redirect_uris) || obj.redirect_uris.length < 1 || obj.redirect_uris.length > 8) {
    return null;
  }
  const redirectUris: string[] = [];
  const seen = new Set<string>();
  for (const item of obj.redirect_uris) {
    const uri = normalizeLoopbackRedirectUri(item);
    if (!uri || seen.has(uri)) return null;
    seen.add(uri);
    redirectUris.push(uri);
  }
  let name = "MCP 客户端";
  if (obj.client_name !== undefined) {
    if (typeof obj.client_name !== "string") return null;
    const trimmed = obj.client_name.trim();
    if (!trimmed || trimmed.length > 80 || /[\u0000-\u001f\u007f]/.test(trimmed)) return null;
    name = trimmed;
  }
  let grantTypes = ["authorization_code", "refresh_token"];
  if (obj.grant_types !== undefined) {
    const parsed = stringArray(obj.grant_types, new Set(["authorization_code", "refresh_token"]));
    if (!parsed || !parsed.includes("authorization_code")) return null;
    grantTypes = parsed;
  }
  if (obj.response_types !== undefined) {
    const parsed = stringArray(obj.response_types, new Set(["code"]));
    if (!parsed || parsed.length !== 1 || parsed[0] !== "code") return null;
  }
  if (obj.token_endpoint_auth_method !== undefined && obj.token_endpoint_auth_method !== "none") {
    return null;
  }
  if (obj.scope !== undefined && obj.scope !== OAUTH_SCOPE) return null;
  return { name, redirectUris, grantTypes };
}
export async function handleRegister(request: NextRequest): Promise<NextResponse> {
  try {
    const origin = oauthOrigin(request);
    if (!origin) return oauthError(503, "temporarily_unavailable");
    if (!originHeaderOk(request, origin)) return oauthError(403, "invalid_request");
    if (mediaType(request) !== "application/json") return oauthError(400, "invalid_client_metadata");
    const body = await readBody(request, 16384);
    if (!body.ok) {
      return oauthError(body.tooLarge ? 413 : 400, "invalid_client_metadata");
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(body.text);
    } catch {
      return oauthError(400, "invalid_client_metadata");
    }
    const meta = validateRegistration(parsed);
    if (!meta) return oauthError(400, "invalid_client_metadata", "客户端元数据无效");
    const rate = await allowRate(request, "register", 30);
    if (!rate.ok) {
      return oauthError(429, "temporarily_unavailable", "请求过于频繁", {
        "Retry-After": String(rate.retryAfter),
      });
    }
    try {
      const countRes = await pool.query<{ n: string }>(
        "SELECT count(*)::text AS n FROM bp_oauth_client",
      );
      if (Number(countRes.rows[0]?.n ?? 0) >= MAX_OAUTH_CLIENTS) {
        await pool.query(STALE_OAUTH_CLIENT_SQL);
        const againRes = await pool.query<{ n: string }>(
          "SELECT count(*)::text AS n FROM bp_oauth_client",
        );
        if (Number(againRes.rows[0]?.n ?? 0) >= MAX_OAUTH_CLIENTS) {
          return oauthError(429, "temporarily_unavailable", "客户端注册数量已达上限", {
            "Retry-After": "3600",
          });
        }
      }
    } catch {
      return oauthError(503, "temporarily_unavailable");
    }
    const clientId = `bp_mcp_client_${randomBytes(16).toString("hex")}`;
    try {
      await pool.query(
        `INSERT INTO bp_oauth_client (client_id, client_name, redirect_uris, grant_types)
         VALUES ($1, $2, $3, $4)`,
        [clientId, meta.name, meta.redirectUris, meta.grantTypes],
      );
    } catch {
      return oauthError(503, "temporarily_unavailable");
    }
    cleanupSoon();
    return json(
      {
        client_id: clientId,
        client_id_issued_at: Math.floor(Date.now() / 1000),
        client_name: meta.name,
        redirect_uris: meta.redirectUris,
        grant_types: meta.grantTypes,
        response_types: ["code"],
        token_endpoint_auth_method: "none",
        scope: OAUTH_SCOPE,
      },
      201,
    );
  } catch {
    return oauthError(503, "temporarily_unavailable");
  }
}

async function getClient(clientId: string): Promise<ClientRow | null> {
  if (!CLIENT_ID_RE.test(clientId)) return null;
  const result = await pool.query<ClientRow>(
    "SELECT client_id, client_name, redirect_uris, grant_types FROM bp_oauth_client WHERE client_id = $1",
    [clientId],
  );
  return result.rows[0] ?? null;
}
function accountHealthy(row: AccountRow | null | undefined, now = new Date()): row is AccountRow {
  if (!row || !row.is_eligible) return false;
  const checked = tsMs(row.last_checked_at);
  if (
    !Number.isFinite(checked) ||
    now.getTime() - checked > GITHUB_ELIGIBILITY_STALE_MS ||
    checked - now.getTime() > 5 * 60 * 1000
  ) {
    return false;
  }
  const created = row.github_created_at instanceof Date
    ? row.github_created_at
    : new Date(row.github_created_at);
  if (!Number.isFinite(created.getTime())) return false;
  return evaluateGitHubEligibility({
    createdAt: created,
    publicRepos: Number(row.public_repos) || 0,
    recentPublicEvents: Number(row.recent_public_events) || 0,
    now,
  }).eligible;
}
async function readAccount(githubId: number): Promise<AccountRow | null> {
  const result = await pool.query<AccountRow>(
    `SELECT ${ACCOUNT_COLS} FROM bp_github_user WHERE github_id = $1`,
    [githubId],
  );
  return result.rows[0] ?? null;
}
async function lockHealthyAccount(client: PoolClient, githubId: number): Promise<AccountRow | null> {
  const result = await client.query<AccountRow>(
    `SELECT ${ACCOUNT_COLS} FROM bp_github_user WHERE github_id = $1 FOR UPDATE`,
    [githubId],
  );
  const row = result.rows[0] ?? null;
  return accountHealthy(row) ? row : null;
}

function browserNonce(request: NextRequest): string | null {
  const value = request.cookies.get(OAUTH_BROWSER_COOKIE)?.value || "";
  return CODE_RE.test(value) ? value : null;
}
function setBrowserCookie(res: NextResponse, nonce: string, origin: string): void {
  res.cookies.set(OAUTH_BROWSER_COOKIE, nonce, {
    httpOnly: true,
    sameSite: "lax",
    secure: origin.startsWith("https://"),
    path: "/oauth",
    maxAge: PENDING_TTL_SEC,
  });
}
function clearBrowserCookie(res: NextResponse, origin: string): void {
  res.cookies.set(OAUTH_BROWSER_COOKIE, "", {
    httpOnly: true,
    sameSite: "lax",
    secure: origin.startsWith("https://"),
    path: "/oauth",
    maxAge: 0,
    expires: new Date(0),
  });
}
async function antiBotOk(request: NextRequest): Promise<boolean> {
  try {
    return (await verifyBffCookie(request.cookies.get(BFF_SIG_COOKIE)?.value)).valid;
  } catch {
    return false;
  }
}
function sessionHashFor(session: GitHubSessionClaims): string {
  return hashOpaque(`session:${session.githubId}:${session.sessionId || ""}`);
}
function csrfFor(requestId: string, browserNonceValue: string): string {
  return createHmac("sha256", getTokenPepper())
    .update(`oauth-csrf:${requestId}:${browserNonceValue}`, "utf8")
    .digest("base64url");
}
async function createPending(input: {
  clientId: string;
  redirectUri: string;
  state: string;
  codeChallenge: string;
  resource: string;
  session: GitHubSessionClaims | null;
}): Promise<{ requestId: string; nonce: string }> {
  const requestId = randomBytes(32).toString("base64url");
  const nonce = randomBytes(32).toString("base64url");
  const sessionHash = input.session ? sessionHashFor(input.session) : null;
  await pool.query(
    `INSERT INTO bp_oauth_pending_request
       (request_hash, client_id, redirect_uri, scope, state, code_challenge, resource,
        browser_hash, session_hash, github_id, expires_at)
     VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)`,
    [
      hashOpaque(`pending:${requestId}`),
      input.clientId,
      input.redirectUri,
      OAUTH_SCOPE,
      input.state,
      input.codeChallenge,
      input.resource,
      hashOpaque(`browser:${nonce}`),
      sessionHash,
      input.session ? input.session.githubId : null,
      new Date(Date.now() + PENDING_TTL_SEC * 1000),
    ],
  );
  return { requestId, nonce };
}
async function loadPending(requestId: string): Promise<PendingRow | null> {
  if (!CODE_RE.test(requestId)) return null;
  const result = await pool.query<PendingRow>(
    "SELECT * FROM bp_oauth_pending_request WHERE request_hash = $1",
    [hashOpaque(`pending:${requestId}`)],
  );
  return result.rows[0] ?? null;
}
function consentPage(args: {
  requestId: string;
  csrf: string;
  clientName: string;
  redirectUri: string;
  login: string;
}): string {
  return `<h1>授权 MCP 客户端</h1>
<p>已登录 GitHub 账号：<strong>${esc(args.login)}</strong></p>
<div class="meta">
<p><strong>客户端：</strong>${esc(args.clientName)}</p>
<p><strong>回调地址：</strong>${esc(args.redirectUri)}</p>
<p><strong>请求权限：</strong>市场只读（${esc(OAUTH_SCOPE)}）</p>
</div>
<p>批准后，该客户端可访问你的 MCP 行情数据。访问令牌有效期为 1 小时；在你撤销授权前，客户端可使用刷新凭据自动续期。每个账号最多保留 ${MAX_MCP_TOKENS_PER_USER} 个有效令牌。</p>
<form method="post" action="/oauth/authorize">
<input type="hidden" name="request" value="${esc(args.requestId)}">
<input type="hidden" name="csrf" value="${esc(args.csrf)}">
<button type="submit" name="decision" value="approve">批准授权</button>
<button type="submit" name="decision" value="deny">拒绝</button>
</form>
<p><small>授权不会自动完成。请确认你信任该客户端，且回调地址为本机回环地址。</small></p>`;
}
interface AuthorizeParams {
  clientId: string;
  redirectUri: string;
  state: string;
  codeChallenge: string;
  resource: string;
}
function parseAuthorizeParams(
  map: Map<string, string>,
  origin: string,
): { ok: true; value: AuthorizeParams } | { ok: false; message: string } {
  if (!onlyKeys(map, AUTHORIZE_KEYS)) return { ok: false, message: "包含不支持的参数" };
  if (map.get("response_type") !== "code") return { ok: false, message: "response_type 必须为 code" };
  const clientId = map.get("client_id") || "";
  if (!CLIENT_ID_RE.test(clientId)) return { ok: false, message: "client_id 无效" };
  const redirectUri = map.get("redirect_uri") || "";
  if (normalizeLoopbackRedirectUri(redirectUri) !== redirectUri) {
    return { ok: false, message: "redirect_uri 无效" };
  }
  const scope = map.get("scope");
  if (scope !== undefined && scope !== OAUTH_SCOPE) return { ok: false, message: "scope 无效" };
  const state = map.get("state") || "";
  if (!STATE_RE.test(state)) return { ok: false, message: "state 无效" };
  const codeChallenge = map.get("code_challenge") || "";
  if (!CHALLENGE_RE.test(codeChallenge)) return { ok: false, message: "code_challenge 无效" };
  if (map.get("code_challenge_method") !== "S256") {
    return { ok: false, message: "仅支持 S256 PKCE" };
  }
  const resource = map.get("resource") || "";
  if (resource !== mcpResourceForOrigin(origin)) return { ok: false, message: "resource 不匹配" };
  return { ok: true, value: { clientId, redirectUri, state, codeChallenge, resource } };
}
async function resumePending(
  request: NextRequest,
  requestId: string,
  origin: string,
): Promise<NextResponse> {
  const nonce = browserNonce(request);
  if (!nonce) return errorPage("授权会话无效", "请从客户端重新发起授权", 400);
  const pending = await loadPending(requestId);
  if (!pending || pending.consumed_at || tsMs(pending.expires_at) <= Date.now()) {
    return errorPage("授权请求已失效", "请从客户端重新发起授权", 400);
  }
  if (!safeEqual(pending.browser_hash, hashOpaque(`browser:${nonce}`))) {
    return errorPage("授权会话无效", "请从客户端重新发起授权", 403);
  }
  const client = await getClient(pending.client_id);
  if (
    !client ||
    !client.redirect_uris.includes(pending.redirect_uri) ||
    !client.grant_types.includes("authorization_code") ||
    pending.scope !== OAUTH_SCOPE ||
    pending.resource !== mcpResourceForOrigin(origin)
  ) {
    return errorPage("授权请求无效", "请重新发起授权", 400);
  }
  const session = await readGitHubSession(request);
  if (!session) {
    if (pending.github_id === null) {
      const loginUrl = new URL("/api/auth/github/login", origin);
      loginUrl.searchParams.set("returnTo", `/oauth/authorize?request=${requestId}`);
      return applyNoStore(NextResponse.redirect(loginUrl, 302));
    }
    return errorPage("登录状态已失效", "请从客户端重新发起授权", 401);
  }
  if (!(await antiBotOk(request))) {
    return errorPage("安全校验失败", "请刷新页面后重试", 403);
  }
  const sessionHash = sessionHashFor(session);
  if (pending.github_id !== null) {
    if (
      githubIdOf(pending.github_id) !== session.githubId ||
      !safeEqual(pending.session_hash || "", sessionHash)
    ) {
      return errorPage("授权会话不匹配", "请从客户端重新发起授权", 403);
    }
  } else {
    const updated = await pool.query(
      `UPDATE bp_oauth_pending_request
       SET github_id = $2, session_hash = $3
       WHERE request_hash = $1 AND github_id IS NULL AND session_hash IS NULL
         AND consumed_at IS NULL AND expires_at > now()
       RETURNING request_hash`,
      [pending.request_hash, session.githubId, sessionHash],
    );
    if ((updated.rowCount ?? 0) !== 1) {
      return errorPage("授权会话无效", "请从客户端重新发起授权", 403);
    }
  }
  const account = await readAccount(session.githubId);
  if (!account || !accountHealthy(account)) {
    return errorPage("账号不可用", "账号未通过校验或资格信息已过期，请重新登录后再授权", 403);
  }
  return html(
    "授权 MCP 客户端",
    consentPage({
      requestId,
      csrf: csrfFor(requestId, nonce),
      clientName: client.client_name,
      redirectUri: pending.redirect_uri,
      login: account.login,
    }),
  );
}
export async function handleAuthorizeGet(request: NextRequest): Promise<NextResponse> {
  try {
    const origin = oauthOrigin(request);
    if (!origin) return errorPage("服务暂时不可用", "OAuth 服务配置无效", 503);
    if (!originHeaderOk(request, origin)) return errorPage("请求被拒绝", "来源校验失败", 403);
    const params = parseSingleParams(request.nextUrl.search.slice(1));
    if (!params) return errorPage("请求无效", "参数格式错误或存在重复参数", 400);
    if (params.has("request")) {
      if (params.size !== 1) return errorPage("请求无效", "参数无效", 400);
      const requestId = params.get("request") || "";
      if (!CODE_RE.test(requestId)) return errorPage("请求无效", "授权请求无效", 400);
      const rate = await allowRate(request, "authorize-get", 60);
      if (!rate.ok) {
        return errorPage("请求过于频繁", "请稍后重试", 429, {
          "Retry-After": String(rate.retryAfter),
        });
      }
      return await resumePending(request, requestId, origin);
    }
    const parsed = parseAuthorizeParams(params, origin);
    if (!parsed.ok) return errorPage("请求无效", parsed.message, 400);
    const rate = await allowRate(request, "authorize-get", 60);
    if (!rate.ok) {
      return errorPage("请求过于频繁", "请稍后重试", 429, {
        "Retry-After": String(rate.retryAfter),
      });
    }
    const client = await getClient(parsed.value.clientId);
    if (
      !client ||
      !client.redirect_uris.includes(parsed.value.redirectUri) ||
      !client.grant_types.includes("authorization_code")
    ) {
      return errorPage("请求无效", "客户端或回调地址无效", 400);
    }
    const session = await readGitHubSession(request);
    if (session) {
      if (!(await antiBotOk(request))) {
        return errorPage("安全校验失败", "请刷新页面后重试", 403);
      }
      const account = await readAccount(session.githubId);
      if (!account || !accountHealthy(account)) {
        return errorPage("账号不可用", "账号未通过校验或资格信息已过期，请重新登录后再授权", 403);
      }
      const pending = await createPending({
        clientId: parsed.value.clientId,
        redirectUri: parsed.value.redirectUri,
        state: parsed.value.state,
        codeChallenge: parsed.value.codeChallenge,
        resource: parsed.value.resource,
        session,
      });
      cleanupSoon();
      const res = html(
        "授权 MCP 客户端",
        consentPage({
          requestId: pending.requestId,
          csrf: csrfFor(pending.requestId, pending.nonce),
          clientName: client.client_name,
          redirectUri: parsed.value.redirectUri,
          login: account.login,
        }),
      );
      setBrowserCookie(res, pending.nonce, origin);
      return res;
    }
    const pending = await createPending({
      clientId: parsed.value.clientId,
      redirectUri: parsed.value.redirectUri,
      state: parsed.value.state,
      codeChallenge: parsed.value.codeChallenge,
      resource: parsed.value.resource,
      session: null,
    });
    cleanupSoon();
    const loginUrl = new URL("/api/auth/github/login", origin);
    loginUrl.searchParams.set("returnTo", `/oauth/authorize?request=${pending.requestId}`);
    const res = NextResponse.redirect(loginUrl, 302);
    setBrowserCookie(res, pending.nonce, origin);
    return applyNoStore(res);
  } catch {
    return errorPage("服务暂时不可用", "请稍后重试", 503);
  }
}
export async function handleAuthorizePost(request: NextRequest): Promise<NextResponse> {
  try {
    const origin = oauthOrigin(request);
    if (!origin) return errorPage("服务暂时不可用", "OAuth 服务配置无效", 503);
    if (!originHeaderOk(request, origin)) return errorPage("请求被拒绝", "来源校验失败", 403);
    if (!validateMutationOrigin(request).ok) return errorPage("请求被拒绝", "同源校验失败", 403);
    if (mediaType(request) !== "application/x-www-form-urlencoded") {
      return errorPage("请求无效", "Content-Type 无效", 400);
    }
    const body = await readBody(request, 4096);
    if (!body.ok) {
      return errorPage("请求无效", "请求体无效", body.tooLarge ? 413 : 400);
    }
    const params = parseSingleParams(body.text);
    if (!params || !onlyKeys(params, CONSENT_KEYS)) {
      return errorPage("请求无效", "参数无效", 400);
    }
    const requestId = params.get("request") || "";
    const csrf = params.get("csrf") || "";
    const decision = params.get("decision") || "";
    if (!CODE_RE.test(requestId) || !CODE_RE.test(csrf) || (decision !== "approve" && decision !== "deny")) {
      return errorPage("请求无效", "参数无效", 400);
    }
    const rate = await allowRate(request, "authorize-post", 60);
    if (!rate.ok) {
      return errorPage("请求过于频繁", "请稍后重试", 429, {
        "Retry-After": String(rate.retryAfter),
      });
    }
    const nonce = browserNonce(request);
    if (!nonce) return errorPage("授权会话无效", "请重新发起授权", 403);
    const session = await readGitHubSession(request);
    if (!session) return errorPage("请先登录", "登录状态已失效，请重新发起授权", 401);
    if (!(await antiBotOk(request))) return errorPage("安全校验失败", "请刷新页面后重试", 403);
    if (!safeEqual(csrf, csrfFor(requestId, nonce))) {
      return errorPage("请求被拒绝", "CSRF 校验失败", 403);
    }
    const conn = await pool.connect();
    let tx = false;
    const fail = async (status: number, message: string): Promise<NextResponse> => {
      if (tx) {
        await conn.query("ROLLBACK").catch(() => {});
        tx = false;
      }
      return errorPage("授权未完成", message, status);
    };
    try {
      await conn.query("BEGIN");
      tx = true;
      const hash = hashOpaque(`pending:${requestId}`);
      const pendingResult = await conn.query<PendingRow>(
        "SELECT * FROM bp_oauth_pending_request WHERE request_hash = $1 FOR UPDATE",
        [hash],
      );
      const row = pendingResult.rows[0];
      if (!row || row.consumed_at || tsMs(row.expires_at) <= Date.now()) {
        return await fail(400, "授权请求已失效，请重新发起授权");
      }
      if (
        !safeEqual(row.browser_hash, hashOpaque(`browser:${nonce}`)) ||
        githubIdOf(row.github_id) !== session.githubId ||
        !safeEqual(row.session_hash || "", sessionHashFor(session)) ||
        row.scope !== OAUTH_SCOPE ||
        row.resource !== mcpResourceForOrigin(origin)
      ) {
        return await fail(403, "授权会话不匹配，请重新发起授权");
      }
      const clientResult = await conn.query<ClientRow>(
        "SELECT client_id, client_name, redirect_uris, grant_types FROM bp_oauth_client WHERE client_id = $1",
        [row.client_id],
      );
      const client = clientResult.rows[0];
      if (
        !client ||
        !client.redirect_uris.includes(row.redirect_uri) ||
        !client.grant_types.includes("authorization_code")
      ) {
        return await fail(400, "客户端或回调地址无效");
      }
      const consumed = await conn.query(
        `UPDATE bp_oauth_pending_request
         SET consumed_at = now()
         WHERE request_hash = $1 AND consumed_at IS NULL AND expires_at > now()
         RETURNING request_hash`,
        [hash],
      );
      if ((consumed.rowCount ?? 0) !== 1) return await fail(400, "授权请求已失效");
      if (decision === "deny") {
        await conn.query("COMMIT");
        tx = false;
        const res = redirectTo(row.redirect_uri, {
          error: "access_denied",
          state: row.state,
          iss: origin,
        });
        clearBrowserCookie(res, origin);
        return res;
      }
      const account = await lockHealthyAccount(conn, session.githubId);
      if (!account) {
        return await fail(403, "账号未通过校验或资格已过期，请重新登录后再授权");
      }
      const active = await conn.query<{ count: number }>(
        `SELECT COUNT(*)::integer AS count
         FROM bp_api_token
         WHERE github_id = $1 AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now())`,
        [session.githubId],
      );
      if ((active.rows[0]?.count ?? 0) >= MAX_MCP_TOKENS_PER_USER) {
        return await fail(
          400,
          `每个 GitHub 账号最多保留 ${MAX_MCP_TOKENS_PER_USER} 个有效令牌，请先在 /mcp 撤销旧令牌`,
        );
      }
      const code = randomBytes(32).toString("base64url");
      await conn.query(
        `INSERT INTO bp_oauth_auth_code
           (code_hash, client_id, github_id, redirect_uri, scope, resource, code_challenge, expires_at)
         VALUES ($1,$2,$3,$4,$5,$6,$7,$8)`,
        [
          hashOpaque(`code:${code}`),
          row.client_id,
          session.githubId,
          row.redirect_uri,
          OAUTH_SCOPE,
          row.resource,
          row.code_challenge,
          new Date(Date.now() + CODE_TTL_SEC * 1000),
        ],
      );
      await conn.query("COMMIT");
      tx = false;
      cleanupSoon();
      const res = redirectTo(row.redirect_uri, {
        code,
        state: row.state,
        iss: origin,
      });
      clearBrowserCookie(res, origin);
      return res;
    } catch {
      if (tx) await conn.query("ROLLBACK").catch(() => {});
      return errorPage("服务暂时不可用", "请稍后重试", 503);
    } finally {
      conn.release();
    }
  } catch {
    return errorPage("服务暂时不可用", "请稍后重试", 503);
  }
}

function oauthTokenName(clientName: string): string {
  const clean = clientName.replace(/[\u0000-\u001f\u007f]/g, " ").replace(/\s+/g, " ").trim();
  return (`MCP OAuth · ${clean || "Client"}`).slice(0, 60);
}
async function countActiveTokens(client: PoolClient, githubId: number): Promise<number> {
  const result = await client.query<{ count: number }>(
    `SELECT COUNT(*)::integer AS count
     FROM bp_api_token
     WHERE github_id = $1 AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now())`,
    [githubId],
  );
  return result.rows[0]?.count ?? 0;
}
async function issueTokens(
  client: PoolClient,
  input: {
    clientId: string;
    clientName: string;
    githubId: number;
    userId: string | null;
    resource: string;
    familyId: string;
  },
): Promise<IssuedTokens> {
  const hex = randomBytes(16).toString("hex");
  const accessToken = `bp_mcp_${hex}`;
  const inserted = await client.query<{ token_id: string }>(
    `INSERT INTO bp_api_token
       (name, prefix, token_hash, scopes, github_id, user_id, daily_quota, expires_at)
     VALUES ($1,$2,$3,$4::text[],$5,$6,$7,$8)
     RETURNING token_id`,
    [
      oauthTokenName(input.clientName),
      hex.slice(0, 8),
      hashApiToken(accessToken),
      [...MCP_REQUIRED_SCOPES],
      input.githubId,
      input.userId,
      MCP_DAILY_QUOTA,
      new Date(Date.now() + ACCESS_TOKEN_TTL_SEC * 1000),
    ],
  );
  const tokenId = inserted.rows[0]?.token_id;
  if (!tokenId) throw new Error("access token insert failed");
  const refreshToken = `${REFRESH_PREFIX}${randomBytes(32).toString("hex")}`;
  await client.query(
    `INSERT INTO bp_oauth_refresh_token
       (refresh_id, token_hash, family_id, client_id, github_id, resource, scope,
        access_token_id, expires_at)
     VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)`,
    [
      randomUUID(),
      hashOpaque(`refresh:${refreshToken}`),
      input.familyId,
      input.clientId,
      input.githubId,
      input.resource,
      OAUTH_SCOPE,
      tokenId,
      new Date(Date.now() + REFRESH_TTL_SEC * 1000),
    ],
  );
  return { accessToken, refreshToken };
}
function tokenSuccess(issued: IssuedTokens, includeRefresh: boolean): NextResponse {
  const body: Record<string, unknown> = {
    access_token: issued.accessToken,
    token_type: "Bearer",
    expires_in: ACCESS_TOKEN_TTL_SEC,
    scope: OAUTH_SCOPE,
  };
  if (includeRefresh) body.refresh_token = issued.refreshToken;
  return json(body);
}
async function revokeFamily(client: PoolClient, familyId: string): Promise<void> {
  await client.query(
    "UPDATE bp_oauth_refresh_token SET revoked_at = COALESCE(revoked_at, now()) WHERE family_id = $1",
    [familyId],
  );
  await client.query(
    `UPDATE bp_api_token t
     SET revoked_at = now()
     FROM bp_oauth_refresh_token r
     WHERE r.access_token_id = t.token_id AND r.family_id = $1 AND t.revoked_at IS NULL`,
    [familyId],
  );
}
async function exchangeCode(
  params: Map<string, string>,
  clientId: string,
  origin: string,
  client: ClientRow,
): Promise<NextResponse> {
  const code = params.get("code") || "";
  const redirectUri = params.get("redirect_uri") || "";
  const verifier = params.get("code_verifier") || "";
  const resource = params.get("resource") || "";
  const conn = await pool.connect();
  let tx = false;
  try {
    await conn.query("BEGIN");
    tx = true;
    const hash = hashOpaque(`code:${code}`);
    const result = await conn.query<AuthCodeRow>(
      "SELECT * FROM bp_oauth_auth_code WHERE code_hash = $1 FOR UPDATE",
      [hash],
    );
    const row = result.rows[0];
    const rollback = async () => {
      if (tx) {
        await conn.query("ROLLBACK").catch(() => {});
        tx = false;
      }
    };
    if (!row || row.consumed_at || tsMs(row.expires_at) <= Date.now()) {
      await rollback();
      return oauthError(400, "invalid_grant");
    }
    if (
      row.client_id !== clientId ||
      row.client_id !== client.client_id ||
      row.redirect_uri !== redirectUri ||
      row.resource !== resource ||
      row.resource !== mcpResourceForOrigin(origin) ||
      row.scope !== OAUTH_SCOPE ||
      !verifyPkceS256(verifier, row.code_challenge)
    ) {
      await rollback();
      return oauthError(400, "invalid_grant");
    }
    const githubId = githubIdOf(row.github_id);
    if (!githubId) {
      await rollback();
      return oauthError(400, "invalid_grant");
    }
    const account = await lockHealthyAccount(conn, githubId);
    if (!account) {
      await rollback();
      return oauthError(400, "invalid_grant");
    }
    if ((await countActiveTokens(conn, githubId)) >= MAX_MCP_TOKENS_PER_USER) {
      await rollback();
      return oauthError(400, "invalid_grant", "有效令牌数量已达上限");
    }
    const consumed = await conn.query(
      `UPDATE bp_oauth_auth_code
       SET consumed_at = now()
       WHERE code_hash = $1 AND consumed_at IS NULL AND expires_at > now()
       RETURNING code_hash`,
      [hash],
    );
    if ((consumed.rowCount ?? 0) !== 1) {
      await rollback();
      return oauthError(400, "invalid_grant");
    }
    const issued = await issueTokens(conn, {
      clientId,
      clientName: client.client_name,
      githubId,
      userId: account.user_id,
      resource,
      familyId: randomUUID(),
    });
    await conn.query("COMMIT");
    tx = false;
    cleanupSoon();
    return tokenSuccess(issued, client.grant_types.includes("refresh_token"));
  } catch {
    if (tx) await conn.query("ROLLBACK").catch(() => {});
    return oauthError(500, "server_error");
  } finally {
    conn.release();
  }
}
async function rotateRefresh(
  params: Map<string, string>,
  clientId: string,
  origin: string,
  client: ClientRow,
): Promise<NextResponse> {
  const raw = params.get("refresh_token") || "";
  const resource = params.get("resource") || "";
  const conn = await pool.connect();
  let tx = false;
  try {
    await conn.query("BEGIN");
    tx = true;
    const result = await conn.query<RefreshRow>(
      `SELECT r.refresh_id, r.family_id, r.client_id, r.github_id, r.resource, r.scope,
              r.access_token_id, r.expires_at, r.rotated_at, r.revoked_at,
              t.revoked_at AS linked_revoked_at
       FROM bp_oauth_refresh_token r
       JOIN bp_api_token t ON t.token_id = r.access_token_id
       WHERE r.token_hash = $1
       FOR UPDATE OF r, t`,
      [hashOpaque(`refresh:${raw}`)],
    );
    const row = result.rows[0];
    const rollback = async () => {
      if (tx) {
        await conn.query("ROLLBACK").catch(() => {});
        tx = false;
      }
    };
    if (!row || row.client_id !== clientId || row.client_id !== client.client_id) {
      await rollback();
      return oauthError(400, "invalid_grant");
    }
    if (row.rotated_at || row.revoked_at) {
      await revokeFamily(conn, row.family_id);
      await conn.query("COMMIT");
      tx = false;
      return oauthError(400, "invalid_grant");
    }
    if (tsMs(row.expires_at) <= Date.now()) {
      await rollback();
      return oauthError(400, "invalid_grant");
    }
    if (row.resource !== resource || row.resource !== mcpResourceForOrigin(origin)) {
      await rollback();
      return oauthError(400, "invalid_target");
    }
    if (row.scope !== OAUTH_SCOPE) {
      await rollback();
      return oauthError(400, "invalid_grant");
    }
    if (row.linked_revoked_at) {
      await revokeFamily(conn, row.family_id);
      await conn.query("COMMIT");
      tx = false;
      return oauthError(400, "invalid_grant");
    }
    const githubId = githubIdOf(row.github_id);
    if (!githubId) {
      await rollback();
      return oauthError(400, "invalid_grant");
    }
    const account = await lockHealthyAccount(conn, githubId);
    if (!account) {
      await rollback();
      return oauthError(400, "invalid_grant");
    }
    await conn.query(
      "UPDATE bp_api_token SET revoked_at = now() WHERE token_id = $1 AND revoked_at IS NULL",
      [row.access_token_id],
    );
    if ((await countActiveTokens(conn, githubId)) >= MAX_MCP_TOKENS_PER_USER) {
      await rollback();
      return oauthError(400, "invalid_grant", "有效令牌数量已达上限");
    }
    const issued = await issueTokens(conn, {
      clientId,
      clientName: client.client_name,
      githubId,
      userId: account.user_id,
      resource: row.resource,
      familyId: row.family_id,
    });
    await conn.query(
      "UPDATE bp_oauth_refresh_token SET rotated_at = now() WHERE refresh_id = $1",
      [row.refresh_id],
    );
    await conn.query("COMMIT");
    tx = false;
    cleanupSoon();
    return tokenSuccess(issued, true);
  } catch {
    if (tx) await conn.query("ROLLBACK").catch(() => {});
    return oauthError(500, "server_error");
  } finally {
    conn.release();
  }
}
export async function handleToken(request: NextRequest): Promise<NextResponse> {
  try {
    const origin = oauthOrigin(request);
    if (!origin) return oauthError(503, "temporarily_unavailable");
    if (!originHeaderOk(request, origin)) return oauthError(403, "invalid_request");
    if (request.headers.get("authorization")) return oauthError(401, "invalid_client");
    if (mediaType(request) !== "application/x-www-form-urlencoded") {
      return oauthError(400, "invalid_request");
    }
    const body = await readBody(request, 8192);
    if (!body.ok) return oauthError(body.tooLarge ? 413 : 400, "invalid_request");
    const params = parseSingleParams(body.text);
    if (!params) return oauthError(400, "invalid_request");
    if (params.has("client_secret") || params.has("client_assertion")) {
      return oauthError(401, "invalid_client");
    }
    const grant = params.get("grant_type") || "";
    if (!grant) return oauthError(400, "invalid_request");
    if (grant !== "authorization_code" && grant !== "refresh_token") {
      return oauthError(400, "unsupported_grant_type");
    }
    const clientId = params.get("client_id") || "";
    if (!clientId) return oauthError(400, "invalid_request");
    if (!CLIENT_ID_RE.test(clientId)) return oauthError(401, "invalid_client");
    if (!onlyKeys(params, grant === "authorization_code" ? AUTH_CODE_KEYS : REFRESH_KEYS)) {
      return oauthError(400, "invalid_request");
    }
    const resource = params.get("resource") || "";
    const scopeParam = params.get("scope");
    if (scopeParam !== undefined && scopeParam !== OAUTH_SCOPE) {
      return oauthError(400, "invalid_scope");
    }
    if (grant === "authorization_code") {
      const code = params.get("code") || "";
      const redirectUri = params.get("redirect_uri") || "";
      const verifier = params.get("code_verifier") || "";
      if (!code || !redirectUri || !verifier || !resource) {
        return oauthError(400, "invalid_request");
      }
      if (
        !CODE_RE.test(code) ||
        !VERIFIER_RE.test(verifier) ||
        normalizeLoopbackRedirectUri(redirectUri) !== redirectUri
      ) {
        return oauthError(400, "invalid_request");
      }
      if (resource !== mcpResourceForOrigin(origin)) return oauthError(400, "invalid_target");
    } else {
      const refreshToken = params.get("refresh_token") || "";
      if (!refreshToken || !resource) return oauthError(400, "invalid_request");
      if (!REFRESH_TOKEN_RE.test(refreshToken)) return oauthError(400, "invalid_grant");
      if (resource !== mcpResourceForOrigin(origin)) return oauthError(400, "invalid_target");
    }
    const rate = await allowRate(request, "token", 120);
    if (!rate.ok) {
      return oauthError(429, "temporarily_unavailable", "请求过于频繁", {
        "Retry-After": String(rate.retryAfter),
      });
    }
    const client = await getClient(clientId);
    if (!client) return oauthError(401, "invalid_client");
    if (!client.grant_types.includes(grant)) return oauthError(400, "unauthorized_client");
    return grant === "authorization_code"
      ? await exchangeCode(params, clientId, origin, client)
      : await rotateRefresh(params, clientId, origin, client);
  } catch {
    return oauthError(500, "server_error");
  }
}
export async function handleRevoke(request: NextRequest): Promise<NextResponse> {
  try {
    const origin = oauthOrigin(request);
    if (!origin) return oauthError(503, "temporarily_unavailable");
    if (!originHeaderOk(request, origin)) return oauthError(403, "invalid_request");
    if (request.headers.get("authorization")) return oauthError(401, "invalid_client");
    if (mediaType(request) !== "application/x-www-form-urlencoded") {
      return oauthError(400, "invalid_request");
    }
    const body = await readBody(request, 4096);
    if (!body.ok) return oauthError(body.tooLarge ? 413 : 400, "invalid_request");
    const params = parseSingleParams(body.text);
    if (!params) return oauthError(400, "invalid_request");
    if (params.has("client_secret")) return oauthError(401, "invalid_client");
    if (!onlyKeys(params, REVOKE_KEYS)) return oauthError(400, "invalid_request");
    const token = params.get("token") || "";
    const clientId = params.get("client_id") || "";
    if (!token || token.length > 256 || !CLIENT_ID_RE.test(clientId)) {
      return oauthError(400, "invalid_request");
    }
    const rate = await allowRate(request, "revoke", 60);
    if (!rate.ok) {
      return oauthError(429, "temporarily_unavailable", "请求过于频繁", {
        "Retry-After": String(rate.retryAfter),
      });
    }
    if (!REFRESH_TOKEN_RE.test(token) && !ACCESS_TOKEN_RE.test(token)) {
      return json({ revoked: true });
    }
    const conn = await pool.connect();
    let tx = false;
    try {
      await conn.query("BEGIN");
      tx = true;
      let familyId: string | null = null;
      if (REFRESH_TOKEN_RE.test(token)) {
        const result = await conn.query<{ family_id: string }>(
          `SELECT family_id FROM bp_oauth_refresh_token
           WHERE token_hash = $1 AND client_id = $2
           LIMIT 1`,
          [hashOpaque(`refresh:${token}`), clientId],
        );
        familyId = result.rows[0]?.family_id ?? null;
      } else {
        const result = await conn.query<{ family_id: string }>(
          `SELECT r.family_id
           FROM bp_api_token t
           JOIN bp_oauth_refresh_token r ON r.access_token_id = t.token_id
           WHERE t.prefix = $1 AND t.token_hash = $2 AND r.client_id = $3
           LIMIT 1`,
          [token.slice(7, 15), hashApiToken(token), clientId],
        );
        familyId = result.rows[0]?.family_id ?? null;
      }
      if (familyId) await revokeFamily(conn, familyId);
      await conn.query("COMMIT");
      tx = false;
      return json({ revoked: true });
    } catch {
      if (tx) await conn.query("ROLLBACK").catch(() => {});
      return oauthError(500, "server_error");
    } finally {
      conn.release();
    }
  } catch {
    return oauthError(500, "server_error");
  }
}
