import { NextRequest, NextResponse } from "next/server";
import { apiBase, internalHeaders } from "@/lib/session-server";
import { withApiV1Auth } from "@/lib/bff/v1-handler";

/** 上游 FastAPI 超时（与其它 BFF 代理路由的 10–15s 预算一致）。 */
export const V1_PROXY_TIMEOUT_MS = 15_000;

/**
 * 把仍由内网 FastAPI `public_api` / `market_last` / `market_extra` 提供的 `/api/v1` 端点
 * （market/last、market/history、market/fx、fund/nav）经 Next 路由透明转发。
 *
 * - 公网入口只暴露 Next（web/proxy.ts 网关），FastAPI 不直连；
 * - 鉴权仍由 FastAPI `require_api_token` 完成：只透传调用方的 Authorization / X-API-Key，
 *   不注入任何会话或内部身份；
 * - 透传状态码、Content-Type、Content-Disposition 与正文（JSON 信封或 CSV 流）；
 * - 上游 15s 超时返回 504 `upstream_timeout`，连接失败返回 502 `upstream_unavailable`。
 */
export async function proxyV1ToFastApi(
  request: NextRequest,
  targetPath: string,
): Promise<NextResponse> {
  const forward: Record<string, string> = {};
  const authorization = request.headers.get("authorization");
  const apiKey = request.headers.get("x-api-key");
  const accept = request.headers.get("accept");
  if (authorization) forward.Authorization = authorization;
  if (apiKey) forward["X-API-Key"] = apiKey;
  if (accept) forward.Accept = accept;

  let upstream: Response;
  try {
    upstream = await fetch(`${apiBase()}${targetPath}${request.nextUrl.search}`, {
      method: "GET",
      headers: internalHeaders(forward),
      cache: "no-store",
      signal: AbortSignal.timeout(V1_PROXY_TIMEOUT_MS),
    });
  } catch (err) {
    const isTimeout = err instanceof Error && err.name === "TimeoutError";
    return NextResponse.json(
      {
        data: null,
        meta: {},
        error: isTimeout
          ? { code: "upstream_timeout", message: "上游数据服务响应超时，请稍后重试" }
          : { code: "upstream_unavailable", message: "上游数据服务暂不可用，请稍后重试" },
      },
      { status: isTimeout ? 504 : 502 },
    );
  }

  const headers = new Headers();
  for (const name of [
    "content-type",
    "content-disposition",
    "retry-after",
    "x-ratelimit-limit",
    "x-ratelimit-remaining",
    "x-ratelimit-reset",
  ]) {
    const value = upstream.headers.get(name);
    if (value) headers.set(name, value);
  }
  const body = await upstream.arrayBuffer();
  return new NextResponse(body, { status: upstream.status, headers });
}

/**
 * 统一入口：被转发到 FastAPI 的 /api/v1 端点也先经 Next 的 token 鉴权、scope 校验、
 * 60 次/分令牌限流与并发槽（与 Next 自实现端点同一全局桶），随后透明转发；
 * 请求日志由 FastAPI 端中间件写 bp_api_request_log（`log:false` 避免重复记两条）。
 */
export async function handleProxiedV1(
  request: NextRequest,
  requiredScope: string,
  targetPath: string,
): Promise<NextResponse> {
  return withApiV1Auth(
    request,
    requiredScope,
    async (_gate, headers) => {
      const response = await proxyV1ToFastApi(request, targetPath);
      for (const [key, value] of Object.entries(headers)) {
        if (!response.headers.has(key)) response.headers.set(key, value);
      }
      return { response, rows: null };
    },
    { log: false },
  );
}
