import { db } from "@/lib/db";
import { bpMcpCallLog } from "@/lib/db/schema";
import {
  consumeDailyQuotaAtomic,
  verifyApiToken,
  type VerifiedApiToken,
} from "@/lib/bff/api-token";
import {
  acquireConcurrencySlot,
  checkSlidingWindowLimit,
  shanghaiMidnightResetEpochSec,
} from "@/lib/rate-limit";
import { executeMcpTool, MCP_TOOL_DEFINITIONS } from "./tools";

export const MCP_PROTOCOL_VERSION = "2025-03-26";
export const MCP_RPM_LIMIT = 15;
export const MCP_MAX_CONCURRENT = 2;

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

async function logMcpCall(params: {
  githubId: number | null;
  tokenId: string | null;
  toolName: string;
  args: unknown;
  status: number;
  latencyMs: number;
  errorCode?: string | null;
}) {
  try {
    const safeArgs =
      params.args && typeof params.args === "object"
        ? (params.args as Record<string, unknown>)
        : {};
    await db.insert(bpMcpCallLog).values({
      githubId: params.githubId,
      tokenId: params.tokenId,
      toolName: params.toolName,
      argsSummary: safeArgs,
      status: params.status,
      latencyMs: params.latencyMs,
      errorCode: params.errorCode ?? null,
    });
  } catch {
    /* 审计失败绝不阻断响应 */
  }
}

async function dispatchSingleRpc(
  req: JsonRpcRequest,
  token: VerifiedApiToken,
): Promise<{
  response: JsonRpcResponse | null;
  status: number;
  extraHeaders?: Record<string, string>;
}> {
  const id = req.id ?? null;

  if (req.jsonrpc !== "2.0" || typeof req.method !== "string") {
    return {
      status: 400,
      response: rpcError(id, -32600, "Invalid JSON-RPC 2.0 Request"),
    };
  }

  // Notifications without id
  if (req.method.startsWith("notifications/")) {
    return { status: 202, response: null };
  }

  switch (req.method) {
    case "initialize": {
      const requestedVersion =
        typeof req.params?.protocolVersion === "string"
          ? req.params.protocolVersion
          : MCP_PROTOCOL_VERSION;
      return {
        status: 200,
        response: {
          jsonrpc: "2.0",
          id,
          result: {
            protocolVersion: requestedVersion || MCP_PROTOCOL_VERSION,
            capabilities: {
              tools: { listChanged: false },
            },
            serverInfo: {
              name: "balanced-portfolio-mcp",
              version: "1.0.0",
            },
            instructions:
              "Balanced Portfolio AI-Native 公开金融数据服务（仅用于研究与学习，数据来源于互联网公开数据抓取与聚合；每日限额 100 次 tools/call）。",
          },
        },
      };
    }

    case "ping": {
      return {
        status: 200,
        response: { jsonrpc: "2.0", id, result: {} },
      };
    }

    case "tools/list": {
      return {
        status: 200,
        response: {
          jsonrpc: "2.0",
          id,
          result: { tools: MCP_TOOL_DEFINITIONS },
        },
      };
    }

    case "tools/call": {
      const toolName =
        typeof req.params?.name === "string" ? req.params.name.trim() : "";
      if (!toolName) {
        return {
          status: 400,
          response: rpcError(id, -32602, "缺少参数 name（工具名）"),
        };
      }

      const subjectKey = token.githubId
        ? `gh:${token.githubId}`
        : `tok:${token.tokenId}`;
      const dailyLimit = token.dailyQuota || 100;
      const quota = await consumeDailyQuotaAtomic(subjectKey, dailyLimit);
      if (!quota.allowed) {
        const resetSec = shanghaiMidnightResetEpochSec();
        return {
          status: 429,
          extraHeaders: {
            "X-RateLimit-Limit": String(dailyLimit),
            "X-RateLimit-Remaining": "0",
            "X-RateLimit-Reset": String(resetSec),
            "Retry-After": String(
              Math.max(1, resetSec - Math.floor(Date.now() / 1000)),
            ),
          },
          response: rpcError(
            id,
            -32029,
            `已超过每日 ${dailyLimit} 次 MCP 工具调用配额（北京时间 00:00 重置）`,
            { quota_limit: dailyLimit, used: quota.used },
          ),
        };
      }

      const started = Date.now();
      try {
        const data = await executeMcpTool(toolName, req.params?.arguments ?? {});
        await logMcpCall({
          githubId: token.githubId,
          tokenId: token.tokenId,
          toolName,
          args: req.params?.arguments ?? {},
          status: 200,
          latencyMs: Date.now() - started,
        });
        return {
          status: 200,
          extraHeaders: {
            "X-Daily-Quota-Limit": String(dailyLimit),
            "X-Daily-Quota-Remaining": String(quota.remaining),
          },
          response: {
            jsonrpc: "2.0",
            id,
            result: {
              content: [
                {
                  type: "text",
                  text: JSON.stringify(data, null, 2),
                },
              ],
              structuredContent: data,
              isError: false,
            },
          },
        };
      } catch (err) {
        const message = err instanceof Error ? err.message : "工具执行失败";
        await logMcpCall({
          githubId: token.githubId,
          tokenId: token.tokenId,
          toolName,
          args: req.params?.arguments ?? {},
          status: 400,
          latencyMs: Date.now() - started,
          errorCode: "tool_error",
        });
        return {
          status: 200,
          extraHeaders: {
            "X-Daily-Quota-Limit": String(dailyLimit),
            "X-Daily-Quota-Remaining": String(quota.remaining),
          },
          response: {
            jsonrpc: "2.0",
            id,
            result: {
              content: [{ type: "text", text: message }],
              isError: true,
            },
          },
        };
      }
    }

    default:
      return {
        status: 404,
        response: rpcError(id, -32601, `Method not found: ${req.method}`),
      };
  }
}

