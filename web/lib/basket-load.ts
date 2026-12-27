/**
 * 一篮子构建器的加载映射：把「已保存 basket 的成分」与「资产池（/api/assets）」合并成
 * 可渲染的 BasketItem，并把保存参数还原成表单值（纯函数，便于单测）。
 *
 * 关键缺陷背景：原 BasketBuilder 只用页面传入的 `initialAssets`（恒为 []）做映射，
 * 资产池从未加载 → 资产池弹窗恒空、已保存篮子的资产名恒为代码。
 * 修复后由调用方并行请求资产池与 basket，再用这里的两步映射补上名称/类别。
 */

import type { Asset } from "./api";
import {
  basketItemFromAsset,
  basketKey,
  type BasketItem,
  type BasketRecord,
} from "./basket-types";

export interface BasketAssetRef {
  symbol: string;
  source: string;
}

/** 资产池按 `symbol@source` 精确匹配。 */
export function findPoolAsset(
  pool: readonly Asset[],
  ref: BasketAssetRef,
): Asset | undefined {
  return pool.find(
    (asset) => asset.symbol === ref.symbol && asset.source === ref.source,
  );
}

/** 资产池有该标的时直接用其名称/类别；否则退化为代码 + 未接入态。 */
export function basketItemFromRecordAsset(
  ref: BasketAssetRef,
  pool: readonly Asset[],
): BasketItem {
  const hit = findPoolAsset(pool, ref);
  if (hit) return basketItemFromAsset(hit);
  return {
    key: basketKey(ref.symbol, ref.source),
    symbol: ref.symbol,
    source: ref.source,
    name: ref.symbol,
    inPool: false,
    hasData: false,
  };
}

/** 已保存篮子的成分 → 构建器条目（保持后端原顺序）。 */
export function basketItemsFromRecord(
  record: Pick<BasketRecord, "assets">,
  pool: readonly Asset[],
): BasketItem[] {
  return (record.assets ?? []).map((ref) =>
    basketItemFromRecordAsset(ref, pool),
  );
}

export interface BasketFormSnapshot {
  lookbackDays: number;
  bandPct: number;
  riskFreePct: number;
  start: string | null;
  end: string | null;
  riskBudget: Record<string, number> | null;
}

export const BASKET_FORM_DEFAULTS: BasketFormSnapshot = {
  lookbackDays: 156,
  bandPct: 5,
  riskFreePct: 1.5,
  start: null,
  end: null,
  riskBudget: null,
};

function finiteOr(value: unknown, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

function finiteNumberOrNull(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim() !== "") {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

/** `params.risk_budget` → 构建器风险预算输入；非法/缺失返回 null。显式 0 保留。 */
export function basketRiskBudgetFromParams(
  params: Record<string, unknown> | null | undefined,
): Record<string, number> | null {
  const raw = params?.risk_budget;
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const out: Record<string, number> = {};
  for (const [key, value] of Object.entries(raw as Record<string, unknown>)) {
    if (!key) continue;
    const numeric = finiteNumberOrNull(value);
    if (numeric == null || numeric < 0) continue;
    out[key] = numeric;
  }
  return Object.keys(out).length > 0 ? out : null;
}

/** 再平衡带输入框的两位小数格式（空/非法返回空串，保留校验反馈）。 */
export function formatBandPctInput(value: number): string {
  return Number.isFinite(value) ? value.toFixed(2) : "";
}

function candidateRate(value: unknown, depth = 0): number | null {
  const direct = finiteNumberOrNull(value);
  if (direct != null) return direct;
  if (depth >= 2 || !value || typeof value !== "object" || Array.isArray(value)) {
    return null;
  }
  const row = value as Record<string, unknown>;
  for (const key of [
    "rate",
    "value",
    "default_risk_free_rate",
    "default_risk_free",
  ]) {
    const nested = candidateRate(row[key], depth + 1);
    if (nested != null) return nested;
  }
  return null;
}

/**
 * 从公开设置响应中提取默认无风险利率（小数口径，如 0.015）。
 * 兼容 `{ data: { default_risk_free_rate } }` 与裸对象；缺失/越界/非法返回 null。
 * 显式 0 是合法配置，必须保留（不能用 `||` 回退到默认值）。
 */
export function defaultRiskFreeDecimalFromSettings(
  payload: unknown,
): number | null {
  if (!payload || typeof payload !== "object") return null;
  const roots: Record<string, unknown>[] = [];
  const visit = (value: unknown, depth: number) => {
    if (
      !value ||
      typeof value !== "object" ||
      Array.isArray(value) ||
      depth > 3
    ) {
      return;
    }
    const row = value as Record<string, unknown>;
    roots.push(row);
    for (const key of ["data", "settings", "config"]) {
      if (key in row) visit(row[key], depth + 1);
    }
  };
  visit(payload, 0);
  const keys = [
    "default_risk_free_rate",
    "default_risk_free",
    "risk_free_rate",
    "risk_free",
  ];
  for (const root of roots) {
    for (const key of keys) {
      if (!(key in root)) continue;
      const rate = candidateRate(root[key]);
      if (rate != null && rate >= 0 && rate <= 0.1) return rate;
    }
  }
  return null;
}

/** 公开设置响应 → 表单无风险利率（百分数，如 1.5）；缺失/非法返回 null。 */
export function defaultRiskFreePctFromSettings(payload: unknown): number | null {
  const rate = defaultRiskFreeDecimalFromSettings(payload);
  if (rate == null) return null;
  return +((rate * 100).toFixed(4));
}

/**
 * `bp_basket.params` → 构建器表单值。
 * 存储口径：`lookback_days` 为交易日；`rebalance_band` / `risk_free` 为小数，
 * 表单展示为百分数（与保存时 `band = bandPct / 100` 互逆）。
 * 显式 0（无风险利率 / 风险预算）按原值还原，不被默认值覆盖。
 */
export function basketFormFromRecord(
  record: Pick<BasketRecord, "params">,
  defaults: BasketFormSnapshot = BASKET_FORM_DEFAULTS,
): BasketFormSnapshot {
  const params = (record.params ?? {}) as Record<string, unknown>;
  const start =
    typeof params.start === "string" && params.start !== ""
      ? params.start
      : null;
  const end =
    typeof params.end === "string" && params.end !== "" ? params.end : null;
  const riskBudget = basketRiskBudgetFromParams(params);
  return {
    lookbackDays: Math.max(
      2,
      Math.round(finiteOr(params.lookback_days, defaults.lookbackDays)),
    ),
    bandPct: finiteOr(params.rebalance_band, defaults.bandPct / 100) * 100,
    riskFreePct:
      finiteOr(params.risk_free, defaults.riskFreePct / 100) * 100,
    start,
    end,
    riskBudget: riskBudget ?? defaults.riskBudget,
  };
}
