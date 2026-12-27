/**
 * CFFEX 股指期货基差与展期成本纯计算模块。
 *
 * 口径：
 * - 基差 = 现货指数收盘 - 期货收盘（S - F；与 bp_api/cffex.py 同口径）
 * - 升贴水率 = (F / S - 1) × 100，正=升水，负=贴水
 * - 年化升贴水率 = 升贴水率 × 365 / 到期天数（ACT365）
 * - 展期成本：近月→远月，多头成本 = (远月 - 近月) / 现货；空头反向；正=成本，负=收益
 * - 到期日：合约月第三个周五；遇非交易日顺延至官方日历下一个已验证交易日；未知/过期返回 null
 */

export const VARIETIES = ["IF", "IH", "IC", "IM"] as const;
export type Variety = (typeof VARIETIES)[number];

export const VARIETY_NAMES: Record<Variety, string> = {
  IF: "沪深300",
  IH: "上证50",
  IC: "中证500",
  IM: "中证1000",
};

export const INDEX_SYMBOL_BY_VARIETY: Record<Variety, string> = {
  IF: "000300",
  IH: "000016",
  IC: "000905",
  IM: "000852",
};

export const ALLOWED_INDEX_SOURCES = ["csindex_perf", "cn_index_sina"] as const;
export type AllowedIndexSource = (typeof ALLOWED_INDEX_SOURCES)[number];

export const QUARTERLY_MONTHS = new Set([3, 6, 9, 12]);

export type SeriesGranularity = "daily" | "weekly" | "monthly";

export const RANGE_KEYS = ["1Y", "3Y", "5Y"] as const;
export type RangeKey = (typeof RANGE_KEYS)[number];

export const RANGE_DAYS: Record<RangeKey, number> = {
  "1Y": 365,
  "3Y": 365 * 3,
  "5Y": 365 * 5,
};

export const RANGE_GRANULARITY: Record<RangeKey, SeriesGranularity> = {
  "1Y": "daily",
  "3Y": "weekly",
  "5Y": "monthly",
};

export const MEASURE_KEYS = ["basis", "premium", "ann", "rollLong"] as const;
export type MeasureKey = (typeof MEASURE_KEYS)[number];

export type ContractSlot = "当月" | "次月" | "当季" | "次季" | "其他";

export interface ContractDailyRow {
  tradeDate: string;
  symbol: string;
  variety: Variety;
  open: number | null;
  high: number | null;
  low: number | null;
  close: number;
  settle: number | null;
  volume: number | null;
  openInterest: number | null;
  preSettle: number | null;
  turnover: number | null;
}

export interface IndexDailyRow {
  tradeDate: string;
  symbol: string;
  close: number;
  source: string;
}

export interface OfficialCalendar {
  sessions: ReadonlySet<string>;
  minDate: string | null;
  maxDate: string | null;
}

export interface ContractSnapshot {
  symbol: string;
  variety: Variety;
  slot: ContractSlot;
  maturityOrder: number;
  open: number | null;
  high: number | null;
  low: number | null;
  close: number;
  settle: number | null;
  volume: number | null;
  openInterest: number | null;
  preSettle: number | null;
  turnover: number | null;
  expiryDate: string | null;
  daysToExpiry: number | null;
  basis: number | null;
  premiumPct: number | null;
  annPremiumPct: number | null;
  isDominant: boolean;
}

export interface RollCostRow {
  fromSlot: ContractSlot;
  toSlot: ContractSlot;
  fromSymbol: string;
  toSymbol: string;
  fromClose: number;
  toClose: number;
  longCostPoints: number | null;
  longCostPct: number | null;
  shortCostPoints: number | null;
  shortCostPct: number | null;
}

export interface VarietySnapshot {
  variety: Variety;
  name: string;
  indexSymbol: string;
  tradeDate: string | null;
  futuresDate: string | null;
  indexDate: string | null;
  indexClose: number | null;
  indexSource: string | null;
  contracts: ContractSnapshot[];
  rolls: RollCostRow[];
}

export interface SeriesPoint {
  date: string;
  basis: number | null;
  premium: number | null;
  ann: number | null;
  rollLongPct: number | null;
  rollLongPoints: number | null;
  indexClose: number | null;
  nearSymbol: string | null;
  farSymbol: string | null;
}

