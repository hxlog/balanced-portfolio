/**
 * 宏观看板纯函数：口径、日期守卫、期限结构快照、历史区间与单位换算。
 * 无 IO，可在服务端与客户端共用。
 */

export const MACRO_TENORS = [
  { key: "3m", label: "3M", years: 0.25 },
  { key: "1y", label: "1Y", years: 1 },
  { key: "2y", label: "2Y", years: 2 },
  { key: "3y", label: "3Y", years: 3 },
  { key: "5y", label: "5Y", years: 5 },
  { key: "7y", label: "7Y", years: 7 },
  { key: "10y", label: "10Y", years: 10 },
  { key: "30y", label: "30Y", years: 30 },
] as const;

export type MacroTenorKey = (typeof MACRO_TENORS)[number]["key"];
export type CurveCountry = "cn" | "us";
export type CurveRefKey = "current" | "m1" | "y1";
export type MacroRange = "3m" | "1y" | "3y";
export type MacroFrequency = "daily" | "weekly" | "monthly" | "derived";
export type HistoryBucket = "daily" | "weekly" | "monthly";
export type AxisGroup = "percent" | "bp" | "usd";
export type DisplayUnit = "%" | "bp" | "USD millions";

export const CN_CURVE_CODES = [
  "cn_3m_yield",
  "cn_1y_yield",
  "cn_2y_yield",
  "cn_3y_yield",
  "cn_5y_yield",
  "cn_7y_yield",
  "cn_10y_yield",
  "cn_30y_yield",
] as const;

export const US_CURVE_CODES = [
  "us_3m_yield",
  "us_1y_yield",
  "us_2y_yield",
  "us_3y_yield",
  "us_5y_yield",
  "us_7y_yield",
  "us_10y_yield",
  "us_30y_yield",
] as const;

export const CURVE_YIELD_CODES: readonly string[] = [
  ...CN_CURVE_CODES,
  ...US_CURVE_CODES,
];

export const CORE_DAILY_HISTORY_CODES: readonly string[] = [
  "cn_10y_yield",
  "us_10y_yield",
  "cn_10y_2y_spread",
  "us_10y_2y_spread",
  "cn_us_10y_spread",
  "us_10y_real_yield",
  "us_10y_breakeven",
  "cn_aaa_3y_spread_bp",
  "sofr",
];

export const WEEKLY_HISTORY_CODES: readonly string[] = [
  ...CORE_DAILY_HISTORY_CODES,
  "walcl",
  "wdtgal",
  "wrbwfrbl",
];

export const MONTHLY_HISTORY_CODES: readonly string[] = ["gz_spread", "ebp"];

export interface MacroSeriesMeta {
  code: string;
  label: string;
  source: string;
  unit: string;
  frequency: MacroFrequency;
  derived?: boolean;
  dependencies?: readonly string[];
}

type CurveLookupEntry = { country: CurveCountry; tenor: MacroTenorKey };

const CURVE_LOOKUP: Record<string, CurveLookupEntry> = {};
const ALL_META: MacroSeriesMeta[] = [];

for (let i = 0; i < MACRO_TENORS.length; i += 1) {
  const tenor = MACRO_TENORS[i];
  const cnCode = CN_CURVE_CODES[i];
  const usCode = US_CURVE_CODES[i];
  if (!tenor || !cnCode || !usCode) continue;
  CURVE_LOOKUP[cnCode] = { country: "cn", tenor: tenor.key };
  CURVE_LOOKUP[usCode] = { country: "us", tenor: tenor.key };
  ALL_META.push({
    code: cnCode,
    label: `中国 ${tenor.label} 国债收益率`,
    source: tenor.key === "2y" ? "cn2" : "cn",
    unit: "%",
    frequency: "daily",
  });
  ALL_META.push({
    code: usCode,
    label: `美国 ${tenor.label} 国债收益率`,
    source: "treasury",
    unit: "%",
    frequency: "daily",
  });
}

