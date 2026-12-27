import { pool } from "@/lib/db";

export const MCP_LIMITS = {
  perSecond: 2,
  perMinute: 15,
  perDay: 100,
  concurrent: 2,
} as const;

export const MCP_PROTOCOL_LIMITS = {
  perSecond: 5,
  perMinute: 30,
} as const;

export type McpDenyReason = "second" | "minute" | "day" | "concurrent";

export interface McpWindowUsage {
  used: number;
  limit: number;
  remaining: number;
  resetAt: string;
  resetEpoch: number;
  recoverAt: string;
  recoverEpoch: number;
}

export interface McpDayUsage extends McpWindowUsage {
  date: string;
}

export interface McpKindUsage {
  canCall: boolean;
  reason: McpDenyReason | null;
  retryAfter: number;
  nextEligibleAt: string;
  nextEligibleEpoch: number;
}

export interface McpToolUsage extends McpKindUsage {
  second: McpWindowUsage;
  minute: McpWindowUsage;
  day: McpDayUsage;
}

export interface McpProtocolUsage extends McpKindUsage {
  second: McpWindowUsage;
  minute: McpWindowUsage;
}

export interface McpConcurrencyUsage {
  active: number;
  limit: number;
  remaining: number;
  earliestExpiresAt: string | null;
  earliestExpireEpoch: number | null;
  recoverAt: string;
  recoverEpoch: number;
}

export interface McpUsage extends McpKindUsage {
  githubId: number;
  subjectKey: string;
  serverTime: string;
  serverEpoch: number;
  serverEpochMs: number;
  limits: {
    tool: {
      perSecond: number;
      perMinute: number;
      perDay: number;
    };
    protocol: {
      perSecond: number;
      perMinute: number;
    };
    concurrent: number;
  };
  tool: McpToolUsage;
  protocol: McpProtocolUsage;
  concurrency: McpConcurrencyUsage;
}

export interface McpReservation {
  allowed: boolean;
  leaseId: string | null;
  usage: McpUsage;
  reason: McpDenyReason | null;
  retryAfter: number;
}

const UUID_RE =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function assertGithubId(githubId: number): number {
  if (!Number.isSafeInteger(githubId) || githubId <= 0) {
    throw new TypeError("githubId must be a positive safe integer");
  }
  return githubId;
}

function parseReason(value: unknown): McpDenyReason | null {
  if (value === null) return null;
  if (
    value === "second" ||
    value === "minute" ||
    value === "day" ||
    value === "concurrent"
  ) {
    return value;
  }
  throw new Error("invalid MCP quota denial reason");
}

function parseUsage(raw: unknown, githubId: number): McpUsage {
  if (!raw || typeof raw !== "object") {
    throw new Error("MCP quota returned an invalid usage payload");
  }

  const u = raw as McpUsage;
  const bad =
    u.githubId !== githubId ||
    u.subjectKey !== `gh:${githubId}` ||
    typeof u.serverTime !== "string" ||
    typeof u.serverEpoch !== "number" ||
    typeof u.serverEpochMs !== "number" ||
    !u.limits ||
    typeof u.limits.concurrent !== "number" ||
    typeof u.limits.tool?.perSecond !== "number" ||
    typeof u.limits.tool?.perMinute !== "number" ||
    typeof u.limits.tool?.perDay !== "number" ||
    typeof u.limits.protocol?.perSecond !== "number" ||
    typeof u.limits.protocol?.perMinute !== "number" ||
    !u.tool ||
    !u.tool.second ||
    !u.tool.minute ||
    !u.tool.day ||
    typeof u.tool.canCall !== "boolean" ||
    !u.protocol ||
    !u.protocol.second ||
    !u.protocol.minute ||
    typeof u.protocol.canCall !== "boolean" ||
    !u.concurrency ||
    typeof u.concurrency.active !== "number" ||
    typeof u.concurrency.limit !== "number" ||
    typeof u.concurrency.remaining !== "number" ||
    typeof u.concurrency.recoverAt !== "string" ||
    typeof u.concurrency.recoverEpoch !== "number" ||
    typeof u.canCall !== "boolean" ||
    typeof u.retryAfter !== "number" ||
    !Number.isInteger(u.retryAfter) ||
    typeof u.tool.retryAfter !== "number" ||
    !Number.isInteger(u.tool.retryAfter) ||
    typeof u.protocol.retryAfter !== "number" ||
    !Number.isInteger(u.protocol.retryAfter) ||
    typeof u.nextEligibleAt !== "string" ||
    typeof u.nextEligibleEpoch !== "number";

  if (bad) {
    throw new Error("MCP quota returned a malformed usage payload");
  }

  parseReason(u.reason);
  parseReason(u.tool.reason);
  parseReason(u.protocol.reason);
  return u;
}

function parseReservation(raw: unknown, githubId: number): McpReservation {
  if (!raw || typeof raw !== "object") {
    throw new Error("MCP quota returned an invalid reservation payload");
  }

  const r = raw as Partial<McpReservation> & { usage?: unknown };
  if (typeof r.allowed !== "boolean") {
    throw new Error("MCP quota reservation missing allowed flag");
  }

  const usage = parseUsage(r.usage, githubId);
  const reason = parseReason(r.reason);

  let leaseId: string | null;
  if (r.leaseId === null) {
    leaseId = null;
  } else if (typeof r.leaseId === "string") {
    leaseId = r.leaseId;
  } else {
    throw new Error("MCP quota reservation missing leaseId");
  }

  if (typeof r.retryAfter !== "number" || !Number.isInteger(r.retryAfter)) {
    throw new Error("MCP quota reservation missing retryAfter");
  }

  if (r.allowed) {
    if (!leaseId || reason !== null || r.retryAfter !== 0) {
      throw new Error("MCP quota returned inconsistent allowed reservation");
    }
  } else if (leaseId !== null || reason === null || r.retryAfter < 1) {
    throw new Error("MCP quota returned inconsistent denied reservation");
  }

  return {
    allowed: r.allowed,
    leaseId,
    usage,
    reason,
    retryAfter: r.retryAfter,
  };
}

export async function readMcpUsage(githubId: number): Promise<McpUsage> {
  const gid = assertGithubId(githubId);
  const result = await pool.query<{ usage: unknown }>(
    "SELECT bp_mcp_read_usage($1::bigint) AS usage",
    [gid],
  );
  return parseUsage(result.rows[0]?.usage, gid);
}

export async function reserveMcp(
  githubId: number,
  kind: "tool" | "protocol",
): Promise<McpReservation> {
  const gid = assertGithubId(githubId);
  if (kind !== "tool" && kind !== "protocol") {
    throw new TypeError("kind must be tool or protocol");
  }

  const result = await pool.query<{ reservation: unknown }>(
    "SELECT bp_mcp_reserve($1::bigint, $2::text) AS reservation",
    [gid, kind],
  );
  return parseReservation(result.rows[0]?.reservation, gid);
}

export async function releaseMcp(leaseId: string): Promise<void> {
  if (typeof leaseId !== "string" || !UUID_RE.test(leaseId)) return;
  await pool.query("SELECT bp_mcp_release_lease($1::uuid)", [leaseId]);
}