export interface RangeSeries {
  key: RangeKey;
  granularity: SeriesGranularity;
  points: SeriesPoint[];
}

export interface StatBlock {
  count: number;
  latest: number | null;
  latestPercentile: number | null;
  min: number | null;
  max: number | null;
  p10: number | null;
  p30: number | null;
  p50: number | null;
  p70: number | null;
  p90: number | null;
  mean: number | null;
  std: number | null;
  positiveCount: number;
  negativeCount: number;
}

export type MeasureStats = Record<MeasureKey, StatBlock>;

export interface VarietyHistory {
  variety: Variety;
  ranges: Record<RangeKey, RangeSeries>;
  stats: Record<RangeKey, MeasureStats>;
}

export interface CffexDashboardData {
  asOf: string | null;
  futuresLatestDate: string | null;
  indexLatestDate: string | null;
  calendarAvailable: boolean;
  calendarCoverage: { minDate: string | null; maxDate: string | null };
  sources: {
    futuresDataset: string;
    futuresSource: string;
    indexDataset: string;
    indexSources: string[];
  };
  snapshots: VarietySnapshot[];
  history: Record<Variety, VarietyHistory>;
}

export interface ParsedContract {
  symbol: string;
  variety: Variety;
  year: number;
  month: number;
  isQuarterly: boolean;
}

export interface RollCostCalc {
  longCostPoints: number | null;
  longCostPct: number | null;
  shortCostPoints: number | null;
  shortCostPct: number | null;
}

function pad2(value: number): string {
  return String(value).padStart(2, "0");
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function isPositiveNumber(value: unknown): value is number {
  return isFiniteNumber(value) && value > 0;
}

function isoDateParts(iso: string): { year: number; month: number; day: number } | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
  if (!match) return null;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const date = new Date(Date.UTC(year, month - 1, day));
  if (
    date.getUTCFullYear() !== year ||
    date.getUTCMonth() !== month - 1 ||
    date.getUTCDate() !== day
  ) {
    return null;
  }
  return { year, month, day };
}

export function addDaysIso(iso: string, days: number): string {
  const parts = isoDateParts(iso);
  if (!parts) return iso;
  const date = new Date(Date.UTC(parts.year, parts.month - 1, parts.day + days));
  return `${date.getUTCFullYear()}-${pad2(date.getUTCMonth() + 1)}-${pad2(date.getUTCDate())}`;
}

export function daysBetweenIso(from: string, to: string): number | null {
  const a = isoDateParts(from);
  const b = isoDateParts(to);
  if (!a || !b) return null;
  const ms = Date.UTC(b.year, b.month - 1, b.day) - Date.UTC(a.year, a.month - 1, a.day);
  return Math.round(ms / 86_400_000);
}

/** 合约月第三个周五（名义到期日，不考虑节假日）。 */
export function thirdFridayIso(year: number, month: number): string {
  const first = new Date(Date.UTC(year, month - 1, 1));
  const firstDow = first.getUTCDay();
  const firstFriday = 1 + ((5 - firstDow + 7) % 7);
  const thirdFriday = firstFriday + 14;
  return `${year}-${pad2(month)}-${pad2(thirdFriday)}`;
}

export function parseContractSymbol(symbol: string): ParsedContract | null {
  const normalized = symbol.trim().toUpperCase();
  const match = /^(IF|IH|IC|IM)(\d{2})(\d{2})$/.exec(normalized);
  if (!match) return null;
  const variety = match[1] as Variety;
  if (!VARIETIES.includes(variety)) return null;
  const year = 2000 + Number(match[2]);
  const month = Number(match[3]);
  if (month < 1 || month > 12) return null;
  return {
    symbol: normalized,
    variety,
    year,
    month,
    isQuarterly: QUARTERLY_MONTHS.has(month),
  };
}

/**
 * 解析实际到期日：第三个周五若是官方交易日则直接使用；
 * 否则顺延至官方日历中下一个已验证交易日。
 * 日历覆盖范围外、缺失、或 31 天内找不到交易日时返回 null。
 */
