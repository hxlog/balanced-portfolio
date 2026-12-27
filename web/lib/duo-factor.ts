/**
 * Binance BTCUSDT/ETHUSDT 纯函数层：单位、USDT 同日汇总、UTC 覆盖、
 * Spearman 秩相关与块 ICIR。无 DB / Next 依赖，服务端与客户端共用。
 */

export const DUO_COINS = ["BTCUSDT", "ETHUSDT"] as const;
export type DuoCoin = (typeof DUO_COINS)[number];

export const DUO_SCOPES = ["BTCUSDT", "ETHUSDT", "DUO_USDT"] as const;
export type DuoScope = (typeof DUO_SCOPES)[number];

export const DUO_METRIC_KEYS = [
  "price",
  "topAccounts",
  "topPositions",
  "globalAccounts",
  "takerRatio",
  "oiUsdt",
  "oiUnits",
  "fundingRate",
] as const;
export type DuoMetricKey = (typeof DUO_METRIC_KEYS)[number];

export type DuoMetricKind =
  | "price"
  | "ratio"
  | "usdt"
  | "base_units"
  | "percent";

export interface DuoMetricDef {
  key: DuoMetricKey;
  label: string;
  shortLabel: string;
  precision: number;
  duoAllowed: boolean;
  kind: DuoMetricKind;
}

export const DUO_METRICS: Record<DuoMetricKey, DuoMetricDef> = {
  price: {
    key: "price",
    label: "收盘价",
    shortLabel: "收盘价",
    precision: 2,
    duoAllowed: false,
    kind: "price",
  },
  topAccounts: {
    key: "topAccounts",
    label: "大户账户多空比",
    shortLabel: "大户账户比",
    precision: 2,
    duoAllowed: false,
    kind: "ratio",
  },
  topPositions: {
    key: "topPositions",
    label: "大户持仓多空比",
    shortLabel: "大户持仓比",
    precision: 2,
    duoAllowed: false,
    kind: "ratio",
  },
  globalAccounts: {
    key: "globalAccounts",
    label: "全市场账户多空比",
    shortLabel: "全市场账户比",
    precision: 2,
    duoAllowed: false,
    kind: "ratio",
  },
  takerRatio: {
    key: "takerRatio",
    label: "主动买卖量比",
    shortLabel: "主动买卖比",
    precision: 2,
    duoAllowed: false,
    kind: "ratio",
  },
  oiUsdt: {
    key: "oiUsdt",
    label: "OI 名义价值",
    shortLabel: "OI 名义",
    precision: 0,
    duoAllowed: true,
    kind: "usdt",
  },
  oiUnits: {
    key: "oiUnits",
    label: "OI 合约量",
    shortLabel: "OI 合约量",
    precision: 2,
    duoAllowed: false,
    kind: "base_units",
  },
  fundingRate: {
    key: "fundingRate",
    label: "资金费率（日均）",
    shortLabel: "资金费率",
    precision: 4,
    duoAllowed: false,
    kind: "percent",
  },
};

export interface DuoDay {
  symbol: DuoCoin;
  date: string;
  close: number | null;
  quoteVolumeUsdt: number | null;
  takerBuyQuoteUsdt: number | null;
  takerRatio: number | null;
  oiUnits: number | null;
  oiUsdt: number | null;
  globalAccounts: number | null;
  topAccounts: number | null;
  topPositions: number | null;
  fundingRate: number | null;
  metricsAt: string | null;
  samples: number | null;
  expectedSamples: number | null;
  gapCount: number | null;
  complete: boolean;
  source: string;
  metricsSource: string | null;
  klinesSource: string | null;
  fundingSource: string | null;
}

/** BTCUSDT+ETHUSDT 合计；只在两标的同一 UTC 日均完整时存在，且仅含 USDT 金额。 */
export interface DuoTotalDay {
  date: string;
  oiUsdt: number | null;
  quoteVolumeUsdt: number | null;
  takerBuyQuoteUsdt: number | null;
}