export async function handleMcpPost(params: {
  authorizationHeader: string | null;
  rawBody: unknown;
}): Promise<McpHandleOutcome> {
  const auth = (params.authorizationHeader ?? "").trim();
  if (!auth.toLowerCase().startsWith("bearer ")) {
    return {
      status: 401,
      headers: { "WWW-Authenticate": "Bearer" },
      body: rpcError(null, -32001, "缺少 Authorization: Bearer bp_mcp_... 令牌"),
    };
  }

  const plainToken = auth.slice(7).trim();
  const verified = await verifyApiToken(plainToken);
  if (!verified.token) {
    return {
      status: verified.status ?? 401,
      headers:
        (verified.status ?? 401) === 401
          ? { "WWW-Authenticate": "Bearer" }
          : {},
      body: rpcError(
        null,
        verified.status === 403 ? -32003 : -32001,
        verified.errorMessage || "MCP Token 无效",
      ),
    };
  }

  const token = verified.token;
  if (token.scheme !== "mcp") {
    return {
      status: 403,
      headers: {},
      body: rpcError(null, -32003, "/mcp 仅接受 GitHub OAuth 签发的 bp_mcp_... 令牌"),
    };
  }

  const subjectKey = token.githubId
    ? `gh:${token.githubId}`
    : `tok:${token.tokenId}`;

  const rl = await checkSlidingWindowLimit(`mcp:${subjectKey}`, MCP_RPM_LIMIT, 60);
  const baseHeaders: Record<string, string> = {
    "X-RateLimit-Limit": String(rl.limit),
    "X-RateLimit-Remaining": String(rl.remaining),
    "X-RateLimit-Reset": String(rl.resetAtSec),
  };

  if (!rl.allowed) {
    return {
      status: 429,
      headers: {
        ...baseHeaders,
        "Retry-After": String(rl.retryAfterSec),
      },
      body: rpcError(
        null,
        -32029,
        `超过每分钟 ${MCP_RPM_LIMIT} 次速率限制，请稍后重试`,
      ),
    };
  }

  const slot = await acquireConcurrencySlot(
    `mcp:${subjectKey}`,
    MCP_MAX_CONCURRENT,
    30,
  );
  if (!slot.acquired) {
    return {
      status: 429,
      headers: { ...baseHeaders, "Retry-After": "2" },
      body: rpcError(
        null,
        -32029,
        `并发请求数已达上限（最多 ${MCP_MAX_CONCURRENT} 并发）`,
      ),
    };
  }

  try {
    if (Array.isArray(params.rawBody)) {
      if (params.rawBody.length === 0 || params.rawBody.length > 10) {
        return {
          status: 400,
          headers: baseHeaders,
          body: rpcError(null, -32600, "Batch 请求长度须在 1..10"),
        };
      }
      const replies: JsonRpcResponse[] = [];
      let status = 200;
      for (const item of params.rawBody) {
        const res = await dispatchSingleRpc(item as JsonRpcRequest, token);
        if (res.status === 429) status = 429;
        if (res.response) replies.push(res.response);
        Object.assign(baseHeaders, res.extraHeaders ?? {});
      }
      return {
        status: replies.length === 0 ? 202 : status,
        headers: baseHeaders,
        body: replies.length === 0 ? null : replies,
      };
    }

    if (!params.rawBody || typeof params.rawBody !== "object") {
      return {
        status: 400,
        headers: baseHeaders,
        body: rpcError(null, -32700, "Invalid JSON payload"),
      };
    }

    const single = await dispatchSingleRpc(params.rawBody as JsonRpcRequest, token);
    Object.assign(baseHeaders, single.extraHeaders ?? {});
    return {
      status: single.status,
      headers: baseHeaders,
      body: single.response,
    };
  } finally {
    await slot.release();
  }
}