export function resolveExpiryDate(symbol: string, calendar: OfficialCalendar): string | null {
  const parsed = parseContractSymbol(symbol);
  if (!parsed) return null;
  if (!calendar.minDate || !calendar.maxDate || calendar.sessions.size === 0) return null;

  const nominal = thirdFridayIso(parsed.year, parsed.month);
  if (nominal < calendar.minDate || nominal > calendar.maxDate) return null;
  if (calendar.sessions.has(nominal)) return nominal;

  for (let offset = 1; offset <= 31; offset += 1) {
    const candidate = addDaysIso(nominal, offset);
    if (candidate > calendar.maxDate) break;
    if (calendar.sessions.has(candidate)) return candidate;
  }
  return null;
}

/** 返回距到期自然日；过期返回 null；到期日当天返回 0。 */
export function computeDaysToExpiry(tradeDate: string, expiryDate: string | null): number | null {
  if (!expiryDate) return null;
  const days = daysBetweenIso(tradeDate, expiryDate);
  if (days == null || days < 0) return null;
  return days;
}

/** 基差 = 现货指数收盘 − 期货收盘（S − F；与 bp_api/cffex.py 同口径）。正=贴水，负=升水。 */
export function computeBasis(
  spotClose: number | null | undefined,
  futuresClose: number | null | undefined,
): number | null {
  if (!isPositiveNumber(spotClose) || !isPositiveNumber(futuresClose)) return null;
  return spotClose - futuresClose;
}

export function computePremiumPct(
  futuresClose: number | null | undefined,
  spotClose: number | null | undefined,
): number | null {
  if (!isPositiveNumber(futuresClose) || !isPositiveNumber(spotClose)) return null;
  return (futuresClose / spotClose - 1) * 100;
}

/** 简单年化 ACT365；未知/已到期/到期日当天返回 null。 */
export function computeAnnualizedPct(
  premiumPct: number | null | undefined,
  daysToExpiry: number | null | undefined,
): number | null {
  if (!isFiniteNumber(premiumPct) || daysToExpiry == null || daysToExpiry <= 0) return null;
  return (premiumPct * 365) / daysToExpiry;
}

export function computeRollCost(
  nearClose: number | null | undefined,
  farClose: number | null | undefined,
  spotClose?: number | null,
): RollCostCalc {
  if (!isPositiveNumber(nearClose) || !isPositiveNumber(farClose)) {
    return {
      longCostPoints: null,
      longCostPct: null,
      shortCostPoints: null,
      shortCostPct: null,
    };
  }
  const delta = farClose - nearClose;
  const longCostPoints = delta;
  const shortCostPoints = -delta;
  let longCostPct: number | null = null;
  let shortCostPct: number | null = null;
  if (isPositiveNumber(spotClose)) {
    longCostPct = (delta / spotClose) * 100;
    shortCostPct = -longCostPct;
  }
  return { longCostPoints, longCostPct, shortCostPoints, shortCostPct };
}

export function sortContractsByMaturity<T extends { symbol: string }>(rows: readonly T[]): T[] {
  return [...rows].sort((a, b) => {
    const pa = parseContractSymbol(a.symbol);
    const pb = parseContractSymbol(b.symbol);
    if (!pa && !pb) return a.symbol.localeCompare(b.symbol);
    if (!pa) return 1;
    if (!pb) return -1;
    return pa.year - pb.year || pa.month - pb.month || a.symbol.localeCompare(b.symbol);
  });
}

/**
 * 从当日实际挂牌合约中按到期顺序取最多 4 个，并映射为当月/次月/当季/次季。
 * 缺失的合约不会伪造；无法归入季月槽位时标记为“其他”。
 */