export function metricValue(
  day: DuoDay,
  metric: DuoMetricKey,
): number | null {
  let raw: number | null;
  switch (metric) {
    case "price":
      raw = day.close;
      break;
    case "topAccounts":
      raw = day.topAccounts;
      break;
    case "topPositions":
      raw = day.topPositions;
      break;
    case "globalAccounts":
      raw = day.globalAccounts;
      break;
    case "takerRatio":
      raw = day.takerRatio;
      break;
    case "oiUsdt":
      raw = day.oiUsdt;
      break;
    case "oiUnits":
      raw = day.oiUnits;
      break;
    case "fundingRate":
      raw = day.fundingRate;
      break;
    default:
      raw = null;
  }
  if (raw == null || !Number.isFinite(raw)) return null;
  // Binance 资金费率为小数（如 0.0001），看板统一展示为百分比。
  return metric === "fundingRate" ? raw * 100 : raw;
}

export function metricUnit(scope: DuoScope, metric: DuoMetricKey): string {
  if (scope === "DUO_USDT") return metric === "oiUsdt" ? "USDT" : "—";
  if (metric === "price" || metric === "oiUsdt") return "USDT";
  if (metric === "oiUnits") return scope === "ETHUSDT" ? "ETH" : "BTC";
  if (metric === "fundingRate") return "%";
  return "x";
}

export function metricLabel(scope: DuoScope, metric: DuoMetricKey): string {
  if (scope === "DUO_USDT") {
    return metric === "oiUsdt" ? "BTC+ETH 合计 OI 名义" : "—";
  }
  return DUO_METRICS[metric].label;
}

export function metricShortLabel(
  scope: DuoScope,
  metric: DuoMetricKey,
): string {
  if (scope === "DUO_USDT") return "合计 OI";
  return DUO_METRICS[metric].shortLabel;
}

export function metricAxisLabel(scope: DuoScope, metric: DuoMetricKey): string {
  if (scope === "DUO_USDT") {
    return metric === "oiUsdt" ? "合计 OI (USDT)" : "—";
  }
  switch (metric) {
    case "price":
      return "价格 (USDT)";
    case "topAccounts":
      return "大户账户比 (x)";
    case "topPositions":
      return "大户持仓比 (x)";
    case "globalAccounts":
      return "全市场账户比 (x)";
    case "takerRatio":
      return "主动买卖比 (x)";
    case "oiUsdt":
      return "OI 名义 (USDT)";
    case "oiUnits":
      return `OI (${metricUnit(scope, metric)})`;
    case "fundingRate":
      return "资金费率 (%)";
    default:
      return "—";
  }
}

function sumNullable(
  a: number | null,
  b: number | null,
): number | null {
  if (
    a == null ||
    b == null ||
    !Number.isFinite(a) ||
    !Number.isFinite(b)
  ) {
    return null;
  }
  const total = a + b;
  return Number.isFinite(total) ? total : null;
}

/**
 * 只汇总同 UTC 日且两标的均 complete=true 的 USDT 金额。
 * oi_units 为币本位（BTC/ETH 不同单位），绝不跨币种相加，也不出现在结果中。
 */
export function combineDuoDays(days: readonly DuoDay[]): DuoTotalDay[] {
  const byDate = new Map<string, Partial<Record<DuoCoin, DuoDay>>>();
  for (const day of days) {
    if (!day.complete) continue;
    const entry = byDate.get(day.date) ?? {};
    entry[day.symbol] = day;
    byDate.set(day.date, entry);
  }

  const out: DuoTotalDay[] = [];
  for (const date of [...byDate.keys()].sort()) {
    const entry = byDate.get(date);
    if (!entry) continue;
    const btc = entry.BTCUSDT;
    const eth = entry.ETHUSDT;
    if (!btc || !eth || !btc.complete || !eth.complete) continue;
    out.push({
      date,
      oiUsdt: sumNullable(btc.oiUsdt, eth.oiUsdt),
      quoteVolumeUsdt: sumNullable(
        btc.quoteVolumeUsdt,
        eth.quoteVolumeUsdt,
      ),
      takerBuyQuoteUsdt: sumNullable(
        btc.takerBuyQuoteUsdt,
        eth.takerBuyQuoteUsdt,
      ),
    });
  }
  return out;
}

// ---------------------------------------------------------------------------
// UTC 日期与覆盖
// ---------------------------------------------------------------------------

export function addUtcDays(date: string, days: number): string {
  const [year, month, day] = date.split("-").map(Number);
  const ms = Date.UTC(year, month - 1, day) + Math.trunc(days) * 86_400_000;
  return new Date(ms).toISOString().slice(0, 10);
}