ALL_META.push(
  {
    code: "us_10y_real_yield",
    label: "美国 10Y 实际收益率",
    source: "real",
    unit: "%",
    frequency: "daily",
  },
  {
    code: "cn_10y_2y_spread",
    label: "中国 10Y−2Y 利差",
    source: "derived",
    unit: "pp",
    frequency: "derived",
    derived: true,
    dependencies: ["cn", "cn2"],
  },
  {
    code: "us_10y_2y_spread",
    label: "美国 10Y−2Y 利差",
    source: "derived",
    unit: "pp",
    frequency: "derived",
    derived: true,
    dependencies: ["treasury"],
  },
  {
    code: "cn_us_10y_spread",
    label: "中美 10Y 利差",
    source: "derived",
    unit: "pp",
    frequency: "derived",
    derived: true,
    dependencies: ["cn", "treasury"],
  },
  {
    code: "us_10y_breakeven",
    label: "美国 10Y 盈亏平衡通胀",
    source: "derived",
    unit: "pp",
    frequency: "derived",
    derived: true,
    dependencies: ["treasury", "real"],
  },
  {
    code: "cn_aaa_3y_spread_bp",
    label: "中国 AAA 3Y 信用利差",
    source: "derived",
    unit: "bp",
    frequency: "derived",
    derived: true,
    dependencies: ["cn"],
  },
  {
    code: "gz_spread",
    label: "GZ 信用利差",
    source: "gz",
    unit: "%",
    frequency: "monthly",
  },
  {
    code: "ebp",
    label: "超额债券溢价 EBP",
    source: "gz",
    unit: "%",
    frequency: "monthly",
  },
  {
    code: "sofr",
    label: "SOFR",
    source: "sofr",
    unit: "%",
    frequency: "daily",
  },
  {
    code: "walcl",
    label: "美联储总资产 WALCL",
    source: "liquidity",
    unit: "USD millions",
    frequency: "weekly",
  },
  {
    code: "wdtgal",
    label: "财政部账户余额 WDTGAL",
    source: "liquidity",
    unit: "USD millions",
    frequency: "weekly",
  },
  {
    code: "wrbwfrbl",
    label: "银行准备金 WRBWFRBL",
    source: "liquidity",
    unit: "USD millions",
    frequency: "weekly",
  },
);

export const SERIES_META_LIST: readonly MacroSeriesMeta[] = ALL_META;

export const SERIES_META: Record<string, MacroSeriesMeta> = Object.fromEntries(
  ALL_META.map((meta) => [meta.code, meta]),
) as Record<string, MacroSeriesMeta>;

export interface DisplaySpec {
  unit: DisplayUnit;
  factor: number;
  decimals: number;
  axisGroup: AxisGroup;
}

const DISPLAY_SPECS: Record<string, DisplaySpec> = {};

for (const meta of SERIES_META_LIST) {
  if (meta.unit === "pp") {
    DISPLAY_SPECS[meta.code] = {
      unit: "bp",
      factor: 100,
      decimals: 1,
      axisGroup: "bp",
    };
  } else if (meta.unit === "bp") {
    DISPLAY_SPECS[meta.code] = {
      unit: "bp",
      factor: 1,
      decimals: 1,
      axisGroup: "bp",
    };
  } else if (meta.unit === "USD millions") {
    DISPLAY_SPECS[meta.code] = {
      unit: "USD millions",
      factor: 1,
      decimals: 0,
      axisGroup: "usd",
    };
  } else {
    DISPLAY_SPECS[meta.code] = {
      unit: "%",
      factor: 1,
      decimals: 3,
      axisGroup: "percent",
    };
  }
}

export function getDisplaySpec(code: string): DisplaySpec {
  return (
    DISPLAY_SPECS[code] ?? {
      unit: "%",
      factor: 1,
      decimals: 3,
      axisGroup: "percent",
    }
  );
}

export interface MacroLatestValue {
  date: string;
  value: number;
  unit: string;
  source: string;
}

export interface MacroPoint {
  d: string;
  v: number;
}

export interface MacroSeriesHistory {
  code: string;
  unit: string;
  source: string;
  frequency: MacroFrequency;
  daily?: MacroPoint[];
  weekly?: MacroPoint[];
  monthly?: MacroPoint[];
}

export interface MacroCurvePoint {
  tenor: MacroTenorKey;
  years: number;
  value: number;
}

export interface MacroCurveSnapshot {
  key: CurveRefKey;
  label: string;
  date: string;
  cn: MacroCurvePoint[];
  us: MacroCurvePoint[];
}