export function selectFourContracts<T extends { symbol: string }>(
  rows: readonly T[],
): Array<T & { slot: ContractSlot; maturityOrder: number }> {
  const sorted = sortContractsByMaturity(rows).slice(0, 4);
  const used = new Set<string>();
  const slots = new Map<string, ContractSlot>();

  const first = sorted[0];
  if (first) {
    slots.set(first.symbol, "当月");
    used.add(first.symbol);
  }

  const second = sorted.find((row) => !used.has(row.symbol));
  if (second) {
    slots.set(second.symbol, "次月");
    used.add(second.symbol);
  }

  const quarterly = sorted.filter((row) => parseContractSymbol(row.symbol)?.isQuarterly === true);
  const q1 = quarterly.find((row) => !used.has(row.symbol));
  if (q1) {
    slots.set(q1.symbol, "当季");
    used.add(q1.symbol);
  }
  const q2 = quarterly.find((row) => !used.has(row.symbol));
  if (q2) {
    slots.set(q2.symbol, "次季");
    used.add(q2.symbol);
  }

  return sorted.map((row, index) => ({
    ...row,
    slot: slots.get(row.symbol) ?? "其他",
    maturityOrder: index,
  }));
}

const INDEX_SOURCE_PRIORITY: Record<string, number> = {
  csindex_perf: 0,
  cn_index_sina: 1,
};

/**
 * 每个 (trade_date, symbol) 只保留一个权威来源：
 * csindex_perf 优先于 cn_index_sina；排除 cn_index_xueqiu 等未授权来源。
 */
export function selectAuthoritativeIndexRows(rows: readonly IndexDailyRow[]): IndexDailyRow[] {
  const chosen = new Map<string, IndexDailyRow>();
  for (const row of rows) {
    if (!(ALLOWED_INDEX_SOURCES as readonly string[]).includes(row.source)) continue;
    if (!isPositiveNumber(row.close)) continue;
    const key = `${row.symbol}|${row.tradeDate}`;
    const previous = chosen.get(key);
    const priority = INDEX_SOURCE_PRIORITY[row.source] ?? 99;
    const previousPriority = previous ? INDEX_SOURCE_PRIORITY[previous.source] ?? 99 : 100;
    if (!previous || priority < previousPriority) {
      chosen.set(key, row);
    }
  }
  return Array.from(chosen.values()).sort(
    (a, b) => a.tradeDate.localeCompare(b.tradeDate) || a.symbol.localeCompare(b.symbol),
  );
}

function percentileSorted(sorted: readonly number[], p: number): number | null {
  if (sorted.length === 0) return null;
  const index = (sorted.length - 1) * p;
  const lower = Math.floor(index);
  const upper = Math.ceil(index);
  const a = sorted[lower] ?? sorted[0];
  const b = sorted[upper] ?? a;
  if (a == null || b == null) return null;
  if (lower === upper) return a;
  return a + (b - a) * (index - lower);
}

function emptyStatBlock(): StatBlock {
  return {
    count: 0,
    latest: null,
    latestPercentile: null,
    min: null,
    max: null,
    p10: null,
    p30: null,
    p50: null,
    p70: null,
    p90: null,
    mean: null,
    std: null,
    positiveCount: 0,
    negativeCount: 0,
  };
}

/** 带符号原始值的描述统计；不取绝对值。 */
export function computeStats(input: readonly (number | null | undefined)[]): StatBlock {
  const finite = input.filter((value): value is number => isFiniteNumber(value));
  if (finite.length === 0) return emptyStatBlock();

  const latest = finite[finite.length - 1] ?? null;
  const sorted = [...finite].sort((a, b) => a - b);
  const count = sorted.length;
  const sum = sorted.reduce((acc, value) => acc + value, 0);
  const mean = sum / count;
  const variance = sorted.reduce((acc, value) => acc + (value - mean) ** 2, 0) / count;
  const std = Math.sqrt(variance);
  const latestPercentile =
    latest == null ? null : (finite.filter((value) => value <= latest).length / count) * 100;

  return {
    count,
    latest,
    latestPercentile,
    min: sorted[0] ?? null,
    max: sorted[count - 1] ?? null,
    p10: percentileSorted(sorted, 0.1),
    p30: percentileSorted(sorted, 0.3),
    p50: percentileSorted(sorted, 0.5),
    p70: percentileSorted(sorted, 0.7),
    p90: percentileSorted(sorted, 0.9),
    mean,
    std,
    positiveCount: sorted.filter((value) => value > 0).length,
    negativeCount: sorted.filter((value) => value < 0).length,
  };
}