export function utcDatesBetween(start: string, end: string): string[] {
  if (!start || !end || start > end) return [];
  const out: string[] = [];
  let cursor = start;
  for (let i = 0; i < 5000 && cursor <= end; i += 1) {
    out.push(cursor);
    cursor = addUtcDays(cursor, 1);
  }
  return out;
}

export interface DuoGap {
  start: string;
  end: string;
  days: number;
}

export interface DuoCoverage {
  expectedDays: number;
  completeDays: number;
  missingDays: number;
  gaps: DuoGap[];
}

export function computeCoverage(
  dates: readonly string[],
  presentDates: Iterable<string>,
): DuoCoverage {
  const present =
    presentDates instanceof Set
      ? presentDates
      : new Set(presentDates);
  const ordered = [...dates].sort();

  let completeDays = 0;
  const gaps: DuoGap[] = [];
  let runStart: string | null = null;
  let runEnd: string | null = null;
  let runDays = 0;

  const flush = () => {
    if (runStart && runEnd) {
      gaps.push({ start: runStart, end: runEnd, days: runDays });
    }
    runStart = null;
    runEnd = null;
    runDays = 0;
  };

  for (const date of ordered) {
    if (present.has(date)) {
      completeDays += 1;
      flush();
      continue;
    }
    if (!runStart || !runEnd) {
      runStart = date;
      runEnd = date;
      runDays = 1;
      continue;
    }
    if (addUtcDays(runEnd, 1) === date) {
      runEnd = date;
      runDays += 1;
    } else {
      flush();
      runStart = date;
      runEnd = date;
      runDays = 1;
    }
  }
  flush();

  return {
    expectedDays: ordered.length,
    completeDays,
    missingDays: ordered.length - completeDays,
    gaps,
  };
}

// ---------------------------------------------------------------------------
// Spearman 与因子统计
// ---------------------------------------------------------------------------

export function rankAverage(values: readonly number[]): number[] {
  const n = values.length;
  const order = values.map((_, index) => index);
  order.sort((a, b) => values[a] - values[b] || a - b);

  const ranks = new Array<number>(n).fill(0);
  let i = 0;
  while (i < n) {
    let j = i;
    while (j + 1 < n && values[order[j + 1]] === values[order[i]]) {
      j += 1;
    }
    const avgRank = (i + 1 + (j + 1)) / 2;
    for (let k = i; k <= j; k += 1) {
      ranks[order[k]] = avgRank;
    }
    i = j + 1;
  }
  return ranks;
}

export function spearman(
  x: readonly number[],
  y: readonly number[],
): number | null {
  if (x.length !== y.length || x.length < 3) return null;
  const n = x.length;
  for (let i = 0; i < n; i += 1) {
    if (!Number.isFinite(x[i]) || !Number.isFinite(y[i])) return null;
  }
  const rx = rankAverage(x);
  const ry = rankAverage(y);
  const meanX = rx.reduce((sum, v) => sum + v, 0) / n;
  const meanY = ry.reduce((sum, v) => sum + v, 0) / n;

  let covariance = 0;
  let varianceX = 0;
  let varianceY = 0;
  for (let i = 0; i < n; i += 1) {
    const dx = rx[i] - meanX;
    const dy = ry[i] - meanY;
    covariance += dx * dy;
    varianceX += dx * dx;
    varianceY += dy * dy;
  }
  const denominator = Math.sqrt(varianceX * varianceY);
  if (!Number.isFinite(denominator) || denominator <= 1e-12) return null;
  const r = covariance / denominator;
  if (!Number.isFinite(r)) return null;
  return Math.max(-1, Math.min(1, r));
}

export interface DuoFuturePair {
  date: string;
  futureDate: string;
  signal: number;
  futureReturn: number;
}

/**
 * 信号日 t 的指标值 vs t→t+h 的 UTC 日收益。
 * 要求 t 与 t+h 为精确 UTC 日期，且 [t, t+h] 每日均有完整观测（不跳日补位）。
 */
