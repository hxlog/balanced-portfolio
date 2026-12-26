import { cacheLife, cacheTag } from "next/cache";
import type { Asset, BacktestResult, CryptoCorrelationResponse } from "./api";
import {
  apiBase,
  internalHeaders,
  readSessionClaims,
  readSessionToken,
} from "./session-server";

async function serverFetch<T>(path: string): Promise<T> {
  const res = await fetch(`${apiBase()}${path}`, {
    headers: internalHeaders(),
    signal: AbortSignal.timeout(10_000),
  });
  if (!res.ok) {
    throw new Error(`API ${path}: ${res.status}`);
  }
  return res.json() as Promise<T>;
}

async function safeServerFetch<T>(path: string): Promise<T | null> {
  try {
    return await serverFetch<T>(path);
  } catch {
    return null;
  }
}

/** 可选资产清单 — 供 Builder 预渲染；变更频率低。 */
export async function getCachedAssets(): Promise<Asset[]> {
  "use cache";
  cacheLife("hours");
  cacheTag("assets");
  const data = await safeServerFetch<{ assets: Asset[] }>("/api/assets");
  return data?.assets ?? [];
}

/** 示例组合回测结果 — 供 Dashboard 访客首屏；回测完成后需等 TTL 或手动 revalidateTag。 */
export async function getCachedDemoResult(
  portfolioId?: number | null,
  method?: string | null,
  benchmark?: string | null,
): Promise<BacktestResult | null> {
  "use cache";
  cacheLife("minutes");
  cacheTag("demo-result");
  const params = new URLSearchParams();
  if (portfolioId != null) params.set("portfolio_id", String(portfolioId));
  if (method) params.set("method", method);
  if (benchmark) params.set("benchmark", benchmark);
  const qs = params.toString();
  try {
    return await serverFetch<BacktestResult>(
      `/api/portfolios/demo${qs ? `?${qs}` : ""}`,
    );
  } catch {
    return null;
  }
}

/** /crypto 相关性看板 — 供 /crypto 首屏 SSR。 */
export async function getCachedCryptoCorrelation(): Promise<CryptoCorrelationResponse> {
  "use cache";
  cacheLife("hours");
  cacheTag("crypto");
  return await serverFetch<CryptoCorrelationResponse>("/api/crypto/correlation");
}

/** 解析登录用户在 /dashboard 无 id 时的默认组合 id(服务端重定向用)。 */
export async function resolveDefaultPortfolioId(): Promise<number | null> {
  const token = await readSessionToken();
  if (!token) return null;
  try {
    const res = await fetch(`${apiBase()}/api/portfolios`, {
      headers: internalHeaders({ Authorization: `Bearer ${token}` }),
      cache: "no-store",
    });
    if (!res.ok) return null;
    const data = (await res.json()) as {
      portfolios?: Array<{ portfolio_id: number; is_demo: boolean }>;
    };
    const list = data?.portfolios ?? [];
    const claims = await readSessionClaims();
    const firstDemo = list.find((p) => p.is_demo);
    if (claims?.role === "admin") {
      return firstDemo ? firstDemo.portfolio_id : null;
    }
    const firstOwn = list.find((p) => !p.is_demo);
    if (firstOwn) return firstOwn.portfolio_id;
    return firstDemo ? firstDemo.portfolio_id : null;
  } catch {
    return null;
  }
}

/** 估值首页：指数列表（行情 + 最新主口径估值 + PE/PB 分位）。 */
export async function getCachedValuationIndices(
  limit = 600,
  window = "5y",
  metric = "pe_ttm",
): Promise<{ data: Record<string, unknown>[]; meta: Record<string, unknown> }> {
  "use cache";
  cacheLife("hours");
  cacheTag("valuation");
  const path =
    "/api/valuation/indices?limit=" +
    String(limit) +
    "&window=" +
    window +
    "&metric=" +
    metric;
  return await serverFetch<{
    data: Record<string, unknown>[];
    meta: Record<string, unknown>;
  }>(path);
}

/** 估值历史序列（PE/PB Band 图 + 区间统计）。 */
export async function getCachedValuationHistory(
  code: string,
  metric = "pe_ttm",
  window = "5y",
): Promise<Record<string, unknown>> {
  "use cache";
  cacheLife("hours");
  cacheTag("valuation");
  const path =
    "/api/valuation/" +
    encodeURIComponent(code) +
    "/history?metric=" +
    metric +
    "&window=" +
    window;
  return await serverFetch<Record<string, unknown>>(path);
}

/** 估值首页：全市场板块估值卡（bp_market_valuation_daily）。 */
export async function getCachedValuationOverview(
  window = "5y",
): Promise<{
  data: Record<string, unknown>[];
  meta: Record<string, unknown>;
}> {
  "use cache";
  cacheLife("hours");
  cacheTag("valuation");
  return await serverFetch<{
    data: Record<string, unknown>[];
    meta: Record<string, unknown>;
  }>("/api/valuation/overview?window=" + window);
}