function emptyMeasureStats(): MeasureStats {
  return {
    basis: emptyStatBlock(),
    premium: emptyStatBlock(),
    ann: emptyStatBlock(),
    rollLong: emptyStatBlock(),
  };
}

function emptyVarietyHistory(variety: Variety): VarietyHistory {
  return {
    variety,
    ranges: {
      "1Y": { key: "1Y", granularity: "daily", points: [] },
      "3Y": { key: "3Y", granularity: "weekly", points: [] },
      "5Y": { key: "5Y", granularity: "monthly", points: [] },
    },
    stats: {
      "1Y": emptyMeasureStats(),
      "3Y": emptyMeasureStats(),
      "5Y": emptyMeasureStats(),
    },
  };
}

export function measureValue(point: SeriesPoint, measure: MeasureKey): number | null {
  switch (measure) {
    case "basis":
      return point.basis;
    case "premium":
      return point.premium;
    case "ann":
      return point.ann;
    case "rollLong":
      return point.rollLongPct;
  }
}

function weekBucketKey(iso: string): string {
  const parts = isoDateParts(iso);
  if (!parts) return iso;
  const date = new Date(Date.UTC(parts.year, parts.month - 1, parts.day));
  const dow = date.getUTCDay(); // 0=Sun
  const offset = (dow + 6) % 7; // Mon=0
  return addDaysIso(iso, -offset);
}

/** 长区间降采样：每个桶取最后一个有效观测，不插值。 */
export function downsampleSeries(
  points: readonly SeriesPoint[],
  granularity: SeriesGranularity,
): SeriesPoint[] {
  if (granularity === "daily") return [...points];
  const buckets = new Map<string, SeriesPoint>();
  for (const point of points) {
    const key = granularity === "monthly" ? point.date.slice(0, 7) : weekBucketKey(point.date);
    buckets.set(key, point);
  }
  return Array.from(buckets.values()).sort((a, b) => a.date.localeCompare(b.date));
}

function pickDominantSymbol(rows: readonly ContractDailyRow[]): string | null {
  const candidates = rows.filter((row) => row.openInterest != null || row.volume != null);
  if (candidates.length === 0) return null;
  const sorted = [...candidates].sort((a, b) => {
    const oiDiff = (b.openInterest ?? -1) - (a.openInterest ?? -1);
    if (oiDiff !== 0) return oiDiff;
    return (b.volume ?? -1) - (a.volume ?? -1);
  });
  return sorted[0]?.symbol ?? null;
}

function buildRollCostRows(
  contracts: readonly ContractSnapshot[],
  spotClose: number | null,
): RollCostRow[] {
  const rows: RollCostRow[] = [];
  for (let index = 0; index < contracts.length - 1; index += 1) {
    const near = contracts[index];
    const far = contracts[index + 1];
    if (!near || !far) continue;
    const calc = computeRollCost(near.close, far.close, spotClose);
    rows.push({
      fromSlot: near.slot,
      toSlot: far.slot,
      fromSymbol: near.symbol,
      toSymbol: far.symbol,
      fromClose: near.close,
      toClose: far.close,
      ...calc,
    });
  }
  return rows;
}

