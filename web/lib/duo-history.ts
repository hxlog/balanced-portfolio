/**
 * Binance BTCUSDT/ETHUSDT 日频历史服务端数据层。
 * 仅从 public.bp_binance_day 读取 complete=true 的完整 UTC 日；
 * 公开可见性由 bp_source_policy(dataset='binance_duo', source='binance_vision', allow_web=true, reviewed_at not null) 守卫。
 */
import { cache } from "react";
import { sql } from "drizzle-orm";
import { db } from "@/lib/db";
import {
  addUtcDays,
  combineDuoDays,
  computeCoverage,
  metricValue,
  utcDatesBetween,
  type DuoCoin,
  type DuoCoverage,
  type DuoDay,
  type DuoTotalDay,
} from "@/lib/duo-factor";

export type DuoRangeKey = "1m" | "3m" | "1y" | "3y";
export type DuoHistoryStatus = "ok" | "policy_denied" | "empty";

const POLICY_DATASET = "binance_duo" as const;
const POLICY_SOURCE = "binance_vision" as const;
const MAX_YEARS = 3;
const DEFAULT_YEARS = 1;
const ROW_LIMIT = 2500;
const AVAILABLE_RANGES: readonly DuoRangeKey[] = ["1m", "3m", "1y", "3y"];

export interface DuoVisibility {
  dataset: "binance_duo";
  policySource: "binance_vision";
  allowWeb: boolean;
  reviewed: boolean;
  allowed: boolean;
}

export interface DuoHistoryRangeMeta {
  availableRanges: readonly DuoRangeKey[];
  defaultRange: "1y";
  maxRange: "3y";
  maxYears: 3;
  defaultYears: 1;
  from: string | null;
  to: string | null;
}

export interface DuoHistoryQueryMeta {
  table: "public.bp_binance_day";
  completeOnly: true;
  maxYears: 3;
  defaultYears: 1;
  rowLimit: 2500;
  policyDataset: "binance_duo";
  policySource: "binance_vision";
}

export interface DuoHistoryCoverage {
  from: string | null;
  to: string | null;
  BTCUSDT: DuoCoverage;
  ETHUSDT: DuoCoverage;
  DUO_USDT: DuoCoverage;
}

export interface DuoLatestCoin {
  date: string;
  metricsAt: string | null;
  close: number | null;
  priceChange24hPct: number | null;
  oiUsdt: number | null;
  oiUsdtChange24hPct: number | null;
  oiUnits: number | null;
  oiUnitsChange24hPct: number | null;
  topAccounts: number | null;
  topPositions: number | null;
  globalAccounts: number | null;
  takerRatio: number | null;
  fundingRatePct: number | null;
  source: string;
  metricsSource: string | null;
  klinesSource: string | null;
  fundingSource: string | null;
}

export interface DuoLatestTotal {
  date: string;
  oiUsdt: number | null;
  oiUsdtChange24hPct: number | null;
  quoteVolumeUsdt: number | null;
  takerBuyQuoteUsdt: number | null;
}

export interface DuoLatest {
  date: string | null;
  metricsAt: string | null;
  coins: Record<DuoCoin, DuoLatestCoin | null>;
  total: DuoLatestTotal | null;
}

export interface DuoSourceLabels {
  source: string;
  metricsSource: string | null;
  klinesSource: string | null;
  fundingSource: string | null;
}

export interface DuoSourceSummary {
  policySource: "binance_vision";
  actual: {
    source: string[];
    metricsSource: string[];
    klinesSource: string[];
    fundingSource: string[];
  };
  latestByCoin: Record<DuoCoin, DuoSourceLabels | null>;
}

export interface DuoHistory {
  status: DuoHistoryStatus;
  generatedAt: string;
  visibility: DuoVisibility;
  range: DuoHistoryRangeMeta;
  query: DuoHistoryQueryMeta;
  days: DuoDay[];
  totals: DuoTotalDay[];
  coverage: DuoHistoryCoverage;
  latest: DuoLatest;
  sources: DuoSourceSummary;
}

type PolicyQueryRow = {
  allow_web: boolean | null;
  reviewed_at: Date | string | null;
};

type DuoDayQueryRow = {
  symbol: string;
  trade_date: string | Date | null;
  close: string | number | null;
  quote_volume_usdt: string | number | null;
  taker_buy_quote_usdt: string | number | null;
  taker_ratio: string | number | null;
  oi_units: string | number | null;
  oi_usdt: string | number | null;
  global_accounts: string | number | null;
  top_accounts: string | number | null;
  top_positions: string | number | null;
  funding_rate: string | number | null;
  metrics_at: Date | string | null;
  samples: string | number | null;
  expected_samples: string | number | null;
  gap_count: string | number | null;
  complete: boolean | null;
  source: string;
  metrics_source: string | null;
  klines_source: string | null;
  funding_source: string | null;
};

