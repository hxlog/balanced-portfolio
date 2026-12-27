import { db } from "@/lib/db";
import { bpMcpCallLog } from "@/lib/db/schema";
import { verifyApiToken, type VerifiedApiToken } from "@/lib/bff/api-token";
import { checkSlidingWindowLimit } from "@/lib/rate-limit";
import { releaseMcp, reserveMcp, type McpReservation } from "./quota";
import * as toolsModule from "./tools";
import { executeMcpTool, MCP_TOOL_DEFINITIONS } from "./tools";

export const MCP_SUPPORTED_PROTOCOL_VERSIONS = [
  "2025-03-26",
  "2025-06-18",
  "2025-11-25",
] as const;

export type McpProtocolVersion = (typeof MCP_SUPPORTED_PROTOCOL_VERSIONS)[number];
export const MCP_PROTOCOL_VERSION: McpProtocolVersion = "2025-11-25";
export const MCP_SCOPE = "market.read";
export const MCP_REQUIRED_SCOPES = ["quotes", "valuation", "percentile"] as const;
export const MCP_MAX_BODY_BYTES = 32 * 1024;
export const MCP_RPM_LIMIT = 15;
export const MCP_MAX_CONCURRENT = 2;
/**
 * Per-account hard gate covering EVERY authenticated MCP POST (including
 * malformed JSON, invalid params, unknown tools and batch/unsupported
 * protocol requests that return before quota reservation). Legitimate usage
 * peaks at 15 tool + 30 protocol calls/min, so 60 leaves headroom while
 * bounding the audit-log insert rate for invalid requests.
 */
export const MCP_ACCOUNT_RPM_LIMIT = 60;

const RESOURCE_METADATA_PATH = "/.well-known/oauth-protected-resource/mcp";
const PRODUCTION_SITE_ORIGIN = "https://xushilu.com";
const DEV_SITE_ORIGIN = "http://localhost:3000";

export interface JsonRpcRequest {
  jsonrpc: "2.0";
  id?: string | number | null;
  method: string;
  params?: Record<string, unknown>;
}

export interface JsonRpcResponse {
  jsonrpc: "2.0";
  id: string | number | null;
  result?: unknown;
  error?: {
    code: number;
    message: string;
    data?: unknown;
  };
}

export interface McpHandleOutcome {
  status: number;
  headers: Record<string, string>;
  body: JsonRpcResponse | JsonRpcResponse[] | null;
}

type HeaderInput = Headers | Record<string, string | undefined>;

export interface McpPostParams {
  authorizationHeader: string | null;
  rawBody: unknown;
  origin?: string | null;
  accept?: string | null;
  contentType?: string | null;
  protocolVersionHeader?: string | null;
  headers?: HeaderInput;
}

function rpcError(
  id: string | number | null,
  code: number,
  message: string,
  data?: unknown,
): JsonRpcResponse {
  return {
    jsonrpc: "2.0",
    id,
    error: data !== undefined ? { code, message, data } : { code, message },
  };
}

function isSupportedProtocolVersion(value: string): value is McpProtocolVersion {
  return (MCP_SUPPORTED_PROTOCOL_VERSIONS as readonly string[]).includes(value);
}

function parseOrigin(raw: string | undefined | null): string | null {
  if (!raw) return null;
  try {
    const url = new URL(raw.trim());
    if (url.protocol !== "http:" && url.protocol !== "https:") return null;
    if (url.username || url.password) return null;
    return url.origin;
  } catch {
    return null;
  }
}

export function getTrustedSiteOrigin(): string {
  return parseOrigin(process.env.BP_SITE_URL) ?? PRODUCTION_SITE_ORIGIN;
}

function isAllowedOriginHeader(origin: string | null, trusted: string): boolean {
  if (origin === null) return true;
  const raw = origin.trim();
  if (!raw || raw === "null") return false;
  try {
    const url = new URL(raw);
    if (
      (url.protocol !== "http:" && url.protocol !== "https:") ||
      url.username ||
      url.password
    ) {
      return false;
    }
    if (raw !== url.origin) return false;
    if (url.origin === trusted) return true;
    return (
      process.env.NODE_ENV !== "production" &&
      !process.env.BP_SITE_URL?.trim() &&
      url.origin === DEV_SITE_ORIGIN
    );
  } catch {
    return false;
  }
}

