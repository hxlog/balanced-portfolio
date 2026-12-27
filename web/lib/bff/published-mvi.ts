import { sql } from "drizzle-orm";
import { db } from "@/lib/db";
import { bpIndexMaster } from "@/lib/db/schema";
import { eq } from "drizzle-orm";

export const PUBLISHED_MVI_OVERLAY_CODES = ["000300", "000510", "000016", "000985"] as const;
const RANGE_YEARS: Record<string, number | null> = {
  "1y": 1,
  "3y": 3,
  "5y": 5,
  "10y": 10,
  all: null,
};

export interface PublishedMviPoint {
  as_of: string;
  mvi: number;
  valuation_score: number | null;
  risk_score: number | null;
  method_version: string;
}

export interface PublishedMviValidation {
  passed: true;
  method_version: string;
  benchmark: string;
  horizon_days: 252;
  rank_ic: number;
  icir: number;
  n: number;
  as_of: string;
  /** v2 研究证据字段（可选透传；旧记录没有这些键）。 */
  [detail: string]: unknown;
}

const MVI_VALIDATION_DETAIL_KEYS = [
  "mvi_rank_ic", "val_rank_ic", "risk_rank_ic", "risk_mdd_rank_ic",
  "mvi_icir", "val_icir", "risk_icir", "mvi_t_stat", "p_value",
  "blocks", "block_sign_consistency", "pit_basis", "pit_complete",
  "lookahead_free", "retrospective", "label_source", "legacy_weekly_labels_used",
  "stability", "weights",
] as const;

export interface PublishedMviResult {
  latest: (PublishedMviPoint & { regime: string }) | null;
  history: PublishedMviPoint[];
  validation: PublishedMviValidation | null;
  range: string;
  as_of: string | null;
  overlay: {
    index_code: string;
    name: string;
    series: Array<{ trade_date: string; close: number | null }>;
    missing: boolean;
    reason: string | null;
  } | null;
}