export function futureReturnPairs(
  days: readonly DuoDay[],
  coin: DuoCoin,
  metric: DuoMetricKey,
  horizonDays: number,
): DuoFuturePair[] {
  if (!Number.isInteger(horizonDays) || horizonDays < 1) return [];
  const byDate = new Map<string, DuoDay>();
  for (const day of days) {
    if (day.symbol !== coin || !day.complete) continue;
    byDate.set(day.date, day);
  }

  const out: DuoFuturePair[] = [];
  for (const date of [...byDate.keys()].sort()) {
    const base = byDate.get(date);
    if (!base) continue;
    const signal = metricValue(base, metric);
    if (signal == null) continue;
    const close0 = base.close;
    if (
      close0 == null ||
      !Number.isFinite(close0) ||
      close0 <= 0
    ) {
      continue;
    }

    let continuous = true;
    for (let k = 1; k <= horizonDays; k += 1) {
      const row = byDate.get(addUtcDays(date, k));
      if (
        !row ||
        !row.complete ||
        row.close == null ||
        !Number.isFinite(row.close) ||
        row.close <= 0
      ) {
        continuous = false;
        break;
      }
    }
    if (!continuous) continue;

    const futureDate = addUtcDays(date, horizonDays);
    const closeH = byDate.get(futureDate)?.close ?? null;
    if (
      closeH == null ||
      !Number.isFinite(closeH) ||
      closeH <= 0
    ) {
      continue;
    }
    const futureReturn = closeH / close0 - 1;
    if (!Number.isFinite(futureReturn)) continue;
    out.push({ date, futureDate, signal, futureReturn });
  }
  return out;
}

export type DuoBlockMode = "quarter" | "year";

export function calendarBlockKey(
  date: string,
  mode: DuoBlockMode,
): string {
  const [year, month] = date.split("-").map(Number);
  if (mode === "year") return String(year);
  return `${year}-Q${Math.floor((month - 1) / 3) + 1}`;
}

export interface DuoBlockIc {
  usedBlocks: number;
  suppressedBlocks: number;
  meanIc: number | null;
  dispersion: number | null;
  icir: number | null;
}

export interface DuoHorizonStat {
  horizonDays: number;
  samples: number;
  ic: number | null;
  quarterly: DuoBlockIc;
  annual: DuoBlockIc;
}

export type DuoFactorStats = Record<
  DuoCoin,
  Record<DuoMetricKey, DuoHorizonStat[]>
>;

export interface DuoFactorConfig {
  method: "spearman_time_series_ic";
  horizons: number[];
  minIcSamples: number;
  minBlockPairs: number;
  minBlocks: number;
  blockModes: DuoBlockMode[];
  signalRule: string;
  returnRule: string;
  caution: string;
}

export interface DuoFactorAnalysis {
  config: DuoFactorConfig;
  stats: DuoFactorStats;
}

export interface DuoFactorOptions {
  horizons?: readonly number[];
  minIcSamples?: number;
  minBlockPairs?: number;
  minBlocks?: number;
}

export const DUO_FACTOR_HORIZONS = [1, 3, 7, 14, 30] as const;
export const DUO_FACTOR_MIN_IC_SAMPLES = 30;
export const DUO_FACTOR_MIN_BLOCK_PAIRS = 15;
export const DUO_FACTOR_MIN_BLOCKS = 2;

interface ResolvedFactorOptions {
  horizons: number[];
  minIcSamples: number;
  minBlockPairs: number;
  minBlocks: number;
}

function resolveFactorOptions(
  options?: DuoFactorOptions,
): ResolvedFactorOptions {
  const rawHorizons = options?.horizons ?? DUO_FACTOR_HORIZONS;
  const horizons = [
    ...new Set(
      rawHorizons
        .map((h) => Math.trunc(h))
        .filter((h) => Number.isFinite(h) && h >= 1),
    ),
  ].sort((a, b) => a - b);

  return {
    horizons,
    minIcSamples: Math.max(
      3,
      Math.trunc(options?.minIcSamples ?? DUO_FACTOR_MIN_IC_SAMPLES),
    ),
    minBlockPairs: Math.max(
      3,
      Math.trunc(options?.minBlockPairs ?? DUO_FACTOR_MIN_BLOCK_PAIRS),
    ),
    minBlocks: Math.max(
      1,
      Math.trunc(options?.minBlocks ?? DUO_FACTOR_MIN_BLOCKS),
    ),
  };
}