function wwwAuthenticate(
  trusted: string,
  error?: "invalid_token" | "insufficient_scope",
): string {
  const prefix = error ? `Bearer error="${error}", ` : "Bearer ";
  return `${prefix}resource_metadata="${trusted}${RESOURCE_METADATA_PATH}", scope="${MCP_SCOPE}"`;
}

function baseHeaders(
  protocolVersion: McpProtocolVersion = MCP_PROTOCOL_VERSION,
): Record<string, string> {
  return {
    "Cache-Control": "no-store",
    "MCP-Protocol-Version": protocolVersion,
  };
}

function rpcOutcome(
  status: number,
  id: string | number | null,
  code: number,
  message: string,
  extraHeaders: Record<string, string> = {},
  data?: unknown,
  protocolVersion: McpProtocolVersion = MCP_PROTOCOL_VERSION,
): McpHandleOutcome {
  return {
    status,
    headers: { ...baseHeaders(protocolVersion), ...extraHeaders },
    body: rpcError(id, code, message, data),
  };
}

function toResponse(outcome: McpHandleOutcome): Response {
  const headers = new Headers();
  headers.set("Cache-Control", "no-store");
  headers.set(
    "MCP-Protocol-Version",
    outcome.headers["MCP-Protocol-Version"] ?? MCP_PROTOCOL_VERSION,
  );
  for (const [key, value] of Object.entries(outcome.headers)) {
    const lower = key.toLowerCase();
    if (lower === "cache-control" || lower === "mcp-protocol-version") continue;
    headers.set(key, value);
  }
  if (outcome.body !== null) headers.set("Content-Type", "application/json");
  return new Response(
    outcome.body === null ? null : JSON.stringify(outcome.body),
    { status: outcome.status, headers },
  );
}

function isJsonContentType(value: string | null): boolean {
  if (!value) return false;
  const mediaType = value.split(";")[0]?.trim().toLowerCase();
  return mediaType === "application/json";
}

function acceptsJson(value: string | null): boolean {
  if (!value) return false;
  return value.split(",").some((part) => {
    const mediaType = part.split(";")[0]?.trim().toLowerCase();
    return (
      mediaType === "application/json" ||
      mediaType === "application/*" ||
      mediaType === "*/*"
    );
  });
}

function readHeaderFrom(source: HeaderInput, name: string): string | null {
  if (typeof (source as Headers).get === "function") {
    return (source as Headers).get(name);
  }
  const record = source as Record<string, string | undefined>;
  const key = Object.keys(record).find((k) => k.toLowerCase() === name);
  return key ? record[key] ?? null : null;
}

async function readLimitedJson(
  request: Request,
): Promise<{ ok: true; value: unknown } | { ok: false; status: 400 | 413 }> {
  const contentLength = request.headers.get("content-length");
  if (contentLength !== null) {
    const declared = Number(contentLength);
    if (Number.isFinite(declared) && declared > MCP_MAX_BODY_BYTES) {
      return { ok: false, status: 413 };
    }
  }
  const reader = request.body?.getReader();
  if (!reader) return { ok: false, status: 400 };

  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (!value) continue;
      total += value.byteLength;
      if (total > MCP_MAX_BODY_BYTES) {
        try {
          await reader.cancel();
        } catch {
          /* ignore cancel failure */
        }
        return { ok: false, status: 413 };
      }
      chunks.push(value);
    }
  } catch {
    return { ok: false, status: 400 };
  } finally {
    try {
      reader.releaseLock();
    } catch {
      /* ignore release failure */
    }
  }

  const merged = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    merged.set(chunk, offset);
    offset += chunk.byteLength;
  }
  let text: string;
  try {
    text = new TextDecoder("utf-8", { fatal: true }).decode(merged);
  } catch {
    return { ok: false, status: 400 };
  }
  if (!text.trim()) return { ok: false, status: 400 };
  try {
    return { ok: true, value: JSON.parse(text) as unknown };
  } catch {
    return { ok: false, status: 400 };
  }
}

