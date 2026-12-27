/**
 * Pure preview calculations for dashboard cards and stress attribution.
 *
 * All functions here are deterministic and safe for empty / legacy result
 * payloads: missing values stay null (never replaced by fake 0 / equal weights).
 */

export interface PreviewNavPoint {
  date: string;
  nav: number;
  ret: number | null;
}

export interface PreviewWeight {
  key: string;
  label: string;
  weight: number;
}

export interface PreviewWeightSlice extends PreviewWeight {
  isRest?: boolean;
}

export interface PortfolioPreviewMetrics {
  cagr: number | null;
  maxDrawdown: number | null;
  sharpe: number | null;
  trailingYear: number | null;
  ytd: number | null;
}

export interface PortfolioPreview {
  nav: PreviewNavPoint[];
  navStartDate: string | null;
  navEndDate: string | null;
  weights: PreviewWeight[];
  topWeights: PreviewWeight[];
  restWeight: number | null;
  weightTotal: number | null;
  /** 资产总数（列表接口的 weight_count；完整结果取 weights.length；无权重为 null）。 */
  weightCount: number | null;
  weightSlices: PreviewWeightSlice[];
  metrics: PortfolioPreviewMetrics;
}

export interface StressWindowContribution {
  symbol: string;
  contribution_pct: number;
}

export interface StressWindow {
  label: string;
  start_date: string;
  end_date: string;
  return_pct: number;
  fee_pct: number;
  residual_pct: number;
  contributions: StressWindowContribution[];
}

