import { cacheLife, cacheTag } from "next/cache";
import { pool } from "@/lib/db";
import {
  CORE_DAILY_HISTORY_CODES,
  CURVE_YIELD_CODES,
  MONTHLY_HISTORY_CODES,
  SERIES_META_LIST,
  WEEKLY_HISTORY_CODES,
  buildHistorySeries,
  buildLatestMap,
  computeCurveSnapshots,
  createEmptyMacroModel,
  isIsoDate,
  shiftDaysIso,
  shiftMonthsIso,
  type HistoryBucket,
  type HistoryBucketRowInput,
  type LatestInput,
  type MacroDashboardModel,
  type MacroObservationInput,
} from "@/lib/macro-analysis";

const POLICY_DATASET = "macro_rates";

const POLICY_SQL = `
  SELECT source
    FROM public.bp_source_policy
   WHERE dataset = $1
     AND allow_web = true
     AND reviewed_at IS NOT NULL
`;

const LATEST_SQL = `
  SELECT DISTINCT ON (series_code)
         series_code,
         to_char(trade_date, 'YYYY-MM-DD') AS trade_date,
         value::float8 AS value,
         unit,
         source
    FROM ads.macro_latest
   WHERE series_code = ANY($1::text[])
     AND source = ANY($2::text[])
     AND trade_date <= $3::date
   ORDER BY series_code, trade_date DESC, observed_at DESC NULLS LAST, source
`;

const HISTORY_SQL = `
  WITH dedup AS (
    SELECT DISTINCT ON (series_code, trade_date)
           series_code,
           trade_date,
           value::float8 AS value,
           unit,
           source,
           observed_at
      FROM ads.macro_history
     WHERE series_code = ANY($1::text[])
       AND source = ANY($2::text[])
       AND trade_date BETWEEN $4::date AND $3::date
     ORDER BY series_code, trade_date, observed_at DESC NULLS LAST, source
  ),
  curve_daily AS (
    SELECT 'curve'::text AS bucket,
           series_code,
           to_char(trade_date, 'YYYY-MM-DD') AS trade_date,
           value,
           unit,
           source
      FROM dedup
     WHERE series_code = ANY($5::text[])
       AND trade_date >= $6::date
  ),
  history_daily AS (
    SELECT 'daily'::text AS bucket,
           series_code,
           to_char(trade_date, 'YYYY-MM-DD') AS trade_date,
           value,
           unit,
           source
      FROM dedup
     WHERE series_code = ANY($7::text[])
       AND trade_date >= $8::date
  ),
  weekly_ranked AS (
    SELECT series_code,
           trade_date,
           value,
           unit,
           source,
           row_number() OVER (
             PARTITION BY series_code, date_trunc('week', trade_date::timestamp)
             ORDER BY trade_date DESC
           ) AS rn
      FROM dedup
     WHERE series_code = ANY($9::text[])
  ),
  history_weekly AS (
    SELECT 'weekly'::text AS bucket,
           series_code,
           to_char(trade_date, 'YYYY-MM-DD') AS trade_date,
           value,
           unit,
           source
      FROM weekly_ranked
     WHERE rn = 1
  ),
  history_monthly AS (
    SELECT 'monthly'::text AS bucket,
           series_code,
           to_char(trade_date, 'YYYY-MM-DD') AS trade_date,
           value,
           unit,
           source
      FROM dedup
     WHERE series_code = ANY($10::text[])
  )
  SELECT bucket, series_code, trade_date, value, unit, source
    FROM curve_daily
  UNION ALL
  SELECT bucket, series_code, trade_date, value, unit, source
    FROM history_daily
  UNION ALL
  SELECT bucket, series_code, trade_date, value, unit, source
    FROM history_weekly
  UNION ALL
  SELECT bucket, series_code, trade_date, value, unit, source
    FROM history_monthly
   ORDER BY series_code, trade_date, bucket
`;

type PolicyRow = { source: string };
type LatestRow = {
  series_code: string;
  trade_date: string;
  value: unknown;
  unit: string;
  source: string;
};
type HistoryRow = {
  bucket: string;
  series_code: string;
  trade_date: string;
  value: unknown;
  unit: string;
  source: string;
};

function resolveAllowedCodes(allowedSources: ReadonlySet<string>): string[] {
  const codes: string[] = [];
  for (const meta of SERIES_META_LIST) {
    if (meta.source === "derived") {
      const dependencies = meta.dependencies ?? [];
      const dependenciesAllowed =
        dependencies.length > 0 &&
        dependencies.every((dependency) => allowedSources.has(dependency));
      if (allowedSources.has("derived") && dependenciesAllowed) {
        codes.push(meta.code);
      }
    } else if (allowedSources.has(meta.source)) {
      codes.push(meta.code);
    }
  }
  return codes;
}