function toNumber(value: unknown): number | null {
  if (value === null || value === undefined || value === "") return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

function isoDate(value: unknown): string {
  if (value instanceof Date) return value.toISOString().slice(0, 10);
  return String(value).slice(0, 10);
}

function shiftYearsIso(iso: string, years: number): string {
  const [y, m, d] = iso.split("-").map(Number);
  const dt = new Date(Date.UTC(y - years, (m || 1) - 1, d || 1));
  return dt.toISOString().slice(0, 10);
}

function parseValidation(raw: unknown): PublishedMviValidation | null {
  if (!raw || typeof raw !== "object") return null;
  const v = raw as Record<string, unknown>;
  const horizon = toNumber(v.horizon_days);
  const n = toNumber(v.n);
  if (
    v.passed !== true ||
    typeof v.method_version !== "string" || !v.method_version ||
    typeof v.benchmark !== "string" || !v.benchmark ||
    typeof v.as_of !== "string" || !v.as_of ||
    horizon !== 252 ||
    n === null || n <= 0 ||
    toNumber(v.rank_ic) === null ||
    toNumber(v.icir) === null
  ) {
    return null;
  }
  const out: PublishedMviValidation = {
    passed: true,
    method_version: v.method_version,
    benchmark: v.benchmark,
    horizon_days: 252,
    rank_ic: toNumber(v.rank_ic)!,
    icir: toNumber(v.icir)!,
    n: Math.trunc(n),
    as_of: v.as_of.slice(0, 10),
  };
  for (const key of MVI_VALIDATION_DETAIL_KEYS) {
    if (key in v) out[key] = v[key];
  }
  return out;
}

function emptyResult(range: string): PublishedMviResult {
  return {
    latest: null, history: [], validation: null, overlay: null,
    range, as_of: null,
  };
}

/**
 * The single MVI read path for BFF, homepage and MCP.
 * Reads only the reviewed publication view; missing view or failed validation fails closed.
 */
export async function queryPublishedMvi(
  rangeInput?: string | null,
  overlayIndex?: string | null,
): Promise<PublishedMviResult> {
  const range =
    rangeInput && Object.prototype.hasOwnProperty.call(RANGE_YEARS, rangeInput)
      ? rangeInput
      : "5y";
  const years = RANGE_YEARS[range];

  const reg = await db.execute<{ reg: string | null }>(
    sql`SELECT to_regclass('public.bp_mvi_published')::text AS reg`,
  );
  if (!reg.rows?.[0]?.reg) return emptyResult(range);

  const head = await db.execute<{
    trade_date: string;
    method_version: string;
  }>(sql`
    SELECT trade_date::text AS trade_date, method_version
    FROM bp_mvi_published
    WHERE trade_date <= CURRENT_DATE
    ORDER BY trade_date DESC
    LIMIT 1
  `);
  const top = head.rows?.[0];
  if (!top || !top.method_version) return emptyResult(range);
  const asOf = isoDate(top.trade_date);
  const cutoff = years === null ? null : shiftYearsIso(asOf, years);

  const rowsRes = await db.execute<{
    trade_date: string;
    mvi: string;
    valuation_score: string | null;
    risk_score: string | null;
    regime: string;
    method_version: string;
    validation: unknown;
  }>(sql`
    SELECT trade_date::text AS trade_date, mvi::text AS mvi,
           valuation_score::text AS valuation_score, risk_score::text AS risk_score,
           regime, method_version, validation
    FROM bp_mvi_published
    WHERE method_version = ${top.method_version}
      AND trade_date <= ${asOf}::date
      AND (${cutoff}::date IS NULL OR trade_date >= ${cutoff}::date)
    ORDER BY trade_date DESC
    LIMIT 4096
  `);
  const rows = rowsRes.rows ?? [];
  if (rows.length === 0) return emptyResult(range);

  const validation = parseValidation(rows[0]!.validation);
  if (
    !validation ||
    validation.method_version !== rows[0]!.method_version ||
    rows.some((row) => row.method_version !== validation.method_version)
  ) {
    return emptyResult(range);
  }

  const history: PublishedMviPoint[] = rows
    .slice()
    .reverse()
    .map((row) => ({
      as_of: isoDate(row.trade_date),
      mvi: toNumber(row.mvi)!,
      valuation_score: toNumber(row.valuation_score),
      risk_score: toNumber(row.risk_score),
      method_version: row.method_version,
    }))
    .filter((p) => Number.isFinite(p.mvi));
  if (history.length !== rows.length) return emptyResult(range);

  const latest = { ...history.at(-1)!, regime: rows[0]!.regime };
  let overlay: PublishedMviResult["overlay"] = null;

  if (overlayIndex) {
    if (!PUBLISHED_MVI_OVERLAY_CODES.includes(overlayIndex as (typeof PUBLISHED_MVI_OVERLAY_CODES)[number])) {
      return { latest, history, validation, overlay: null, range, as_of: asOf };
    }
    const names = await db
      .select({ name: bpIndexMaster.name })
      .from(bpIndexMaster)
      .where(eq(bpIndexMaster.indexCode, overlayIndex))
      .limit(1);
    const startDate = history[0]?.as_of ?? cutoff ?? "2010-01-01";
    const priceRes = await db.execute<{ trade_date: string; close: string }>(sql`
      SELECT DISTINCT ON (trade_date) trade_date::text AS trade_date, close::text AS close
      FROM bp_index_quote_daily
      WHERE symbol = ${overlayIndex}
        AND adjust = 'bfq'
        AND close IS NOT NULL
        AND trade_date >= ${startDate}::date
        AND trade_date <= ${asOf}::date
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
    const series = (priceRes.rows ?? []).map((r) => ({
      trade_date: isoDate(r.trade_date),
      close: toNumber(r.close),
    }));
    overlay = {
      index_code: overlayIndex,
      name: names[0]?.name ?? overlayIndex,
      series,
      missing: series.length === 0,
      reason: series.length === 0 ? "no_price_data_for_overlay" : null,
    };
  }

  return { latest, history, validation, overlay, range, as_of: asOf };
}