function sampleStdDev(values: readonly number[]): number | null {
  if (values.length < 2) return null;
  const mean = values.reduce((sum, v) => sum + v, 0) / values.length;
  let sumSq = 0;
  for (const v of values) {
    const d = v - mean;
    sumSq += d * d;
  }
  const variance = sumSq / (values.length - 1);
  if (!Number.isFinite(variance) || variance < 0) return null;
  return Math.sqrt(variance);
}

function computeBlockIc(
  pairs: readonly DuoFuturePair[],
  mode: DuoBlockMode,
  minBlockPairs: number,
  minBlocks: number,
): DuoBlockIc {
  const groups = new Map<string, DuoFuturePair[]>();
  for (const pair of pairs) {
    const key = calendarBlockKey(pair.date, mode);
    const bucket = groups.get(key) ?? [];
    bucket.push(pair);
    groups.set(key, bucket);
  }

  const ics: number[] = [];
  let suppressedBlocks = 0;
  for (const key of [...groups.keys()].sort()) {
    const bucket = groups.get(key) ?? [];
    if (bucket.length < minBlockPairs) {
      suppressedBlocks += 1;
      continue;
    }
    const r = spearman(
      bucket.map((p) => p.signal),
      bucket.map((p) => p.futureReturn),
    );
    if (r == null) {
      suppressedBlocks += 1;
      continue;
    }
    ics.push(r);
  }

  const usedBlocks = ics.length;
  const meanIc =
    usedBlocks > 0
      ? ics.reduce((sum, v) => sum + v, 0) / usedBlocks
      : null;
  const dispersion = sampleStdDev(ics);
  const icir =
    usedBlocks >= minBlocks &&
    meanIc != null &&
    dispersion != null &&
    dispersion > 1e-12
      ? meanIc / dispersion
      : null;

  return { usedBlocks, suppressedBlocks, meanIc, dispersion, icir };
}

export function computeHorizonStat(
  days: readonly DuoDay[],
  coin: DuoCoin,
  metric: DuoMetricKey,
  horizonDays: number,
  options?: DuoFactorOptions,
): DuoHorizonStat {
  const cfg = resolveFactorOptions(options);
  const pairs = futureReturnPairs(days, coin, metric, horizonDays);
  const samples = pairs.length;
  const ic =
    samples >= cfg.minIcSamples
      ? spearman(
          pairs.map((p) => p.signal),
          pairs.map((p) => p.futureReturn),
        )
      : null;

  return {
    horizonDays,
    samples,
    ic,
    quarterly: computeBlockIc(
      pairs,
      "quarter",
      cfg.minBlockPairs,
      cfg.minBlocks,
    ),
    annual: computeBlockIc(
      pairs,
      "year",
      cfg.minBlockPairs,
      cfg.minBlocks,
    ),
  };
}

export function computeFactorAnalysis(
  days: readonly DuoDay[],
  options?: DuoFactorOptions,
): DuoFactorAnalysis {
  const cfg = resolveFactorOptions(options);
  const stats: DuoFactorStats = {
    BTCUSDT: {} as Record<DuoMetricKey, DuoHorizonStat[]>,
    ETHUSDT: {} as Record<DuoMetricKey, DuoHorizonStat[]>,
  };

  for (const coin of DUO_COINS) {
    for (const metric of DUO_METRIC_KEYS) {
      stats[coin][metric] = cfg.horizons.map((horizonDays) =>
        computeHorizonStat(days, coin, metric, horizonDays, {
          horizons: cfg.horizons,
          minIcSamples: cfg.minIcSamples,
          minBlockPairs: cfg.minBlockPairs,
          minBlocks: cfg.minBlocks,
        }),
      );
    }
  }

  return {
    config: {
      method: "spearman_time_series_ic",
      horizons: [...cfg.horizons],
      minIcSamples: cfg.minIcSamples,
      minBlockPairs: cfg.minBlockPairs,
      minBlocks: cfg.minBlocks,
      blockModes: ["quarter", "year"],
      signalRule:
        "信号日 t 使用当日 UTC 完整日指标（衍生品指标为当日 23:55 UTC 观测）；不使用未来值。",
      returnRule:
        "未来收益 = close(t+h)/close(t)-1；t 与 t+h 为精确 UTC 日期，且 [t, t+h] 每日均为 complete=true，无缺口。",
      caution:
        "1/3/7/14/30 日前瞻窗口相互重叠，样本不独立；ICIR 仅为历史块间描述，不是预测评分或未来收益预测。",
    },
    stats,
  };
}