export interface MacroCurvesModel {
  snapshots: MacroCurveSnapshot[];
  latestCommonDate: string | null;
  note?: string;
}

export interface MacroDashboardModel {
  ok: boolean;
  notice?: string;
  today: string;
  asOfDate: string | null;
  generatedAt: string;
  latest: Record<string, MacroLatestValue>;
  history: Record<string, MacroSeriesHistory>;
  curves: MacroCurvesModel;
}

export interface MacroObservationInput {
  seriesCode: string;
  tradeDate: string;
  value: unknown;
  unit: string | null;
  source?: string | null;
}

export interface LatestInput {
  seriesCode: string;
  tradeDate: string;
  value: unknown;
  unit: string | null;
  source?: string | null;
}

export interface HistoryBucketRowInput extends MacroObservationInput {
  bucket: HistoryBucket;
}

export function createEmptyMacroModel(input: {
  ok: boolean;
  notice?: string;
  today: string;
  generatedAt: string;
}): MacroDashboardModel {
  return {
    ok: input.ok,
    ...(input.notice ? { notice: input.notice } : {}),
    today: input.today,
    asOfDate: null,
    generatedAt: input.generatedAt,
    latest: {},
    history: {},
    curves: { snapshots: [], latestCommonDate: null },
  };
}

export function utcDateString(date: Date = new Date()): string {
  return date.toISOString().slice(0, 10);
}

export function isIsoDate(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const parsed = new Date(`${value}T00:00:00.000Z`);
  return !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value;
}

export function isUsableTradeDate(dateIso: string, todayIso: string): boolean {
  return isIsoDate(dateIso) && isIsoDate(todayIso) && dateIso <= todayIso;
}