export async function getMacroDashboardData(): Promise<MacroDashboardModel> {
  "use cache";
  cacheLife("hours");
  cacheTag("macro-rates");

  const generatedAt = new Date().toISOString();
  const today = generatedAt.slice(0, 10);

  const policyResult = await pool.query(POLICY_SQL, [POLICY_DATASET]);
  const policyRows = policyResult.rows as PolicyRow[];
  const allowedPolicySources = new Set<string>();
  for (const row of policyRows) {
    if (typeof row.source === "string" && row.source.length > 0) {
      allowedPolicySources.add(row.source);
    }
  }

  const allowedCodes = resolveAllowedCodes(allowedPolicySources);
  if (allowedCodes.length === 0) {
    return createEmptyMacroModel({
      ok: true,
      notice: "当前没有通过 allow_web 且已复核的宏观序列。",
      today,
      generatedAt,
    });
  }

  const allowedSourcesForQuery = Array.from(allowedPolicySources);

  const latestResult = await pool.query(LATEST_SQL, [
    allowedCodes,
    allowedSourcesForQuery,
    today,
  ]);
  const latestRows = latestResult.rows as LatestRow[];
  const latestInputs: LatestInput[] = latestRows.map((row) => ({
    seriesCode: row.series_code,
    tradeDate: row.trade_date,
    value: row.value,
    unit: row.unit,
    source: row.source,
  }));
  const latest = buildLatestMap(latestInputs, allowedCodes, today);
  const latestDates = Object.values(latest)
    .map((item) => item.date)
    .filter((date) => isIsoDate(date))
    .sort();

  if (latestDates.length === 0) {
    return createEmptyMacroModel({
      ok: true,
      notice: "暂无可展示的最新宏观观测（可能未授权、日期越界或单位未通过校验）。",
      today,
      generatedAt,
    });
  }

  const asOfDate = latestDates[latestDates.length - 1]!;
  const allowedSet = new Set(allowedCodes);
  const curveCodesRaw = CURVE_YIELD_CODES.filter((code) => allowedSet.has(code));
  const curveCodes =
    curveCodesRaw.length === CURVE_YIELD_CODES.length ? [...curveCodesRaw] : [];
  const dailyCodes = CORE_DAILY_HISTORY_CODES.filter((code) => allowedSet.has(code));
  const weeklyCodes = WEEKLY_HISTORY_CODES.filter((code) => allowedSet.has(code));
  const monthlyCodes = MONTHLY_HISTORY_CODES.filter((code) => allowedSet.has(code));

  const curveStart = shiftDaysIso(shiftMonthsIso(asOfDate, -14), -7);
  const dailyStart = shiftDaysIso(shiftMonthsIso(asOfDate, -12), -7);
  const weeklyStart = shiftMonthsIso(asOfDate, -36);
  if (!curveStart || !dailyStart || !weeklyStart) {
    return createEmptyMacroModel({
      ok: true,
      notice: "历史窗口计算失败，暂无可展示数据。",
      today,
      generatedAt,
    });
  }

  const historyResult = await pool.query(HISTORY_SQL, [
    allowedCodes,
    allowedSourcesForQuery,
    asOfDate,
    weeklyStart,
    curveCodes,
    curveStart,
    dailyCodes,
    dailyStart,
    weeklyCodes,
    monthlyCodes,
  ]);
  const historyRows = historyResult.rows as HistoryRow[];

  const curveInputs: MacroObservationInput[] = [];
  const historyInputs: HistoryBucketRowInput[] = [];
  for (const row of historyRows) {
    if (row.bucket === "curve") {
      curveInputs.push({
        seriesCode: row.series_code,
        tradeDate: row.trade_date,
        value: row.value,
        unit: row.unit,
        source: row.source,
      });
      continue;
    }
    if (row.bucket === "daily" || row.bucket === "weekly" || row.bucket === "monthly") {
      const bucket: HistoryBucket = row.bucket;
      historyInputs.push({
        bucket,
        seriesCode: row.series_code,
        tradeDate: row.trade_date,
        value: row.value,
        unit: row.unit,
        source: row.source,
      });
    }
  }

  const curves = computeCurveSnapshots(curveInputs, today);
  const history = buildHistorySeries(historyInputs, allowedCodes, today);

  const hasDrawableHistory = Object.keys(history).length > 0;
  const notice =
    !hasDrawableHistory && curves.snapshots.length === 0
      ? "当前授权序列或历史窗口内暂无可绘制数据。"
      : undefined;

  return {
    ok: true,
    ...(notice ? { notice } : {}),
    today,
    asOfDate,
    generatedAt,
    latest,
    history,
    curves,
  };
}