export interface StressWindowTotals {
  assetSum: number;
  net: number;
  difference: number;
  positiveSum: number;
  negativeSum: number;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function toFinite(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim() !== "") {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

function normalizeDate(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const match = /^(\d{4}-\d{2}-\d{2})/.exec(value.trim());
  if (!match) return null;
  const date = match[1];
  const ms = Date.parse(`${date}T00:00:00Z`);
  if (!Number.isFinite(ms)) return null;
  const parsed = new Date(ms);
  if (
    parsed.getUTCFullYear() !== Number(date.slice(0, 4)) ||
    parsed.getUTCMonth() + 1 !== Number(date.slice(5, 7)) ||
    parsed.getUTCDate() !== Number(date.slice(8, 10))
  ) {
    return null;
  }
  return date;
}

function dateMs(date: string): number {
  return Date.parse(`${date}T00:00:00Z`);
}

function shiftYearUtc(ms: number, delta: number): number {
  const d = new Date(ms);
  const year = d.getUTCFullYear() + delta;
  const month = d.getUTCMonth();
  const day = d.getUTCDate();
  const candidate = Date.UTC(year, month, day);
  const parsed = new Date(candidate);
  if (parsed.getUTCMonth() !== month) {
    // Feb 29 -> Feb 28 on a non-leap target year.
    return Date.UTC(year, month + 1, 0);
  }
  return candidate;
}

function extractNav(root: Record<string, unknown>): PreviewNavPoint[] {
  const raw = root.nav;
  if (!Array.isArray(raw)) return [];
  const byDate = new Map<string, PreviewNavPoint>();
  for (const item of raw) {
    const row = asRecord(item);
    if (!row) continue;
    const date = normalizeDate(row.trade_date ?? row.date);
    if (!date) continue;
    const nav = toFinite(row.nav);
    if (nav == null || nav <= 0) continue;
    const ret = toFinite(row.ret);
    byDate.set(date, { date, nav, ret });
  }
  return [...byDate.values()].sort((a, b) => a.date.localeCompare(b.date));
}

function extractWeights(root: Record<string, unknown>): PreviewWeight[] {
  const candidates = [root.weights, root.current_weights, root.latest_weights];
  for (const candidate of candidates) {
    if (!Array.isArray(candidate)) continue;
    const out: PreviewWeight[] = [];
    const seen = new Set<string>();
    for (const item of candidate) {
      const row = asRecord(item);
      if (!row) continue;
      const weight = toFinite(row.weight);
      if (weight == null || weight <= 0) continue;

      const symbol =
        typeof row.symbol === "string" ? row.symbol.trim() : "";
      const source =
        typeof row.source === "string" ? row.source.trim() : "";
      const explicitKey =
        typeof row.key === "string" ? row.key.trim() : "";
      const key =
        explicitKey ||
        (symbol && source ? `${symbol}@${source}` : symbol || source);
      if (!key || seen.has(key)) continue;

      const name =
        typeof row.name === "string" && row.name.trim()
          ? row.name.trim()
          : typeof row.display_name === "string" &&
              row.display_name.trim()
            ? row.display_name.trim()
            : "";
      out.push({ key, label: name || symbol || key, weight });
      seen.add(key);
    }
    if (out.length > 0) {
      return out.sort(
        (a, b) =>
          b.weight - a.weight || a.label.localeCompare(b.label, "zh-CN"),
      );
    }
  }
  return [];
}

function deriveCagr(nav: PreviewNavPoint[]): number | null {
  if (nav.length < 2) return null;
  const first = nav[0];
  const last = nav[nav.length - 1];
  const days = (dateMs(last.date) - dateMs(first.date)) / 86_400_000;
  if (!(days > 0)) return null;
  const ratio = last.nav / first.nav;
  if (!(ratio > 0)) return null;
  return Math.pow(ratio, 365.25 / days) - 1;
}

function deriveMaxDrawdown(nav: PreviewNavPoint[]): number | null {
  if (nav.length < 2) return null;
  let peak = nav[0].nav;
  let maxDrawdown = 0;
  for (let i = 1; i < nav.length; i += 1) {
    const value = nav[i].nav;
    if (value > peak) peak = value;
    if (peak > 0) {
      const drawdown = value / peak - 1;
      if (drawdown < maxDrawdown) maxDrawdown = drawdown;
    }
  }
  return maxDrawdown;
}

/**
 * Trailing 1-year return using the last trading close at or before the
 * one-year cutoff. If the series does not reach back that far, return null
 * instead of falling back to the first available point.
 */
function trailingYearReturn(nav: PreviewNavPoint[]): number | null {
  if (nav.length < 2) return null;
  const last = nav[nav.length - 1];
  const cutoff = shiftYearUtc(dateMs(last.date), -1);
  for (let i = nav.length - 2; i >= 0; i -= 1) {
    if (dateMs(nav[i].date) <= cutoff) {
      const base = nav[i].nav;
      return base > 0 ? last.nav / base - 1 : null;
    }
  }
  return null;
}

/**
 * Year-to-date return using the prior calendar year's last trading close.
 * No prior-year observation => null (true unavailable, not 0).
 */
function ytdReturn(nav: PreviewNavPoint[]): number | null {
  if (nav.length < 2) return null;
  const last = nav[nav.length - 1];
  const lastDate = new Date(dateMs(last.date));
  const cutoff = Date.UTC(lastDate.getUTCFullYear() - 1, 11, 31);
  for (let i = nav.length - 2; i >= 0; i -= 1) {
    if (dateMs(nav[i].date) <= cutoff) {
      const base = nav[i].nav;
      return base > 0 ? last.nav / base - 1 : null;
    }
  }
  return null;
}

function emptyPreview(): PortfolioPreview {
  return {
    nav: [],
    navStartDate: null,
    navEndDate: null,
    weights: [],
    topWeights: [],
    restWeight: null,
    weightTotal: null,
    weightCount: null,
    weightSlices: [],
    metrics: {
      cagr: null,
      maxDrawdown: null,
      sharpe: null,
      trailingYear: null,
      ytd: null,
    },
  };
}

function readMetric(
  sources: Record<string, unknown>[],
  key: string,
): number | null {
  for (const source of sources) {
    const value = toFinite(source[key]);
    if (value != null) return value;
  }
  return null;
}

export function computePortfolioPreview(latestResult: unknown): PortfolioPreview {
  const root = asRecord(latestResult);
  if (!root) return emptyPreview();

  const nav = extractNav(root);
  const weights = extractWeights(root);
  const topWeights = weights.slice(0, 5);
  // 列表接口只返回前 5 大权重，并附 other_weight / weight_total / weight_count；
  // 完整结果（详情）则给出全部权重。两种形态都要得到「前 5 大 + 其他」的正确环形图。
  const explicitOther = toFinite(root.other_weight);
  const explicitTotal = toFinite(root.weight_total);
  const restWeight =
    weights.length > 5
      ? weights.slice(5).reduce((sum, row) => sum + row.weight, 0)
      : explicitOther != null
        ? explicitOther
        : weights.length > 0
          ? 0
          : null;
  const weightTotal =
    weights.length > 0
      ? explicitTotal != null
        ? explicitTotal
        : weights.reduce((sum, row) => sum + row.weight, 0)
      : null;
  const explicitCount = toFinite(root.weight_count);
  const weightCount =
    weights.length > 0
      ? explicitCount != null && explicitCount >= weights.length
        ? explicitCount
        : weights.length
      : null;
  const weightSlices: PreviewWeightSlice[] = [
    ...topWeights,
    ...(restWeight != null && restWeight > 0
      ? [
          {
            key: "__rest__",
            label: "其他",
            weight: restWeight,
            isRest: true,
          },
        ]
      : []),
  ];

  const metricsRecord = asRecord(root.metrics);
  const portfolioRecord = metricsRecord
    ? asRecord(metricsRecord.portfolio)
    : null;
  const metricSources: Record<string, unknown>[] = [];
  for (const source of [root, metricsRecord, portfolioRecord]) {
    if (source) metricSources.push(source);
  }

  const providedCagr = readMetric(metricSources, "annualized_return");
  const providedDrawdown = readMetric(metricSources, "max_drawdown");
  const providedSharpe = readMetric(metricSources, "sharpe");
  // 列表接口按完整净值序列精确计算 1Y / YTD；优先用后端值，缺省才从缩略 nav 近似。
  const providedTrailingYear = readMetric(metricSources, "return_1y");
  const providedYtd = readMetric(metricSources, "ytd_return");

  return {
    nav,
    navStartDate: nav[0]?.date ?? null,
    navEndDate: nav.length > 0 ? nav[nav.length - 1].date : null,
    weights,
    topWeights,
    restWeight,
    weightTotal,
    weightCount,
    weightSlices,
    metrics: {
      cagr: providedCagr ?? deriveCagr(nav),
      maxDrawdown: providedDrawdown ?? deriveMaxDrawdown(nav),
      sharpe: providedSharpe,
      trailingYear: providedTrailingYear ?? trailingYearReturn(nav),
      ytd: providedYtd ?? ytdReturn(nav),
    },
  };
}

/**
 * Extract precomputed stress windows from:
 * - `metrics.stress_windows`
 * - `metrics.portfolio.stress_windows`
 * - a raw windows array
 *
 * Incomplete entries are skipped rather than backfilled with zeros.
 */
export function extractStressWindows(source: unknown): StressWindow[] {
  const candidates: unknown[] = [];
  if (Array.isArray(source)) candidates.push(source);
  const record = asRecord(source);
  if (record) {
    candidates.push(record.stress_windows);
    const portfolio = asRecord(record.portfolio);
    if (portfolio) candidates.push(portfolio.stress_windows);
  }

  let raw: unknown[] | null = null;
  for (const candidate of candidates) {
    if (Array.isArray(candidate)) {
      raw = candidate;
      break;
    }
  }
  if (!raw) return [];

  const out: StressWindow[] = [];
  for (const item of raw) {
    const row = asRecord(item);
    if (!row) continue;
    const label =
      typeof row.label === "string" ? row.label.trim() : "";
    const startDate = normalizeDate(row.start_date);
    const endDate = normalizeDate(row.end_date);
    const returnPct = toFinite(row.return_pct);
    const feePct = toFinite(row.fee_pct);
    const residualPct = toFinite(row.residual_pct);
    if (
      !label ||
      !startDate ||
      !endDate ||
      returnPct == null ||
      feePct == null ||
      residualPct == null
    ) {
      continue;
    }

    const contributions: StressWindowContribution[] = [];
    if (Array.isArray(row.contributions)) {
      for (const contribution of row.contributions) {
        const c = asRecord(contribution);
        if (!c) continue;
        const symbol =
          typeof c.symbol === "string" ? c.symbol.trim() : "";
        const value = toFinite(c.contribution_pct);
        if (!symbol || value == null) continue;
        contributions.push({ symbol, contribution_pct: value });
      }
    }

    out.push({
      label,
      start_date: startDate,
      end_date: endDate,
      return_pct: returnPct,
      fee_pct: feePct,
      residual_pct: residualPct,
      contributions,
    });
  }
  return out;
}

export function stressWindowTotals(window: StressWindow): StressWindowTotals {
  let assetSum = 0;
  let positiveSum = 0;
  let negativeSum = 0;
  for (const contribution of window.contributions) {
    const value = contribution.contribution_pct;
    assetSum += value;
    if (value > 0) positiveSum += value;
    if (value < 0) negativeSum += value;
  }
  const net = assetSum + window.fee_pct + window.residual_pct;
  return {
    assetSum,
    net,
    difference: window.return_pct - net,
    positiveSum,
    negativeSum,
  };
}