type WindowLike = { limit?: number; remaining?: number; resetEpoch?: number };
type UsageLike = {
  limits?: {
    concurrent?: number;
    tool?: { perMinute?: number; perDay?: number };
    protocol?: { perMinute?: number };
  };
  tool?: { second?: WindowLike; minute?: WindowLike; day?: WindowLike };
  protocol?: { second?: WindowLike; minute?: WindowLike };
  concurrency?: { limit?: number; remaining?: number; recoverEpoch?: number };
};

function safeNumber(value: unknown, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

function headersForReservation(
  reservation: McpReservation,
  kind: "tool" | "protocol",
): Record<string, string> {
  const usage = reservation.usage as unknown as UsageLike;
  const kindUsage = kind === "tool" ? usage.tool : usage.protocol;
  const reason = reservation.reason;
  const now = Math.floor(Date.now() / 1000);
  const fallbackMinute =
    kind === "tool"
      ? safeNumber(usage.limits?.tool?.perMinute, 15)
      : safeNumber(usage.limits?.protocol?.perMinute, 30);

  let limit = fallbackMinute;
  let remaining = 0;
  let reset = now + 60;

  if (reason === "concurrent") {
    limit = safeNumber(
      usage.limits?.concurrent,
      safeNumber(usage.concurrency?.limit, 2),
    );
    remaining = safeNumber(usage.concurrency?.remaining, 0);
    reset = safeNumber(
      usage.concurrency?.recoverEpoch,
      now + Math.max(1, reservation.retryAfter),
    );
  } else if (reason === "day" && kind === "tool") {
    const day = usage.tool?.day;
    limit = safeNumber(day?.limit, safeNumber(usage.limits?.tool?.perDay, 100));
    remaining = safeNumber(day?.remaining, 0);
    reset = safeNumber(day?.resetEpoch, now + Math.max(1, reservation.retryAfter));
  } else if (reason === "second") {
    const second = kindUsage?.second;
    limit = safeNumber(second?.limit, kind === "tool" ? 2 : 5);
    remaining = safeNumber(second?.remaining, 0);
    reset = safeNumber(second?.resetEpoch, now + Math.max(1, reservation.retryAfter));
  } else {
    const minute = kindUsage?.minute;
    limit = safeNumber(minute?.limit, fallbackMinute);
    remaining = safeNumber(minute?.remaining, 0);
    reset = safeNumber(minute?.resetEpoch, now + Math.max(1, reservation.retryAfter));
  }

  const headers: Record<string, string> = {
    "X-RateLimit-Limit": String(limit),
    "X-RateLimit-Remaining": String(Math.max(0, remaining)),
    "X-RateLimit-Reset": String(reset),
  };
  if (kind === "tool" && usage.tool?.day) {
    headers["X-Daily-Quota-Limit"] = String(safeNumber(usage.tool.day.limit, 100));
    headers["X-Daily-Quota-Remaining"] = String(
      Math.max(0, safeNumber(usage.tool.day.remaining, 0)),
    );
  }
  if (!reservation.allowed) {
    headers["Retry-After"] = String(
      Math.max(1, Math.floor(safeNumber(reservation.retryAfter, 1))),
    );
    if (reason) headers["X-RateLimit-Reason"] = reason;
  }
  return headers;
}

type AuthResult =
  | { ok: true; token: VerifiedApiToken }
  | { ok: false; outcome: McpHandleOutcome };

async function authenticateMcp(
  authorizationHeader: string | null,
  trusted: string,
): Promise<AuthResult> {
  const fail = (
    status: number,
    code: number,
    message: string,
    error?: "invalid_token" | "insufficient_scope",
  ): AuthResult => ({
    ok: false,
    outcome: rpcOutcome(status, null, code, message, {
      "WWW-Authenticate": wwwAuthenticate(trusted, error),
    }),
  });

  const raw = (authorizationHeader ?? "").trim();
  if (!raw) return fail(401, -32001, "Missing Authorization: Bearer token");
  const space = raw.indexOf(" ");
  if (space <= 0 || raw.slice(0, space).toLowerCase() !== "bearer") {
    return fail(401, -32001, "Invalid authorization scheme");
  }
  const plain = raw.slice(space + 1).trim();
  if (!plain || /\s/.test(plain)) return fail(401, -32001, "Invalid bearer token");

  let verified: Awaited<ReturnType<typeof verifyApiToken>>;
  try {
    verified = await verifyApiToken(plain, { expectedScheme: "mcp" });
  } catch {
    return {
      ok: false,
      outcome: rpcOutcome(503, null, -32000, "Service temporarily unavailable"),
    };
  }

  if (!verified.token) {
    const status = verified.status ?? 401;
    if (status === 403) {
      return fail(403, -32003, verified.errorMessage || "MCP access denied", "invalid_token");
    }
    return fail(status, -32001, verified.errorMessage || "Invalid MCP token");
  }

  const token = verified.token;
  if (token.scheme !== "mcp") {
    return fail(403, -32003, "MCP requires a bp_mcp token", "invalid_token");
  }
  if (
    !token.githubId ||
    !Number.isSafeInteger(token.githubId) ||
    token.githubId <= 0
  ) {
    return fail(403, -32003, "MCP token is not bound to a GitHub account", "invalid_token");
  }
  const scopes = Array.isArray(token.scopes) ? token.scopes : [];
  if (MCP_REQUIRED_SCOPES.some((scope) => !scopes.includes(scope))) {
    return fail(403, -32003, "MCP token lacks required scopes", "insufficient_scope");
  }
  return { ok: true, token };
}

async function auditMcpCall(params: {
  githubId: number;
  tokenId: string;
  toolName: string;
  status: number;
  latencyMs: number;
  errorCode?: string | null;
}): Promise<void> {
  try {
    await db.insert(bpMcpCallLog).values({
      githubId: params.githubId,
      tokenId: params.tokenId,
      toolName: params.toolName,
      argsSummary: {},
      status: params.status,
      latencyMs: params.latencyMs,
      errorCode: params.errorCode ?? null,
    });
  } catch {
    /* never block responses on audit failure */
  }
}

interface ToolPropertySchema {
  type?: string;
  enum?: unknown[];
  minimum?: number;
  maximum?: number;
  minLength?: number;
  maxLength?: number;
}

interface ToolObjectSchema {
  properties?: Record<string, ToolPropertySchema>;
  required?: string[];
}

const TOOL_MAP = new Map(MCP_TOOL_DEFINITIONS.map((tool) => [tool.name, tool]));

function minimalValidateMcpArguments(name: string, rawArgs: unknown): unknown {
  const def = TOOL_MAP.get(name);
  if (!def) throw new Error("unknown tool");
  const input = rawArgs === undefined ? {} : rawArgs;
  if (!input || typeof input !== "object" || Array.isArray(input)) {
    throw new Error("invalid arguments");
  }
  const schema = def.inputSchema as ToolObjectSchema;
  const record = input as Record<string, unknown>;
  const properties = schema.properties ?? {};
  for (const required of schema.required ?? []) {
    if (
      !Object.prototype.hasOwnProperty.call(record, required) ||
      record[required] === undefined
    ) {
      throw new Error("missing required argument");
    }
  }
  const out: Record<string, unknown> = {};
  for (const [key, raw] of Object.entries(record)) {
    const prop = properties[key];
    if (!prop || raw === undefined) continue;
    const value =
      prop.type === "string" && typeof raw === "string" ? raw.trim() : raw;
    if (prop.type === "string") {
      if (typeof value !== "string") throw new Error("invalid string");
      if (prop.minLength !== undefined && value.length < prop.minLength) {
        throw new Error("invalid string length");
      }
      if (prop.maxLength !== undefined && value.length > prop.maxLength) {
        throw new Error("invalid string length");
      }
    } else if (prop.type === "integer") {
      if (typeof value !== "number" || !Number.isInteger(value)) {
        throw new Error("invalid integer");
      }
      if (prop.minimum !== undefined && value < prop.minimum) {
        throw new Error("invalid integer range");
      }
      if (prop.maximum !== undefined && value > prop.maximum) {
        throw new Error("invalid integer range");
      }
    } else if (prop.type === "boolean") {
      if (typeof value !== "boolean") throw new Error("invalid boolean");
    } else if (prop.type === "number") {
      if (typeof value !== "number" || !Number.isFinite(value)) {
        throw new Error("invalid number");
      }
    }
    if (prop.enum && !prop.enum.includes(value)) throw new Error("invalid enum");
    out[key] = value;
  }
  if (name === "search_a_shares") {
    const hasQ = typeof out.q === "string" && out.q.length > 0;
    const hasIndustry =
      typeof out.industry === "string" && out.industry.length > 0;
    if (!hasQ && !hasIndustry) throw new Error("q or industry required");
  }
  return out;
}

function validateRegisteredToolArguments(name: string, args: unknown): unknown {
  const candidate = (
    toolsModule as unknown as {
      validateMcpArguments?: (toolName: string, toolArgs: unknown) => unknown;
    }
  ).validateMcpArguments;
  if (typeof candidate === "function") return candidate(name, args);
  return minimalValidateMcpArguments(name, args);
}

async function executeWithReservation(
  githubId: number,
  kind: "tool" | "protocol",
  run: () => Promise<McpHandleOutcome>,
  protocolVersion: McpProtocolVersion,
  id: string | number | null,
): Promise<McpHandleOutcome> {
  let reservation: McpReservation;
  try {
    reservation = await reserveMcp(githubId, kind);
  } catch {
    return rpcOutcome(
      503,
      id,
      -32000,
      "Service temporarily unavailable",
      {},
      undefined,
      protocolVersion,
    );
  }

  if (!reservation.allowed) {
    const reason = reservation.reason ?? "unknown";
    return {
      status: 429,
      headers: {
        ...baseHeaders(protocolVersion),
        ...headersForReservation(reservation, kind),
      },
      body: rpcError(id, -32029, `MCP rate limit exceeded: ${reason}`, { reason }),
    };
  }
  if (!reservation.leaseId) {
    return rpcOutcome(
      503,
      id,
      -32000,
      "Service temporarily unavailable",
      {},
      undefined,
      protocolVersion,
    );
  }

  try {
    const outcome = await run();
    return {
      ...outcome,
      headers: {
        ...baseHeaders(protocolVersion),
        ...headersForReservation(reservation, kind),
        ...outcome.headers,
      },
    };
  } catch {
    return rpcOutcome(
      503,
      id,
      -32000,
      "Service temporarily unavailable",
      {},
      undefined,
      protocolVersion,
    );
  } finally {
    try {
      await releaseMcp(reservation.leaseId);
    } catch {
      /* release failure must not leak details or override the response */
    }
  }
}

async function enforceMcpAccountRateLimit(
  githubId: number,
): Promise<McpHandleOutcome | null> {
  try {
    const rl = await checkSlidingWindowLimit(
      `mcp:acct:${githubId}`,
      MCP_ACCOUNT_RPM_LIMIT,
      60,
    );
    if (rl.allowed) return null;
    return rpcOutcome(
      429,
      null,
      -32029,
      "MCP rate limit exceeded: minute",
      { "Retry-After": String(rl.retryAfterSec || 60) },
      { reason: "minute" },
    );
  } catch {
    return rpcOutcome(503, null, -32000, "Service temporarily unavailable");
  }
}

async function processAuthorizedMcpPost(input: {
  token: VerifiedApiToken;
  rawBody: unknown;
  protocolVersionHeader: string | null;
}): Promise<McpHandleOutcome> {
  const { token, rawBody } = input;
  const githubId = token.githubId;
  if (!githubId || !Number.isSafeInteger(githubId) || githubId <= 0) {
    return rpcOutcome(403, null, -32003, "MCP token is not bound to a GitHub account");
  }

  if (Array.isArray(rawBody)) {
    return rpcOutcome(400, null, -32600, "Batch requests are not supported");
  }
  if (!rawBody || typeof rawBody !== "object") {
    return rpcOutcome(400, null, -32600, "Invalid JSON-RPC request");
  }
  const obj = rawBody as Record<string, unknown>;

  let id: string | number | null = null;
  if (Object.prototype.hasOwnProperty.call(obj, "id")) {
    const rid = obj.id;
    if (rid !== null && typeof rid !== "string" && typeof rid !== "number") {
      return rpcOutcome(400, null, -32600, "Invalid JSON-RPC id");
    }
    id = rid as string | number | null;
  }

  if (
    obj.jsonrpc !== "2.0" ||
    typeof obj.method !== "string" ||
    !obj.method.trim() ||
    obj.method.length > 128
  ) {
    return rpcOutcome(400, id, -32600, "Invalid JSON-RPC 2.0 Request");
  }
  const method = obj.method;
  const rawParams = obj.params;
  if (
    rawParams !== undefined &&
    (rawParams === null || typeof rawParams !== "object" || Array.isArray(rawParams))
  ) {
    return rpcOutcome(400, id, -32602, "Invalid params");
  }
  const params = (rawParams ?? {}) as Record<string, unknown>;

  let protocolVersion: McpProtocolVersion = MCP_PROTOCOL_VERSION;
  const headerVersion = input.protocolVersionHeader?.trim();
  if (method !== "initialize" && headerVersion) {
    if (!isSupportedProtocolVersion(headerVersion)) {
      return rpcOutcome(
        400,
        id,
        -32000,
        "Unsupported MCP-Protocol-Version",
        {},
        { supported: [...MCP_SUPPORTED_PROTOCOL_VERSIONS] },
      );
    }
    protocolVersion = headerVersion;
  }

  const reserveAndRun = (
    kind: "tool" | "protocol",
    run: () => Promise<McpHandleOutcome>,
  ) => executeWithReservation(githubId, kind, run, protocolVersion, id);

  if (method.startsWith("notifications/")) {
    return reserveAndRun("protocol", async () => ({
      status: 202,
      headers: {},
      body: null,
    }));
  }

  if (method === "initialize") {
    const requested = params.protocolVersion;
    if (requested !== undefined && typeof requested !== "string") {
      return rpcOutcome(200, id, -32602, "Invalid protocolVersion");
    }
    const negotiated =
      typeof requested === "string" && isSupportedProtocolVersion(requested)
        ? requested
        : MCP_PROTOCOL_VERSION;
    return executeWithReservation(
      githubId,
      "protocol",
      async () => ({
        status: 200,
        headers: {},
        body: {
          jsonrpc: "2.0",
          id,
          result: {
            protocolVersion: negotiated,
            capabilities: { tools: { listChanged: false } },
            serverInfo: { name: "balanced-portfolio-mcp", version: "1.0.0" },
            instructions:
              "Balanced Portfolio AI-Native 公开金融数据服务（仅用于研究与学习，数据来源于互联网公开数据抓取与聚合；每日限额 100 次 tools/call）。",
          },
        },
      }),
      negotiated,
      id,
    );
  }

  if (method === "ping") {
    return reserveAndRun("protocol", async () => ({
      status: 200,
      headers: {},
      body: { jsonrpc: "2.0", id, result: {} },
    }));
  }

  if (method === "tools/list") {
    return reserveAndRun("protocol", async () => ({
      status: 200,
      headers: {},
      body: { jsonrpc: "2.0", id, result: { tools: MCP_TOOL_DEFINITIONS } },
    }));
  }

  if (method === "tools/call") {
    const rawName = params.name;
    const toolName = typeof rawName === "string" ? rawName.trim() : "";
    const definition = toolName ? TOOL_MAP.get(toolName) : undefined;
    if (!definition) {
      return rpcOutcome(200, id, -32602, "Unknown or invalid tool");
    }
    const rawArgs = params.arguments === undefined ? {} : params.arguments;
    let validatedArgs: unknown;
    try {
      validatedArgs = validateRegisteredToolArguments(toolName, rawArgs);
    } catch (error) {
      await auditMcpCall({
        githubId,
        tokenId: token.tokenId,
        toolName,
        status: 400,
        latencyMs: 0,
        errorCode: "invalid_arguments",
      });
      const issues = (error as { issues?: unknown } | null)?.issues;
      const message =
        error instanceof Error && error.message ? error.message : "Invalid tool arguments";
      return rpcOutcome(
        200,
        id,
        -32602,
        message,
        {},
        issues === undefined ? undefined : { issues },
      );
    }

    return reserveAndRun("tool", async () => {
      const started = Date.now();
      try {
        const data = await executeMcpTool(toolName, validatedArgs);
        await auditMcpCall({
          githubId,
          tokenId: token.tokenId,
          toolName,
          status: 200,
          latencyMs: Date.now() - started,
        });
        const structured =
          data && typeof data === "object" && !Array.isArray(data)
            ? data
            : { result: data ?? null };
        return {
          status: 200,
          headers: {},
          body: {
            jsonrpc: "2.0",
            id,
            result: {
              content: [
                {
                  type: "text",
                  text: JSON.stringify(data ?? null, null, 2),
                },
              ],
              structuredContent: structured,
              isError: false,
            },
          },
        };
      } catch {
        await auditMcpCall({
          githubId,
          tokenId: token.tokenId,
          toolName,
          status: 400,
          latencyMs: Date.now() - started,
          errorCode: "tool_error",
        });
        return {
          status: 200,
          headers: {},
          body: {
            jsonrpc: "2.0",
            id,
            result: {
              content: [{ type: "text", text: "工具执行失败，请稍后重试" }],
              structuredContent: { error: "tool_execution_failed" },
              isError: true,
            },
          },
        };
      }
    });
  }

  return reserveAndRun("protocol", async () => ({
    status: 200,
    headers: {},
    body: rpcError(id, -32601, "Method not found"),
  }));
}

export async function handleMcpPost(
  input: McpPostParams,
): Promise<McpHandleOutcome> {
  const trusted = getTrustedSiteOrigin();
  const header = (name: string): string | null => {
    if (input.headers) return readHeaderFrom(input.headers, name);
    if (name === "origin") return input.origin ?? null;
    if (name === "accept") return input.accept ?? null;
    if (name === "content-type") return input.contentType ?? null;
    if (name === "mcp-protocol-version") return input.protocolVersionHeader ?? null;
    return null;
  };

  if (!isAllowedOriginHeader(header("origin"), trusted)) {
    return rpcOutcome(403, null, -32000, "Forbidden origin");
  }

  const auth = await authenticateMcp(input.authorizationHeader, trusted);
  if (!auth.ok) return auth.outcome;

  if (auth.token.githubId) {
    const limited = await enforceMcpAccountRateLimit(auth.token.githubId);
    if (limited) return limited;
  }

  const hasHeaderChecks =
    input.headers !== undefined ||
    input.accept !== undefined ||
    input.contentType !== undefined;
  if (hasHeaderChecks) {
    if (!isJsonContentType(header("content-type"))) {
      return rpcOutcome(415, null, -32000, "Content-Type must be application/json");
    }
    if (!acceptsJson(header("accept"))) {
      return rpcOutcome(406, null, -32000, "Accept must allow application/json");
    }
  }

  return processAuthorizedMcpPost({
    token: auth.token,
    rawBody: input.rawBody,
    protocolVersionHeader: header("mcp-protocol-version"),
  });
}

export async function handleMcpHttpRequest(request: Request): Promise<Response> {
  const trusted = getTrustedSiteOrigin();
  if (!isAllowedOriginHeader(request.headers.get("origin"), trusted)) {
    return toResponse(rpcOutcome(403, null, -32000, "Forbidden origin"));
  }

  const auth = await authenticateMcp(
    request.headers.get("authorization"),
    trusted,
  );
  if (!auth.ok) return toResponse(auth.outcome);

  if (auth.token.githubId) {
    const limited = await enforceMcpAccountRateLimit(auth.token.githubId);
    if (limited) return toResponse(limited);
  }

  if (!isJsonContentType(request.headers.get("content-type"))) {
    return toResponse(
      rpcOutcome(415, null, -32000, "Content-Type must be application/json"),
    );
  }
  if (!acceptsJson(request.headers.get("accept"))) {
    return toResponse(
      rpcOutcome(406, null, -32000, "Accept must allow application/json"),
    );
  }

  const parsed = await readLimitedJson(request);
  if (!parsed.ok) {
    return toResponse(
      rpcOutcome(
        parsed.status,
        null,
        parsed.status === 413 ? -32000 : -32700,
        parsed.status === 413 ? "Request body too large" : "Parse error",
      ),
    );
  }

  const outcome = await processAuthorizedMcpPost({
    token: auth.token,
    rawBody: parsed.value,
    protocolVersionHeader: request.headers.get("mcp-protocol-version"),
  });
  return toResponse(outcome);
}

export function handleMcpMethodNotAllowed(request: Request): Response {
  const trusted = getTrustedSiteOrigin();
  if (!isAllowedOriginHeader(request.headers.get("origin"), trusted)) {
    return toResponse(rpcOutcome(403, null, -32000, "Forbidden origin"));
  }
  return new Response(null, {
    status: 405,
    headers: {
      Allow: "POST",
      "Cache-Control": "no-store",
      "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
    },
  });
}