function toFiniteNumber(value: unknown): number | null {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value === "number") {
    return Number.isFinite(value) ? value : null;
  }
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (!trimmed) return null;
    const n = Number(trimmed);
    return Number.isFinite(n) ? n : null;
  }
  if (typeof value === "bigint") {
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

function toIntOrNull(value: unknown): number | null {
  const n = toFiniteNumber(value);
  return n === null ? null : Math.trunc(n);
}

function toOptionalText(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function toIsoDate(value: unknown): string | null {
  if (value instanceof Date) {
    return Number.isNaN(value.getTime())
      ? null
      : value.toISOString().slice(0, 10);
  }
  if (typeof value === "string") {
    const matched = /^(\d{4}-\d{2}-\d{2})/.exec(value);
    if (matched) return matched[1];
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime())
      ? null
      : parsed.toISOString().slice(0, 10);
  }
  return null;
}

function toIsoTimestamp(value: unknown): string | null {
  if (value === null || value === undefined || value === "") return null;
  const date =
    value instanceof Date
      ? value
      : typeof value === "string" || typeof value === "number"
        ? new Date(value)
        : null;
  if (!date || Number.isNaN(date.getTime())) return null;
  return date.toISOString();
}

function percentChange(
  current: number | null,
  previous: number | null,
): number | null {
  if (current === null || previous === null) return null;
  if (
    !Number.isFinite(current) ||
    !Number.isFinite(previous) ||
    previous <= 0
  ) {
    return null;
  }
  const pct = (current / previous - 1) * 100;
  return Number.isFinite(pct) ? pct : null;
}

function buildRangeMeta(
  from: string | null,
  to: string | null,
): DuoHistoryRangeMeta {
  return {
    availableRanges: AVAILABLE_RANGES,
    defaultRange: "1y",
    maxRange: "3y",
    maxYears: MAX_YEARS,
    defaultYears: DEFAULT_YEARS,
    from,
    to,
  };
}

function buildQueryMeta(): DuoHistoryQueryMeta {
  return {
    table: "public.bp_binance_day",
    completeOnly: true,
    maxYears: MAX_YEARS,
    defaultYears: DEFAULT_YEARS,
    rowLimit: ROW_LIMIT,
    policyDataset: POLICY_DATASET,
    policySource: POLICY_SOURCE,
  };
}

function buildCoverage(
  days: readonly DuoDay[],
  totals: readonly DuoTotalDay[],
): DuoHistoryCoverage {
  const dates = [...new Set(days.map((day) => day.date))].sort();
  const from = dates.length > 0 ? dates[0] : null;
  const to = dates.length > 0 ? dates[dates.length - 1] : null;
  const expectedDates = from && to ? utcDatesBetween(from, to) : [];

  const btcPresent = new Set<string>();
  const ethPresent = new Set<string>();
  for (const day of days) {
    if (!day.complete) continue;
    if (day.symbol === "BTCUSDT") btcPresent.add(day.date);
    else if (day.symbol === "ETHUSDT") ethPresent.add(day.date);
  }
  const totalPresent = new Set(totals.map((total) => total.date));

  return {
    from,
    to,
    BTCUSDT: computeCoverage(expectedDates, btcPresent),
    ETHUSDT: computeCoverage(expectedDates, ethPresent),
    DUO_USDT: computeCoverage(expectedDates, totalPresent),
  };
}

function buildLatest(
  days: readonly DuoDay[],
  totals: readonly DuoTotalDay[],
): DuoLatest {
  const byCoinDate: Record<DuoCoin, Map<string, DuoDay>> = {
    BTCUSDT: new Map<string, DuoDay>(),
    ETHUSDT: new Map<string, DuoDay>(),
  };
  const latestDay: Record<DuoCoin, DuoDay | null> = {
    BTCUSDT: null,
    ETHUSDT: null,
  };

  for (const day of days) {
    if (!day.complete) continue;
    byCoinDate[day.symbol].set(day.date, day);
    const current = latestDay[day.symbol];
    if (!current || day.date > current.date) {
      latestDay[day.symbol] = day;
    }
  }

  const latestCoin = (coin: DuoCoin): DuoLatestCoin | null => {
    const current = latestDay[coin];
    if (!current) return null;
    const previous =
      byCoinDate[coin].get(addUtcDays(current.date, -1)) ?? null;
    return {
      date: current.date,
      metricsAt: current.metricsAt,
      close: current.close,
      priceChange24hPct: percentChange(
        current.close,
        previous?.close ?? null,
      ),
      oiUsdt: current.oiUsdt,
      oiUsdtChange24hPct: percentChange(
        current.oiUsdt,
        previous?.oiUsdt ?? null,
      ),
      oiUnits: current.oiUnits,
      oiUnitsChange24hPct: percentChange(
        current.oiUnits,
        previous?.oiUnits ?? null,
      ),
      topAccounts: current.topAccounts,
      topPositions: current.topPositions,
      globalAccounts: current.globalAccounts,
      takerRatio: current.takerRatio,
      fundingRatePct: metricValue(current, "fundingRate"),
      source: current.source,
      metricsSource: current.metricsSource,
      klinesSource: current.klinesSource,
      fundingSource: current.fundingSource,
    };
  };

  const coins: Record<DuoCoin, DuoLatestCoin | null> = {
    BTCUSDT: latestCoin("BTCUSDT"),
    ETHUSDT: latestCoin("ETHUSDT"),
  };

  let latestDate: string | null = null;
  for (const day of [latestDay.BTCUSDT, latestDay.ETHUSDT]) {
    if (!day) continue;
    if (!latestDate || day.date > latestDate) latestDate = day.date;
  }

  let latestMetricsAt: string | null = null;
  if (latestDate) {
    for (const day of [latestDay.BTCUSDT, latestDay.ETHUSDT]) {
      if (!day || day.date !== latestDate || !day.metricsAt) continue;
      if (!latestMetricsAt || day.metricsAt > latestMetricsAt) {
        latestMetricsAt = day.metricsAt;
      }
    }
  }

  let latestTotal: DuoTotalDay | null = null;
  for (const total of totals) {
    if (!latestTotal || total.date > latestTotal.date) {
      latestTotal = total;
    }
  }
  const totalByDate = new Map(totals.map((total) => [total.date, total]));
  const previousTotal = latestTotal
    ? totalByDate.get(addUtcDays(latestTotal.date, -1)) ?? null
    : null;

  return {
    date: latestDate,
    metricsAt: latestMetricsAt,
    coins,
    total: latestTotal
      ? {
          date: latestTotal.date,
          oiUsdt: latestTotal.oiUsdt,
          oiUsdtChange24hPct: percentChange(
            latestTotal.oiUsdt,
            previousTotal?.oiUsdt ?? null,
          ),
          quoteVolumeUsdt: latestTotal.quoteVolumeUsdt,
          takerBuyQuoteUsdt: latestTotal.takerBuyQuoteUsdt,
        }
      : null,
  };
}

function buildSources(
  days: readonly DuoDay[],
  latest: DuoLatest,
): DuoSourceSummary {
  const source = new Set<string>();
  const metricsSource = new Set<string>();
  const klinesSource = new Set<string>();
  const fundingSource = new Set<string>();

  for (const day of days) {
    if (!day.complete) continue;
    if (day.source) source.add(day.source);
    if (day.metricsSource) metricsSource.add(day.metricsSource);
    if (day.klinesSource) klinesSource.add(day.klinesSource);
    if (day.fundingSource) fundingSource.add(day.fundingSource);
  }

  const latestLabels = (
    coin: DuoCoin,
  ): DuoSourceLabels | null => {
    const item = latest.coins[coin];
    if (!item) return null;
    return {
      source: item.source,
      metricsSource: item.metricsSource,
      klinesSource: item.klinesSource,
      fundingSource: item.fundingSource,
    };
  };

  return {
    policySource: POLICY_SOURCE,
    actual: {
      source: [...source].sort(),
      metricsSource: [...metricsSource].sort(),
      klinesSource: [...klinesSource].sort(),
      fundingSource: [...fundingSource].sort(),
    },
    latestByCoin: {
      BTCUSDT: latestLabels("BTCUSDT"),
      ETHUSDT: latestLabels("ETHUSDT"),
    },
  };
}

function createEmptyHistory(
  status: DuoHistoryStatus,
  visibility: DuoVisibility,
  generatedAt: string,
): DuoHistory {
  const days: DuoDay[] = [];
  const totals: DuoTotalDay[] = [];
  const latest = buildLatest(days, totals);
  return {
    status,
    generatedAt,
    visibility,
    range: buildRangeMeta(null, null),
    query: buildQueryMeta(),
    days,
    totals,
    coverage: buildCoverage(days, totals),
    latest,
    sources: buildSources(days, latest),
  };
}

export const getDuoHistory = cache(async (): Promise<DuoHistory> => {
  const generatedAt = new Date().toISOString();

  const policyResult = await db.execute<PolicyQueryRow>(sql`
    SELECT p.allow_web, p.reviewed_at
    FROM public.bp_source_policy AS p
    WHERE p.dataset = ${POLICY_DATASET}
      AND p.source = ${POLICY_SOURCE}
    LIMIT 1
  `);
  const policyRow = policyResult.rows[0];
  const allowWeb = policyRow?.allow_web === true;
  const reviewed =
    policyRow?.reviewed_at !== null &&
    policyRow?.reviewed_at !== undefined;
  const allowed = allowWeb && reviewed;

  const visibility: DuoVisibility = {
    dataset: POLICY_DATASET,
    policySource: POLICY_SOURCE,
    allowWeb,
    reviewed,
    allowed,
  };

  // 未获公开网络可见性批准时，不读取行情表，也不回退到其他来源。
  if (!allowed) {
    return createEmptyHistory("policy_denied", visibility, generatedAt);
  }

  const result = await db.execute<DuoDayQueryRow>(sql`
    WITH allowed AS (
      SELECT 1 AS ok
      FROM public.bp_source_policy AS p
      WHERE p.dataset = ${POLICY_DATASET}
        AND p.source = ${POLICY_SOURCE}
        AND p.allow_web = TRUE
        AND p.reviewed_at IS NOT NULL
      LIMIT 1
    ),
    bounds AS (
      SELECT max(d.trade_date) AS max_date
      FROM public.bp_binance_day AS d
      WHERE d.symbol IN ('BTCUSDT', 'ETHUSDT')
        AND d.complete = TRUE
        AND EXISTS (SELECT 1 FROM allowed)
    )
    SELECT
      d.symbol,
      to_char(d.trade_date, 'YYYY-MM-DD') AS trade_date,
      d.close,
      d.quote_volume_usdt,
      d.taker_buy_quote_usdt,
      d.taker_ratio,
      d.oi_units,
      d.oi_usdt,
      d.global_accounts,
      d.top_accounts,
      d.top_positions,
      d.funding_rate,
      d.metrics_at,
      d.samples,
      d.expected_samples,
      d.gap_count,
      d.complete,
      d.source,
      d.metrics_source,
      d.klines_source,
      d.funding_source
    FROM public.bp_binance_day AS d
    CROSS JOIN bounds AS b
    WHERE EXISTS (SELECT 1 FROM allowed)
      AND b.max_date IS NOT NULL
      AND d.symbol IN ('BTCUSDT', 'ETHUSDT')
      AND d.complete = TRUE
      AND d.trade_date <= b.max_date
      AND d.trade_date >= (b.max_date - INTERVAL '3 years')::date
    ORDER BY d.trade_date ASC, d.symbol ASC
    LIMIT 2500
  `);

  const days: DuoDay[] = [];
  for (const row of result.rows ?? []) {
    if (row.complete !== true) continue;

    let symbol: DuoCoin;
    if (row.symbol === "BTCUSDT") symbol = "BTCUSDT";
    else if (row.symbol === "ETHUSDT") symbol = "ETHUSDT";
    else continue;

    const date = toIsoDate(row.trade_date);
    if (!date) continue;

    days.push({
      symbol,
      date,
      close: toFiniteNumber(row.close),
      quoteVolumeUsdt: toFiniteNumber(row.quote_volume_usdt),
      takerBuyQuoteUsdt: toFiniteNumber(row.taker_buy_quote_usdt),
      takerRatio: toFiniteNumber(row.taker_ratio),
      oiUnits: toFiniteNumber(row.oi_units),
      oiUsdt: toFiniteNumber(row.oi_usdt),
      globalAccounts: toFiniteNumber(row.global_accounts),
      topAccounts: toFiniteNumber(row.top_accounts),
      topPositions: toFiniteNumber(row.top_positions),
      fundingRate: toFiniteNumber(row.funding_rate),
      metricsAt: toIsoTimestamp(row.metrics_at),
      samples: toIntOrNull(row.samples),
      expectedSamples: toIntOrNull(row.expected_samples),
      gapCount: toIntOrNull(row.gap_count),
      complete: true,
      source: row.source,
      metricsSource: toOptionalText(row.metrics_source),
      klinesSource: toOptionalText(row.klines_source),
      fundingSource: toOptionalText(row.funding_source),
    });
  }

  days.sort((a, b) => {
    if (a.date !== b.date) return a.date < b.date ? -1 : 1;
    if (a.symbol === b.symbol) return 0;
    return a.symbol < b.symbol ? -1 : 1;
  });

  const totals = combineDuoDays(days);
  const coverage = buildCoverage(days, totals);
  const latest = buildLatest(days, totals);
  const sources = buildSources(days, latest);

  return {
    status: days.length > 0 ? "ok" : "empty",
    generatedAt,
    visibility,
    range: buildRangeMeta(coverage.from, coverage.to),
    query: buildQueryMeta(),
    days,
    totals,
    coverage,
    latest,
    sources,
  };
});
