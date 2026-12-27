import { and, desc, eq, inArray, sql } from "drizzle-orm";
import { db } from "@/lib/db";
import {
  bpFundMaster,
  bpFundPerformance,
  bpFundRisk,
  bpIndexAlias,
  bpIndexConstituent,
  bpIndexFundScale,
  bpIndexMaster,
  bpIndexPercentile,
  bpIndexQuoteDaily,
  bpIndexQuoteHealth,
  bpIndexTrackerFund,
  bpIndexValuationDaily,
  bpIndexValuationLatest,
  bpIndexValuationSeries,
  bpMarketValuationDaily,
  bpStockMaster,
} from "@/lib/db/schema";
import { queryPublishedMvi } from "@/lib/bff/published-mvi";

export const VALID_WINDOWS = ["1y", "3y", "5y", "10y", "all"] as const;
export type ValidWindow = (typeof VALID_WINDOWS)[number];

export const VALID_METRICS = [
  "pe_ttm",
  "pe_static",
  "pb",
  "dividend_yield_ttm",
  "dividend_yield_lyr",
  "erp",
] as const;
export type ValidMetric = (typeof VALID_METRICS)[number];

function num(v: unknown): number | null {
  if (v === null || v === undefined || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function isoDate(v: unknown): string | null {
  if (!v) return null;
  if (v instanceof Date) return v.toISOString().slice(0, 10);
  return String(v).slice(0, 10);
}

function shiftYearsIso(iso: string, years: number): string {
  const [y, m, d] = iso.split("-").map(Number);
  const targetYear = Math.max(1990, (y || 2026) - years);
  const dt = new Date(Date.UTC(targetYear, (m || 1) - 1, d || 1));
  return dt.toISOString().slice(0, 10);
}

function pickWindowPct(
  percentiles: Record<string, unknown> | null | undefined,
  metric: string,
  window: ValidWindow,
): number | null {
  if (!percentiles || typeof percentiles !== "object") return null;
  const byWin = percentiles[metric];
  if (!byWin || typeof byWin !== "object") return null;
  return num((byWin as Record<string, unknown>)[window]);
}

const TRACKING_EVIDENCE_VIEW = "ads.fund_tracking_latest";
const KNOWN_METHODOLOGY_HOSTS = new Set([
  "csindex.com.cn",
  "www.csindex.com.cn",
  "cnindex.com.cn",
  "www.cnindex.com.cn",
  "sse.com.cn",
  "www.sse.com.cn",
  "szse.cn",
  "www.szse.cn",
]);

function intOrNull(v: unknown): number | null {
  const n = num(v);
  return n === null ? null : Math.trunc(n);
}

function cleanText(v: unknown): string | null {
  if (typeof v !== "string") return null;
  const trimmed = v.trim();
  return trimmed ? trimmed : null;
}

function safeMethodologyUrl(v: unknown): string | null {
  if (typeof v !== "string") return null;
  const raw = v.trim();
  if (!raw || /\s/.test(raw)) return null;
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    return null;
  }
  if (url.protocol !== "https:") return null;
  if (url.username || url.password) return null;
  if (url.port && url.port !== "443") return null;
  if (!KNOWN_METHODOLOGY_HOSTS.has(url.hostname.toLowerCase())) return null;
  return raw;
}

type TrackingEvidenceRow = {
  fund_code: string;
  missing_status: string | null;
  denominator_sample: number | string | null;
  n_obs: number | string | null;
  actual_start_date: string | null;
  actual_end_date: string | null;
  benchmark_basis: string | null;
  tracking_error_1y: string | null;
  info_ratio_1y: string | null;
  fund_ann_vol_1y: string | null;
  max_dd_1y: string | null;
  ret_1y: string | null;
};

export async function resolveCanonicalIndexCode(rawCode: string): Promise<string> {
  const code = rawCode.trim();
  const aliasRows = await db
    .select({ canonicalCode: bpIndexAlias.canonicalCode })
    .from(bpIndexAlias)
    .where(eq(bpIndexAlias.aliasCode, code))
    .limit(1);
  return aliasRows[0]?.canonicalCode ?? code;
}

export async function queryValuationSnapshot(windowInput?: string | null) {
  const window: ValidWindow = VALID_WINDOWS.includes(windowInput as ValidWindow)
    ? (windowInput as ValidWindow)
    : "5y";

  const rows = await db
    .select({
      indexCode: bpIndexValuationLatest.indexCode,
      name: bpIndexMaster.name,
      shortName: bpIndexMaster.shortName,
      indexType: bpIndexMaster.indexType,
      industry: bpIndexMaster.industry,
      market: bpIndexMaster.market,
      publisher: bpIndexMaster.publisher,
      tradeDate: bpIndexValuationLatest.tradeDate,
      peTtm: bpIndexValuationLatest.peTtm,
      pb: bpIndexValuationLatest.pb,
      dividendYieldTtm: bpIndexValuationLatest.dividendYieldTtm,
      erp: bpIndexValuationLatest.erp,
      roeTtm: bpIndexValuationLatest.roeTtm,
      percentiles: bpIndexValuationLatest.percentiles,
      closePrice: bpIndexValuationLatest.closePrice,
      changePct: bpIndexValuationLatest.changePct,
      change52wPct: bpIndexValuationLatest.change52wPct,
      position52wPct: bpIndexValuationLatest.position52wPct,
      priceTradeDate: bpIndexValuationLatest.priceTradeDate,
      coverageStart: bpIndexValuationLatest.coverageStart,
      updatedAt: bpIndexValuationLatest.updatedAt,
      fundCount: bpIndexFundScale.fundCount,
      fundAum: bpIndexFundScale.aumSum,
      quoteStatus: bpIndexQuoteHealth.status,
      quoteLagDays: bpIndexQuoteHealth.lagTradingDays,
    })
    .from(bpIndexValuationLatest)
    .innerJoin(
      bpIndexMaster,
      eq(bpIndexMaster.indexCode, bpIndexValuationLatest.indexCode),
    )
    .leftJoin(
      bpIndexFundScale,
      eq(bpIndexFundScale.indexCode, bpIndexValuationLatest.indexCode),
    )
    .leftJoin(
      bpIndexQuoteHealth,
      eq(bpIndexQuoteHealth.symbol, bpIndexValuationLatest.indexCode),
    )
    .where(and(eq(bpIndexMaster.isActive, true), eq(bpIndexMaster.status, "active")))
    .orderBy(bpIndexValuationLatest.indexCode);

  const overviewDateRows = await db
    .select({ maxDate: sql<string | null>`max(${bpMarketValuationDaily.tradeDate})` })
    .from(bpMarketValuationDaily);
  const overviewDate = overviewDateRows[0]?.maxDate ?? null;

  const overview = overviewDate
    ? await db
        .select({
          board: bpMarketValuationDaily.board,
          tradeDate: bpMarketValuationDaily.tradeDate,
          peMedian: bpMarketValuationDaily.peMedian,
          peEqual: bpMarketValuationDaily.peEqual,
          pbMedian: bpMarketValuationDaily.pbMedian,
          pbEqual: bpMarketValuationDaily.pbEqual,
          pctPe: bpMarketValuationDaily.pctPe,
          pctPb: bpMarketValuationDaily.pctPb,
          sampleSize: bpMarketValuationDaily.sampleSize,
        })
        .from(bpMarketValuationDaily)
        .where(eq(bpMarketValuationDaily.tradeDate, overviewDate))
        .orderBy(bpMarketValuationDaily.board)
    : [];

  const indices = rows.map((r) => ({
    index_code: r.indexCode,
    name: r.name,
    short_name: r.shortName,
    index_type: r.indexType,
    industry: r.industry,
    market: r.market,
    publisher: r.publisher,
    trade_date: isoDate(r.tradeDate),
    pe_ttm: num(r.peTtm),
    pb: num(r.pb),
    dividend_yield_ttm: num(r.dividendYieldTtm),
    erp: num(r.erp),
    roe_ttm: num(r.roeTtm),
    pe_percentile: pickWindowPct(r.percentiles, "pe_ttm", window),
    pb_percentile: pickWindowPct(r.percentiles, "pb", window),
    dividend_percentile: pickWindowPct(r.percentiles, "dividend_yield_ttm", window),
    erp_percentile: pickWindowPct(r.percentiles, "erp", window),
    pe_percentile_3y: pickWindowPct(r.percentiles, "pe_ttm", "3y"),
    pb_percentile_3y: pickWindowPct(r.percentiles, "pb", "3y"),
    close_price: num(r.closePrice),
    change_pct: num(r.changePct),
    change_52w_pct: num(r.change52wPct),
    position_52w_pct: num(r.position52wPct),
    price_trade_date: isoDate(r.priceTradeDate),
    coverage_start: isoDate(r.coverageStart),
    updated_at: r.updatedAt instanceof Date ? r.updatedAt.toISOString() : null,
    fund_count: r.fundCount ?? 0,
    fund_aum: num(r.fundAum),
    quote_status: r.quoteStatus ?? "ok",
    quote_lag_days: r.quoteLagDays ?? 0,
    has_valuation: true,
    window,
  }));

  const latestDate = indices.reduce<string | null>((acc, item) => {
    if (!item.trade_date) return acc;
    return !acc || item.trade_date > acc ? item.trade_date : acc;
  }, null);

  return {
    indices,
    overview: overview.map((o) => ({
      board: o.board,
      trade_date: isoDate(o.tradeDate),
      pe_median: num(o.peMedian),
      pe_equal: num(o.peEqual),
      pb_median: num(o.pbMedian),
      pb_equal: num(o.pbEqual),
      pct_pe: num(o.pctPe),
      pct_pb: num(o.pctPb),
      sample_size: o.sampleSize,
    })),
    window,
    as_of: latestDate,
    total: indices.length,
  };
}

export async function queryValuationDetail(
  rawCode: string,
  metricInput?: string | null,
  windowInput?: string | null,
) {
  const code = await resolveCanonicalIndexCode(rawCode);
  const metric: ValidMetric = VALID_METRICS.includes(metricInput as ValidMetric)
    ? (metricInput as ValidMetric)
    : "pe_ttm";
  const window: ValidWindow = VALID_WINDOWS.includes(windowInput as ValidWindow)
    ? (windowInput as ValidWindow)
    : "5y";

  const masterRows = await db
    .select({
      indexCode: bpIndexMaster.indexCode,
      market: bpIndexMaster.market,
      windCode: bpIndexMaster.windCode,
      name: bpIndexMaster.name,
      shortName: bpIndexMaster.shortName,
      indexType: bpIndexMaster.indexType,
      publisher: bpIndexMaster.publisher,
      baseDate: bpIndexMaster.baseDate,
      basePoint: bpIndexMaster.basePoint,
      incomeMethod: bpIndexMaster.incomeMethod,
      weightMethod: bpIndexMaster.weightMethod,
      intro: bpIndexMaster.intro,
      methodologyUrl: sql<string | null>`to_jsonb(${bpIndexMaster}) ->> 'methodology_url'`,
      methodologySummary: sql<string | null>`to_jsonb(${bpIndexMaster}) ->> 'methodology_summary'`,
      industry: bpIndexMaster.industry,
      isActive: bpIndexMaster.isActive,
      status: bpIndexMaster.status,
    })
    .from(bpIndexMaster)
    .where(eq(bpIndexMaster.indexCode, code))
    .limit(1);

  const master = masterRows[0];
  if (!master) return null;

  const latestValRows = await db
    .select({
      tradeDate: bpIndexValuationDaily.tradeDate,
      calcSrc: bpIndexValuationDaily.calcSrc,
      peTtm: bpIndexValuationDaily.peTtm,
      peStatic: bpIndexValuationDaily.peStatic,
      pb: bpIndexValuationDaily.pb,
      dividendYieldTtm: bpIndexValuationDaily.dividendYieldTtm,
      dividendYieldLyr: bpIndexValuationDaily.dividendYieldLyr,
      roeTtm: bpIndexValuationDaily.roeTtm,
      roaTtm: bpIndexValuationDaily.roaTtm,
      bond10y: bpIndexValuationDaily.bond10y,
      erp: bpIndexValuationDaily.erp,
      levelPe: bpIndexValuationDaily.levelPe,
      levelPb: bpIndexValuationDaily.levelPb,
      levelDividend: bpIndexValuationDaily.levelDividend,
    })
    .from(bpIndexValuationDaily)
    .where(
      and(
        eq(bpIndexValuationDaily.indexCode, code),
        eq(bpIndexValuationDaily.isPrimary, true),
      ),
    )
    .orderBy(desc(bpIndexValuationDaily.tradeDate))
    .limit(1);

  const latestVal = latestValRows[0] ?? null;
  const primarySrc = latestVal?.calcSrc ?? null;

  const pctRows = primarySrc
    ? await db
        .select({
          metric: bpIndexPercentile.metric,
          windowKey: bpIndexPercentile.windowKey,
          asOfDate: bpIndexPercentile.asOfDate,
          pct: bpIndexPercentile.pct,
          mean: bpIndexPercentile.mean,
          sd: bpIndexPercentile.sd,
          p20: bpIndexPercentile.p20,
          p50: bpIndexPercentile.p50,
          p80: bpIndexPercentile.p80,
          minValue: bpIndexPercentile.minValue,
          maxValue: bpIndexPercentile.maxValue,
          sampleSize: bpIndexPercentile.sampleSize,
        })
        .from(bpIndexPercentile)
        .where(
          and(
            eq(bpIndexPercentile.indexCode, code),
            eq(bpIndexPercentile.calcSrc, primarySrc),
          ),
        )
        .orderBy(desc(bpIndexPercentile.asOfDate))
        .limit(40)
    : [];

  const pctMap = new Map<string, typeof pctRows[number]>();
  for (const r of pctRows) {
    const k = `${r.metric}:${r.windowKey}`;
    if (!pctMap.has(k)) pctMap.set(k, r);
  }

  const seriesQuery = primarySrc
    ? await db
        .select({
          tradeDate: bpIndexValuationSeries.tradeDate,
          value: bpIndexValuationSeries.value,
        })
        .from(bpIndexValuationSeries)
        .where(
          and(
            eq(bpIndexValuationSeries.indexCode, code),
            eq(bpIndexValuationSeries.metric, metric),
            eq(bpIndexValuationSeries.calcSrc, primarySrc),
          ),
        )
        .orderBy(bpIndexValuationSeries.tradeDate)
    : [];

  const yearsMap: Record<ValidWindow, number | null> = {
    "1y": 1,
    "3y": 3,
    "5y": 5,
    "10y": 10,
    all: null,
  };
  const endDateStr =
    seriesQuery.length > 0
      ? isoDate(seriesQuery[seriesQuery.length - 1]!.tradeDate)
      : isoDate(latestVal?.tradeDate);
  const years = yearsMap[window];
  const cutoffDate =
    endDateStr && years !== null ? shiftYearsIso(endDateStr, years) : null;

  const series = seriesQuery
    .filter((pt) => {
      const d = isoDate(pt.tradeDate);
      return d !== null && (cutoffDate === null || d >= cutoffDate);
    })
    .map((pt) => ({
      trade_date: isoDate(pt.tradeDate),
      value: num(pt.value),
    }));

  // Price history with canonical source priority (csindex_perf > cni_index > cn_index_em > sina > tx)
  const priceCutoff = cutoffDate ?? "2010-01-01";
  const priceRows = await db.execute<{ trade_date: string; close: string }>(sql`
    SELECT DISTINCT ON (trade_date) trade_date, close
    FROM bp_index_quote_daily
    WHERE symbol = ${code}
      AND adjust = 'bfq'
      AND close IS NOT NULL
      AND trade_date >= ${priceCutoff}::date
    ORDER BY trade_date ASC,
      CASE source
        WHEN 'csindex_perf' THEN 0
        WHEN 'cni_index' THEN 1
        WHEN 'cn_index_em' THEN 2
        WHEN 'cn_index_sina' THEN 3
        WHEN 'cn_index_tx' THEN 4
        ELSE 9
      END
  `);

  const priceSeries = (priceRows.rows ?? []).map((r) => ({
    trade_date: isoDate(r.trade_date),
    close: num(r.close),
  }));

  // Constituents (latest effective_date, top 30)
  const latestEffRows = await db
    .select({ maxEff: sql<string | null>`max(${bpIndexConstituent.effectiveDate})` })
    .from(bpIndexConstituent)
    .where(eq(bpIndexConstituent.indexCode, code));
  const latestEff = latestEffRows[0]?.maxEff ?? null;

  const constituents = latestEff
    ? await db
        .select({
          stockCode: bpIndexConstituent.stockCode,
          name: sql<string>`COALESCE(${bpStockMaster.name}, ${bpIndexConstituent.stockCode})`,
          industryL1: bpStockMaster.industryL1,
          weight: bpIndexConstituent.weight,
          rank: bpIndexConstituent.rank,
          effectiveDate: bpIndexConstituent.effectiveDate,
        })
        .from(bpIndexConstituent)
        .leftJoin(
          bpStockMaster,
          eq(bpStockMaster.stockCode, bpIndexConstituent.stockCode),
        )
        .where(
          and(
            eq(bpIndexConstituent.indexCode, code),
            eq(bpIndexConstituent.effectiveDate, latestEff),
          ),
        )
        .orderBy(bpIndexConstituent.rank)
        .limit(30)
    : [];

  // Tracker funds (latest trade_date, top 30). Never serve TE/IR from legacy bp_fund_risk.
  const latestFundDateRows = await db
    .select({ maxTd: sql<string | null>`max(${bpIndexTrackerFund.tradeDate})` })
    .from(bpIndexTrackerFund)
    .where(eq(bpIndexTrackerFund.indexCode, code));
  const latestFundTd = isoDate(latestFundDateRows[0]?.maxTd ?? null);

  const trackerFundRows = latestFundTd
    ? await db
        .select({
          fundCode: bpIndexTrackerFund.fundCode,
          name: sql<string>`COALESCE(${bpFundMaster.name}, ${bpIndexTrackerFund.fundCode})`,
          companyName: bpFundMaster.companyName,
          manager: bpFundMaster.manager,
          aum: bpIndexTrackerFund.aum,
          fundScale: bpFundMaster.fundScale,
          benchmark: bpFundMaster.benchmark,
          fundScaleAsOf: sql<string | null>`to_jsonb(${bpFundMaster}) ->> 'fund_scale_as_of'`,
        })
        .from(bpIndexTrackerFund)
        .leftJoin(
          bpFundMaster,
          eq(bpFundMaster.fundCode, bpIndexTrackerFund.fundCode),
        )
        .where(
          and(
            eq(bpIndexTrackerFund.indexCode, code),
            eq(bpIndexTrackerFund.tradeDate, latestFundTd),
          ),
        )
        .orderBy(sql`${bpIndexTrackerFund.aum} DESC NULLS LAST`, bpIndexTrackerFund.fundCode)
        .limit(30)
    : [];

  const trackingEvidenceByFund = new Map<string, TrackingEvidenceRow>();
  if (trackerFundRows.length > 0 && latestFundTd) {
    const trackingViewRows = await db.execute<{ reg: string | null }>(sql`
      SELECT to_regclass(${TRACKING_EVIDENCE_VIEW})::text AS reg
    `);
    if (trackingViewRows.rows?.[0]?.reg) {
      try {
        const evidenceRows = await db.execute<TrackingEvidenceRow>(sql`
          SELECT DISTINCT ON (ft.fund_code)
                 ft.fund_code,
                 ft.missing_status,
                 ft.denominator_sample,
                 ft.n_obs,
                 ft.actual_start_date::text AS actual_start_date,
                 ft.actual_end_date::text AS actual_end_date,
                 ft.benchmark_basis,
                 ft.tracking_error_1y::text AS tracking_error_1y,
                 ft.info_ratio_1y::text AS info_ratio_1y,
                 ft.fund_ann_vol_1y::text AS fund_ann_vol_1y,
                 ft.max_dd_1y::text AS max_dd_1y,
                 ft.ret_1y::text AS ret_1y
          FROM ads.fund_tracking_latest AS ft
          JOIN bp_index_tracker_fund AS tf
            ON tf.fund_code = ft.fund_code
           AND tf.index_code = ft.benchmark_code
          WHERE tf.index_code = ${code}::text
            AND tf.trade_date = ${latestFundTd}::date
            AND ft.benchmark_code = ${code}::text
            AND ft.missing_status = 'ok'
          ORDER BY ft.fund_code, ft.as_of_date DESC, ft.risk_updated_at DESC NULLS LAST
          LIMIT 30
        `);
        for (const row of evidenceRows.rows ?? []) {
          if (!trackingEvidenceByFund.has(row.fund_code)) {
            trackingEvidenceByFund.set(row.fund_code, row);
          }
        }
      } catch (error) {
        const errCode = (error as { code?: string } | null)?.code;
        if (errCode !== "42P01" && errCode !== "42703") throw error;
      }
    }
  }

  const seenTrackerFunds = new Set<string>();
  const tracker_funds = trackerFundRows
    .filter((f) => {
      if (seenTrackerFunds.has(f.fundCode)) return false;
      seenTrackerFunds.add(f.fundCode);
      return true;
    })
    .map((f) => {
      const ev = trackingEvidenceByFund.get(f.fundCode) ?? null;
      return {
        fund_code: f.fundCode,
        name: f.name,
        company_name: f.companyName,
        manager: f.manager,
        benchmark: f.benchmark ?? null,
        fund_scale_as_of: isoDate(f.fundScaleAsOf),
        aum: num(f.aum),
        fund_scale: num(f.fundScale),
        tracking_error_1y: ev ? num(ev.tracking_error_1y) : null,
        info_ratio_1y: ev ? num(ev.info_ratio_1y) : null,
        ann_vol_1y: ev ? num(ev.fund_ann_vol_1y) : null,
        max_dd_1y: ev ? num(ev.max_dd_1y) : null,
        ret_1y: ev ? num(ev.ret_1y) : null,
        tracking_status: ev ? ev.missing_status : null,
        tracking_samples: ev
          ? intOrNull(ev.denominator_sample ?? ev.n_obs)
          : null,
        tracking_start: ev ? isoDate(ev.actual_start_date) : null,
        tracking_end: ev ? isoDate(ev.actual_end_date) : null,
        benchmark_basis: ev ? ev.benchmark_basis : null,
      };
    });

  const statsList = Array.from(pctMap.values()).map((p) => ({
    metric: p.metric,
    window_key: p.windowKey,
    as_of_date: isoDate(p.asOfDate),
    pct: num(p.pct),
    mean: num(p.mean),
    sd: num(p.sd),
    p20: num(p.p20),
    p50: num(p.p50),
    p80: num(p.p80),
    min_value: num(p.minValue),
    max_value: num(p.maxValue),
    sample_size: p.sampleSize,
  }));

  const selectedStats = pctMap.get(`${metric}:${window}`) ?? null;

  return {
    index: {
      index_code: master.indexCode,
      market: master.market,
      wind_code: master.windCode,
      name: master.name,
      short_name: master.shortName,
      index_type: master.indexType,
      publisher: master.publisher,
      base_date: isoDate(master.baseDate),
      base_point: num(master.basePoint),
      income_method: master.incomeMethod,
      weight_method: master.weightMethod,
      intro: master.intro,
      methodology_url: safeMethodologyUrl(master.methodologyUrl),
      methodology_summary: cleanText(master.methodologySummary),
      industry: master.industry,
      status: master.status,
      trade_date: isoDate(latestVal?.tradeDate),
      pe_ttm: num(latestVal?.peTtm),
      pe_static: num(latestVal?.peStatic),
      pb: num(latestVal?.pb),
      dividend_yield_ttm: num(latestVal?.dividendYieldTtm),
      dividend_yield_lyr: num(latestVal?.dividendYieldLyr),
      roe_ttm: num(latestVal?.roeTtm),
      roa_ttm: num(latestVal?.roaTtm),
      bond10y: num(latestVal?.bond10y),
      erp: num(latestVal?.erp),
      level_pe: latestVal?.levelPe ?? null,
      level_pb: latestVal?.levelPb ?? null,
      level_dividend: latestVal?.levelDividend ?? null,
      close_price:
        priceSeries.length > 0 ? priceSeries[priceSeries.length - 1]!.close : null,
    },
    percentiles: statsList,
    selected_stats: selectedStats
      ? {
          metric: selectedStats.metric,
          window_key: selectedStats.windowKey,
          pct: num(selectedStats.pct),
          mean: num(selectedStats.mean),
          sd: num(selectedStats.sd),
          p20: num(selectedStats.p20),
          p50: num(selectedStats.p50),
          p80: num(selectedStats.p80),
          min_value: num(selectedStats.minValue),
          max_value: num(selectedStats.maxValue),
          sample_size: selectedStats.sampleSize,
        }
      : null,
    series,
    price_series: priceSeries,
    constituents: constituents.map((c) => ({
      stock_code: c.stockCode,
      name: c.name,
      industry_l1: c.industryL1,
      weight: num(c.weight),
      rank: c.rank,
      effective_date: isoDate(c.effectiveDate),
    })),
    tracker_funds,
    metric,
    window,
  };
}

export async function queryValuationMvi(
  rangeInput?: string | null,
  overlayIndex?: string | null,
) {
  // BFF/MCP/首页共用同一个发布视图查询；未过检验或视图缺失时返回空。
  return await queryPublishedMvi(rangeInput, overlayIndex);
}