export function buildVarietySnapshot(params: {
  variety: Variety;
  tradeDate: string | null;
  indexClose: number | null;
  indexSource: string | null;
  rows: readonly ContractDailyRow[];
  calendar: OfficialCalendar;
}): VarietySnapshot {
  const dateRows = params.tradeDate
    ? params.rows.filter(
        (row) => row.variety === params.variety && row.tradeDate === params.tradeDate,
      )
    : [];
  const selected = selectFourContracts(dateRows);
  const dominantSymbol = pickDominantSymbol(selected);

  const contracts: ContractSnapshot[] = selected.map((row) => {
    const expiryDate = resolveExpiryDate(row.symbol, params.calendar);
    const daysToExpiry =
      expiryDate && params.tradeDate ? computeDaysToExpiry(params.tradeDate, expiryDate) : null;
    const basis = computeBasis(params.indexClose, row.close);
    const premiumPct = computePremiumPct(row.close, params.indexClose);
    const annPremiumPct = computeAnnualizedPct(premiumPct, daysToExpiry);
    return {
      symbol: row.symbol,
      variety: row.variety,
      slot: row.slot,
      maturityOrder: row.maturityOrder,
      open: row.open,
      high: row.high,
      low: row.low,
      close: row.close,
      settle: row.settle,
      volume: row.volume,
      openInterest: row.openInterest,
      preSettle: row.preSettle,
      turnover: row.turnover,
      expiryDate,
      daysToExpiry,
      basis,
      premiumPct,
      annPremiumPct,
      isDominant: row.symbol === dominantSymbol,
    };
  });

  const rolls = buildRollCostRows(contracts, params.indexClose);
  const hasContracts = contracts.length > 0;
  return {
    variety: params.variety,
    name: VARIETY_NAMES[params.variety],
    indexSymbol: INDEX_SYMBOL_BY_VARIETY[params.variety],
    tradeDate: params.tradeDate,
    futuresDate: hasContracts ? params.tradeDate : null,
    indexDate: params.tradeDate && params.indexClose != null ? params.tradeDate : null,
    indexClose: params.indexClose,
    indexSource: params.indexClose != null ? params.indexSource : null,
    contracts,
    rolls,
  };
}

function buildRollingPoint(
  date: string,
  rows: readonly ContractDailyRow[],
  indexRow: IndexDailyRow,
  calendar: OfficialCalendar,
): SeriesPoint | null {
  const selected = selectFourContracts(rows);
  const near = selected[0];
  if (!near) return null;
  const far = selected[1] ?? null;
  const spot = indexRow.close;

  const basis = computeBasis(spot, near.close);
  const premium = computePremiumPct(near.close, spot);
  const expiryDate = resolveExpiryDate(near.symbol, calendar);
  const daysToExpiry = expiryDate ? computeDaysToExpiry(date, expiryDate) : null;
  const ann = computeAnnualizedPct(premium, daysToExpiry);
  const roll = far ? computeRollCost(near.close, far.close, spot) : null;

  return {
    date,
    basis,
    premium,
    ann,
    rollLongPct: roll?.longCostPct ?? null,
    rollLongPoints: roll?.longCostPoints ?? null,
    indexClose: spot,
    nearSymbol: near.symbol,
    farSymbol: far?.symbol ?? null,
  };
}