export function toFiniteNumber(value: unknown): number | null {
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (!trimmed) return null;
    const parsed = Number(trimmed);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

function daysInMonth(year: number, month1: number): number {
  if (month1 === 2) {
    const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
    return leap ? 29 : 28;
  }
  return month1 === 4 || month1 === 6 || month1 === 9 || month1 === 11 ? 30 : 31;
}

export function shiftDaysIso(iso: string, days: number): string {
  if (!isIsoDate(iso) || !Number.isInteger(days)) return "";
  const parsed = new Date(`${iso}T00:00:00.000Z`);
  parsed.setUTCDate(parsed.getUTCDate() + days);
  return parsed.toISOString().slice(0, 10);
}

export function shiftMonthsIso(iso: string, months: number): string {
  if (!isIsoDate(iso) || !Number.isInteger(months)) return "";
  const parts = iso.split("-");
  const year = Number(parts[0]);
  const month = Number(parts[1]);
  const day = Number(parts[2]);
  if (!Number.isInteger(year) || !Number.isInteger(month) || !Number.isInteger(day)) {
    return "";
  }
  const totalMonths = year * 12 + (month - 1) + months;
  const nextYear = Math.floor(totalMonths / 12);
  const nextMonthIndex = totalMonths - nextYear * 12;
  const nextMonth = nextMonthIndex + 1;
  const maxDay = daysInMonth(nextYear, nextMonth);
  const nextDay = Math.min(day, maxDay);
  const y = String(nextYear).padStart(4, "0");
  const m = String(nextMonth).padStart(2, "0");
  const d = String(nextDay).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

const RANGE_MONTHS: Record<MacroRange, number> = {
  "3m": 3,
  "1y": 12,
  "3y": 36,
};

function formatGroupedInteger(value: number): string {
  const rounded = Math.round(value);
  const sign = rounded < 0 ? "-" : "";
  const digits = Math.abs(rounded).toString();
  return sign + digits.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

export function formatDisplayValue(spec: DisplaySpec, displayValue: number): string {
  if (!Number.isFinite(displayValue)) return "—";
  if (spec.unit === "%") return `${displayValue.toFixed(spec.decimals)}%`;
  if (spec.unit === "bp") return `${displayValue.toFixed(spec.decimals)} bp`;
  return `${formatGroupedInteger(displayValue)} 百万美元`;
}

export function formatAxisTick(group: AxisGroup, value: number): string {
  if (!Number.isFinite(value)) return "";
  if (group === "usd") return formatGroupedInteger(value);
  if (group === "bp") return value.toFixed(0);
  return value.toFixed(2);
}

export function buildLatestMap(
  rows: readonly LatestInput[],
  allowedCodes: readonly string[],
  today: string,
): Record<string, MacroLatestValue> {
  const allowed = new Set(allowedCodes);
  const result: Record<string, MacroLatestValue> = {};

  for (const row of rows) {
    if (!allowed.has(row.seriesCode)) continue;
    const meta = SERIES_META[row.seriesCode];
    if (!meta) continue;
    if (row.unit !== meta.unit) continue;
    if (!isUsableTradeDate(row.tradeDate, today)) continue;
    const value = toFiniteNumber(row.value);
    if (value === null) continue;

    const prev = result[row.seriesCode];
    if (!prev || row.tradeDate > prev.date) {
      result[row.seriesCode] = {
        date: row.tradeDate,
        value,
        unit: meta.unit,
        source: row.source && row.source.length > 0 ? row.source : meta.source,
      };
    }
  }

  return result;
}

export function buildHistorySeries(
  rows: readonly HistoryBucketRowInput[],
  allowedCodes: readonly string[],
  today: string,
): Record<string, MacroSeriesHistory> {
  const allowed = new Set(allowedCodes);
  const maps = new Map<
    string,
    { daily: Map<string, number>; weekly: Map<string, number>; monthly: Map<string, number> }
  >();

  for (const row of rows) {
    if (!allowed.has(row.seriesCode)) continue;
    if (row.bucket !== "daily" && row.bucket !== "weekly" && row.bucket !== "monthly") continue;
    const meta = SERIES_META[row.seriesCode];
    if (!meta) continue;
    if (row.unit !== meta.unit) continue;
    if (!isUsableTradeDate(row.tradeDate, today)) continue;
    const value = toFiniteNumber(row.value);
    if (value === null) continue;

    let entry = maps.get(row.seriesCode);
    if (!entry) {
      entry = { daily: new Map(), weekly: new Map(), monthly: new Map() };
      maps.set(row.seriesCode, entry);
    }
    entry[row.bucket].set(row.tradeDate, value);
  }

  const result: Record<string, MacroSeriesHistory> = {};
  for (const [code, buckets] of maps) {
    const meta = SERIES_META[code];
    if (!meta) continue;
    const toPoints = (map: Map<string, number>): MacroPoint[] =>
      Array.from(map.entries())
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([d, v]) => ({ d, v }));

    const daily = toPoints(buckets.daily);
    const weekly = toPoints(buckets.weekly);
    const monthly = toPoints(buckets.monthly);
    if (daily.length === 0 && weekly.length === 0 && monthly.length === 0) continue;

    const item: MacroSeriesHistory = {
      code,
      unit: meta.unit,
      source: meta.source,
      frequency: meta.frequency,
    };
    if (daily.length > 0) item.daily = daily;
    if (weekly.length > 0) item.weekly = weekly;
    if (monthly.length > 0) item.monthly = monthly;
    result[code] = item;
  }

  return result;
}

export function pickSeriesPointsForRange(
  series: MacroSeriesHistory | undefined,
  range: MacroRange,
  asOfDate: string | null,
  today: string,
): MacroPoint[] {
  if (!series || !isIsoDate(today)) return [];
  const end =
    asOfDate && isUsableTradeDate(asOfDate, today) ? asOfDate : today;
  const start = shiftMonthsIso(end, -RANGE_MONTHS[range]);
  if (!start) return [];

  const source =
    range === "3y"
      ? series.weekly && series.weekly.length > 0
        ? series.weekly
        : series.monthly && series.monthly.length > 0
          ? series.monthly
          : series.daily
      : series.daily && series.daily.length > 0
        ? series.daily
        : series.weekly && series.weekly.length > 0
          ? series.weekly
          : series.monthly;

  if (!source) return [];
  return source.filter(
    (point) =>
      isUsableTradeDate(point.d, today) &&
      point.d <= end &&
      point.d >= start &&
      Number.isFinite(point.v),
  );
}

export function alignSeriesByDate(
  series: readonly { key: string; points: readonly MacroPoint[] }[],
  today?: string,
): { dates: string[]; valuesByKey: Record<string, Record<string, number>> } {
  const dates = new Set<string>();
  const valuesByKey: Record<string, Record<string, number>> = {};

  for (const entry of series) {
    const values: Record<string, number> = {};
    for (const point of entry.points) {
      if (!isIsoDate(point.d) || !Number.isFinite(point.v)) continue;
      if (today !== undefined && !isUsableTradeDate(point.d, today)) continue;
      values[point.d] = point.v;
      dates.add(point.d);
    }
    valuesByKey[entry.key] = values;
  }

  return { dates: Array.from(dates).sort(), valuesByKey };
}

export function latestPointOnOrBefore(
  points: readonly MacroPoint[],
  date: string,
): MacroPoint | null {
  if (!isIsoDate(date)) return null;
  let lo = 0;
  let hi = points.length - 1;
  let answer: MacroPoint | null = null;

  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const point = points[mid];
    if (!point) break;
    if (point.d <= date) {
      answer = point;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  return answer;
}

export function latestDisplayValue(
  latest: Record<string, MacroLatestValue>,
  code: string,
  today: string,
): { text: string; date: string; value: number; spec: DisplaySpec } | null {
  const meta = SERIES_META[code];
  const item = latest[code];
  if (!meta || !item) return null;
  if (item.unit !== meta.unit) return null;
  if (!isUsableTradeDate(item.date, today)) return null;
  const raw = toFiniteNumber(item.value);
  if (raw === null) return null;
  const spec = getDisplaySpec(code);
  const value = raw * spec.factor;
  return {
    text: formatDisplayValue(spec, value),
    date: item.date,
    value,
    spec,
  };
}

export function computeCurveSnapshots(
  rows: readonly MacroObservationInput[],
  today: string,
): MacroCurvesModel {
  if (!isIsoDate(today)) {
    return {
      snapshots: [],
      latestCommonDate: null,
      note: "日期参数无效",
    };
  }

  const byDate = new Map<
    string,
    { cn: Map<MacroTenorKey, number>; us: Map<MacroTenorKey, number> }
  >();

  for (const row of rows) {
    if (!isUsableTradeDate(row.tradeDate, today)) continue;
    const lookup = CURVE_LOOKUP[row.seriesCode];
    if (!lookup) continue;
    const meta = SERIES_META[row.seriesCode];
    if (!meta || row.unit !== meta.unit) continue;
    const value = toFiniteNumber(row.value);
    if (value === null) continue;

    let bucket = byDate.get(row.tradeDate);
    if (!bucket) {
      bucket = { cn: new Map(), us: new Map() };
      byDate.set(row.tradeDate, bucket);
    }
    bucket[lookup.country].set(lookup.tenor, value);
  }

  const completeDates: string[] = [];
  for (const [date, bucket] of byDate) {
    const complete = MACRO_TENORS.every(
      (tenor) => bucket.cn.has(tenor.key) && bucket.us.has(tenor.key),
    );
    if (complete) completeDates.push(date);
  }
  completeDates.sort();

  if (completeDates.length === 0) {
    return {
      snapshots: [],
      latestCommonDate: null,
      note: "当前授权范围内无中美 8 个期限齐全的共同交易日",
    };
  }

  const latest = completeDates[completeDates.length - 1]!;
  const findOnOrBefore = (target: string): string | null => {
    let found: string | null = null;
    for (const date of completeDates) {
      if (date <= target) found = date;
      else break;
    }
    return found;
  };
  const toPoints = (map: Map<MacroTenorKey, number>): MacroCurvePoint[] =>
    MACRO_TENORS.map((tenor) => ({
      tenor: tenor.key,
      years: tenor.years,
      value: map.get(tenor.key) ?? Number.NaN,
    }));

  const defs: { key: CurveRefKey; label: string; target: string }[] = [
    { key: "current", label: "当前", target: latest },
    { key: "m1", label: "1个月前", target: shiftMonthsIso(latest, -1) },
    { key: "y1", label: "1年前", target: shiftMonthsIso(latest, -12) },
  ];

  const snapshots: MacroCurveSnapshot[] = [];
  for (const def of defs) {
    const date = findOnOrBefore(def.target);
    if (!date) continue;
    const bucket = byDate.get(date);
    if (!bucket) continue;
    snapshots.push({
      key: def.key,
      label: def.label,
      date,
      cn: toPoints(bucket.cn),
      us: toPoints(bucket.us),
    });
  }

  return { snapshots, latestCommonDate: latest };
}
