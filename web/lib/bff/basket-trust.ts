import { basketAssetHash } from "@/lib/basket-latest-result";

export interface BasketDefinitionLike {
  method: string;
  assets: unknown;
  params?: unknown;
}

function finiteNumber(value: unknown): number | null {
  if (value === null || value === undefined || value === "") return null;
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? n : null;
}

function assetPairs(assets: unknown): Array<{ symbol: string; source: string }> {
  if (!Array.isArray(assets)) return [];
  const out: Array<{ symbol: string; source: string }> = [];
  for (const item of assets) {
    if (!item || typeof item !== "object") continue;
    const row = item as Record<string, unknown>;
    const symbol = String(row.symbol ?? "").trim();
    const source = String(row.source ?? "").trim();
    if (symbol && source) out.push({ symbol, source });
  }
  return out;
}

/**
 * 与后端 `bp_api/baskets.py:_is_trusted_result` 一致的只读信任门（供 /api/bff/dashboard/summary 使用）。
 * 仅当 latest_result 由服务端生成（generated_by='server'、schema_version=1）、结构完整、
 * method 与资产指纹对应当前篮子定义时才返回该结果；否则返回 null（前端显示「暂无」）。
 */
export function trustedBasketResult(
  raw: unknown,
  basket: BasketDefinitionLike,
): Record<string, unknown> | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const result = raw as Record<string, unknown>;
  if (result.generated_by !== "server") return null;
  if (result.schema_version !== 1) return null;

  const method = typeof basket.method === "string" ? basket.method.trim() : "";
  if (!method) return null;
  const params = result.params;
  if (!params || typeof params !== "object" || Array.isArray(params)) return null;
  const p = params as Record<string, unknown>;
  if (typeof p.method !== "string" || p.method !== method) return null;
  if (result.method !== undefined && result.method !== null && String(result.method) !== method) {
    return null;
  }
  if (typeof p.asset_hash !== "string" || !p.asset_hash) return null;
  const pairs = assetPairs(basket.assets);
  if (pairs.length === 0) return null;
  if (basketAssetHash(pairs) !== p.asset_hash) return null;

  const nav = result.nav;
  if (!Array.isArray(nav) || nav.length === 0) return null;
  const navOk = nav.some((row) => {
    if (!row || typeof row !== "object") return false;
    const r = row as Record<string, unknown>;
    return r.trade_date !== null && r.trade_date !== undefined && r.trade_date !== "" && finiteNumber(r.nav) !== null;
  });
  if (!navOk) return null;

  const weights = result.weights;
  if (!Array.isArray(weights) || weights.length === 0) return null;
  const weightsOk = weights.some((row) => {
    if (!row || typeof row !== "object") return false;
    return finiteNumber((row as Record<string, unknown>).weight) !== null;
  });
  if (!weightsOk) return null;

  for (const key of ["annualized_return", "max_drawdown", "sharpe"]) {
    if (key in result && result[key] !== null && result[key] !== undefined) {
      if (finiteNumber(result[key]) === null) return null;
    }
  }

  // 如当前定义带归一化参数快照，则额外比对其关键数值字段（缺省跳过，与后端一致）。
  if (basket.params && typeof basket.params === "object" && !Array.isArray(basket.params)) {
    const def = basket.params as Record<string, unknown>;
    for (const [key, tolerance] of [
      ["lookback_days", 0],
      ["rebalance_band", 1e-9],
      ["risk_free", 1e-9],
    ] as const) {
      if (!(key in def) || def[key] === null || def[key] === undefined) continue;
      if (!(key in p) || p[key] === null || p[key] === undefined) continue;
      const dv = finiteNumber(def[key]);
      const pv = finiteNumber(p[key]);
      if (dv === null || pv === null) return null;
      if (Math.abs(dv - pv) > tolerance + 1e-12) return null;
    }
  }

  return result;
}