export function buildCffexAnalytics(input: {
  futures: readonly ContractDailyRow[];
  indices: readonly IndexDailyRow[];
  calendar: OfficialCalendar;
}): CffexDashboardData {
  const authoritativeIndices = selectAuthoritativeIndexRows(input.indices);
  const indexBySymbol = new Map<string, Map<string, IndexDailyRow>>();
  for (const row of authoritativeIndices) {
    let byDate = indexBySymbol.get(row.symbol);
    if (!byDate) {
      byDate = new Map<string, IndexDailyRow>();
      indexBySymbol.set(row.symbol, byDate);
    }
    byDate.set(row.tradeDate, row);
  }

  const futuresByVariety = new Map<Variety, Map<string, ContractDailyRow[]>>();
  let futuresLatestDate: string | null = null;
  for (const row of input.futures) {
    if (!VARIETIES.includes(row.variety)) continue;
    if (!isPositiveNumber(row.close)) continue;
    if (!isoDateParts(row.tradeDate)) continue;

    let byDate = futuresByVariety.get(row.variety);
    if (!byDate) {
      byDate = new Map<string, ContractDailyRow[]>();
      futuresByVariety.set(row.variety, byDate);
    }
    const list = byDate.get(row.tradeDate) ?? [];
    list.push(row);
    byDate.set(row.tradeDate, list);

    if (futuresLatestDate == null || row.tradeDate > futuresLatestDate) {
      futuresLatestDate = row.tradeDate;
    }
  }

  let indexLatestDate: string | null = null;
  for (const row of authoritativeIndices) {
    if (indexLatestDate == null || row.tradeDate > indexLatestDate) {
      indexLatestDate = row.tradeDate;
    }
  }

  const history: Record<Variety, VarietyHistory> = {
    IF: emptyVarietyHistory("IF"),
    IH: emptyVarietyHistory("IH"),
    IC: emptyVarietyHistory("IC"),
    IM: emptyVarietyHistory("IM"),
  };
  const snapshots: VarietySnapshot[] = [];

  for (const variety of VARIETIES) {
    const byDate = futuresByVariety.get(variety) ?? new Map<string, ContractDailyRow[]>();
    const indexByDate =
      indexBySymbol.get(INDEX_SYMBOL_BY_VARIETY[variety]) ?? new Map<string, IndexDailyRow>();

    const futureDates = Array.from(byDate.keys()).sort();
    const alignedDates = futureDates.filter((date) => indexByDate.has(date));
    const latestAligned = alignedDates.length > 0 ? alignedDates[alignedDates.length - 1] ?? null : null;
    const latestFuture = futureDates.length > 0 ? futureDates[futureDates.length - 1] ?? null : null;
    const snapshotDate = latestAligned ?? latestFuture;
    const snapshotIndex = snapshotDate ? indexByDate.get(snapshotDate) ?? null : null;
    const snapshotRows = snapshotDate ? byDate.get(snapshotDate) ?? [] : [];

    snapshots.push(
      buildVarietySnapshot({
        variety,
        tradeDate: snapshotDate,
        indexClose: snapshotIndex?.close ?? null,
        indexSource: snapshotIndex?.source ?? null,
        rows: snapshotRows,
        calendar: input.calendar,
      }),
    );

    const dailyPoints: SeriesPoint[] = [];
    for (const date of alignedDates) {
      const rows = byDate.get(date);
      const indexRow = indexByDate.get(date);
      if (!rows || rows.length === 0 || !indexRow) continue;
      const point = buildRollingPoint(date, rows, indexRow, input.calendar);
      if (point) dailyPoints.push(point);
    }

    const latestPointDate =
      dailyPoints.length > 0
        ? dailyPoints[dailyPoints.length - 1]?.date ?? null
        : latestAligned ?? latestFuture;

    const ranges: Record<RangeKey, RangeSeries> = {
      "1Y": { key: "1Y", granularity: "daily", points: [] },
      "3Y": { key: "3Y", granularity: "weekly", points: [] },
      "5Y": { key: "5Y", granularity: "monthly", points: [] },
    };
    const stats: Record<RangeKey, MeasureStats> = {
      "1Y": emptyMeasureStats(),
      "3Y": emptyMeasureStats(),
      "5Y": emptyMeasureStats(),
    };

    if (latestPointDate && dailyPoints.length > 0) {
      for (const rangeKey of RANGE_KEYS) {
        const startDate = addDaysIso(latestPointDate, -RANGE_DAYS[rangeKey]);
        const inRange = dailyPoints.filter(
          (point) => point.date >= startDate && point.date <= latestPointDate,
        );
        const granularity = RANGE_GRANULARITY[rangeKey];
        ranges[rangeKey] = {
          key: rangeKey,
          granularity,
          points: downsampleSeries(inRange, granularity),
        };
        stats[rangeKey] = {
          basis: computeStats(inRange.map((point) => point.basis)),
          premium: computeStats(inRange.map((point) => point.premium)),
          ann: computeStats(inRange.map((point) => point.ann)),
          rollLong: computeStats(inRange.map((point) => point.rollLongPct)),
        };
      }
    }

    history[variety] = { variety, ranges, stats };
  }

  let asOf: string | null = null;
  for (const snapshot of snapshots) {
    if (snapshot.tradeDate && (asOf == null || snapshot.tradeDate > asOf)) {
      asOf = snapshot.tradeDate;
    }
  }

  const indexSources = Array.from(new Set(authoritativeIndices.map((row) => row.source))).sort();

  return {
    asOf,
    futuresLatestDate,
    indexLatestDate,
    calendarAvailable:
      input.calendar.minDate != null &&
      input.calendar.maxDate != null &&
      input.calendar.sessions.size > 0,
    calendarCoverage: {
      minDate: input.calendar.minDate,
      maxDate: input.calendar.maxDate,
    },
    sources: {
      futuresDataset: "cffex_futures",
      futuresSource: "cffex",
      indexDataset: "index_quote",
      indexSources,
    },
    snapshots,
    history,
  };
}
