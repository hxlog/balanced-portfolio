/** Browser requests are restricted to same-origin, read-only valuation routes. */
import { z } from "zod";
import { mapIndexRow, mapValuationHistory } from "./valuation-api-map";
import type {
  BandHistories,
  BroadProxyCard,
  IndexQuoteRow,
  MviInfo,
  MviPoint,
  PercentileWindow,
  ValuationHistory,
  ValuationMetric,
} from "./valuation-types";

export const VALUATION_BASE_PATH = "/api/bff/valuation";
export const VALUATION_SNAPSHOT_PATH = VALUATION_BASE_PATH + "/snapshot";
export const MVI_PATH = VALUATION_BASE_PATH + "/mvi";

/** 首页 Valuation Band 的指数选择器（4 只）。 */
export const BAND_INDEX_OPTIONS = [
  { code: "000300", name: "沪深300" },
  { code: "000510", name: "中证A500" },
  { code: "000016", name: "上证50" },
  { code: "000985", name: "中证全指" },
] as const;

export const DEFAULT_BAND_INDEX = BAND_INDEX_OPTIONS[0].code;

export const MVI_OVERLAY_INDEX_OPTIONS = BAND_INDEX_OPTIONS;

export const DEFAULT_MVI_OVERLAY_INDEX = MVI_OVERLAY_INDEX_OPTIONS[0].code;

/** 首页代表性宽基卡顺序（与后端 _BROAD_PROXY_CODES 一致）。 */
export const PROXY_CODES = ["000016", "000300", "000510", "000905", "000852"] as const;

const BAND_METRICS: readonly ValuationMetric[] = ["pe_ttm", "pb", "dividend_yield_ttm", "erp"];

/** 估值快照（含来源标记，便于排查降级）。 */
export interface IndexSnapshot {
  rows: IndexQuoteRow[];
  asOf: string | null;
  updatedAt: string | null;
  source: "v1" | "legacy";
}

function num(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim() !== "" && Number.isFinite(Number(value))) {
    return Number(value);
  }
  return null;
}

function str(value: unknown): string | null {
  return typeof value === "string" && value.trim() !== "" ? value.trim() : null;
}

function dateOnly(value: unknown): string | null {
  const text = str(value);
  if (!text) return null;
  return /^\d{4}-\d{2}-\d{2}/.test(text) ? text.slice(0, 10) : null;
}

function payloadData(raw: unknown): unknown | null {
  if (!raw || typeof raw !== "object") return null;
  const record = raw as Record<string, unknown>;
  return "data" in record ? record.data : raw;
}

function payloadMeta(raw: unknown): Record<string, unknown> {
  if (!raw || typeof raw !== "object") return {};
  const meta = (raw as Record<string, unknown>).meta;
  return meta && typeof meta === "object" ? (meta as Record<string, unknown>) : {};
}

/** 单次请求超时：避免网络挂起时图表永久停在骨架（失败按 null 走空态/错误态）。 */
export const CLIENT_REQUEST_TIMEOUT_MS = 15_000;

function requestSignal(signal?: AbortSignal): AbortSignal {
  const timeout = AbortSignal.timeout(CLIENT_REQUEST_TIMEOUT_MS);
  return signal ? AbortSignal.any([signal, timeout]) : timeout;
}

async function getJson(path: string, signal?: AbortSignal): Promise<unknown | null> {
  try {
    const response = await fetch(path, { signal: requestSignal(signal), cache: "no-store" });
    if (!response.ok) return null;
    return await response.json();
  } catch {
    return null;
  }
}

/** 估值快照响应 -> IndexSnapshot（列表行复用唯一的 mapIndexRow 映射）。 */
export function mapIndexSnapshot(
  raw: unknown,
  source: "v1" | "legacy" = "v1",
): IndexSnapshot | null {
  const data = payloadData(raw);
  if (!Array.isArray(data)) return null;
  const rows = data
    .map((item) => (item && typeof item === "object" ? mapIndexRow(item as Record<string, unknown>) : null))
    .filter((row): row is IndexQuoteRow => row !== null && row.index_code !== "");
  if (rows.length === 0) return null;
  const meta = payloadMeta(raw);
  const asOfCandidates = rows.map((row) => row.trade_date).filter(Boolean);
  const updatedCandidates = rows
    .map((row) => {
      const value = (row as unknown as Record<string, unknown>).updated_at;
      return typeof value === "string" ? value : null;
    })
    .filter((value): value is string => Boolean(value));
  return {
    rows,
    asOf:
      dateOnly(meta.as_of) ??
      (asOfCandidates.length ? asOfCandidates.slice().sort().at(-1)! : null),
    updatedAt:
      str(meta.updated_at) ??
      str(meta.generated_at) ??
      (updatedCandidates.length ? updatedCandidates.slice().sort().at(-1)! : null),
    source,
  };
}

export async function fetchIndexSnapshot(options: {
  window: PercentileWindow;
  metric?: ValuationMetric;
  signal?: AbortSignal;
}): Promise<IndexSnapshot | null> {
  const payload = await getJson(VALUATION_SNAPSHOT_PATH + "?window=" + options.window, options.signal);
  const meta = payloadMeta(payload);
  if (meta.window && meta.window !== options.window) return null;
  return mapIndexSnapshot(payload);
}

/** All four metrics arrive on one date axis. A missing metric does not erase its neighbours. */
export function mapBandHistories(code: string, window: PercentileWindow, raw: unknown): BandHistories {
  const data = payloadData(raw) as Record<string, unknown> | null;
  const meta = payloadMeta(raw);
  if (!data || !Array.isArray(data.series) || meta.index_code !== code || meta.window !== window) return {};
  const histories: BandHistories = {};
  for (const metric of BAND_METRICS) {
    const series = data.series.flatMap((point: Record<string, unknown> | null) => {
      const trade_date = dateOnly(point?.trade_date);
      if (!point || !trade_date || num(point[metric]) == null) return [];
      return [{ trade_date, value: point[metric], close: point.close }];
    });
    const stats = (data.stats as Record<string, unknown> | null)?.[metric] ?? null;
    const history = mapValuationHistory(code, { data: { series, stats } }, metric, window);
    if (history.series.length > 0 || history.stats) {
      histories[metric] = { ...history, truncated: meta.truncated === true };
    }
  }
  return histories;
}

export async function fetchBandHistories(
  code: string,
  window: PercentileWindow,
  signal?: AbortSignal,
): Promise<BandHistories> {
  const path = VALUATION_BASE_PATH + "/" + encodeURIComponent(code) + "/bands?window=" + window;
  return mapBandHistories(code, window, await getJson(path, signal));
}

export async function fetchIndexHistory(
  code: string,
  metric: ValuationMetric,
  window: PercentileWindow,
  signal?: AbortSignal,
): Promise<ValuationHistory | null> {
  return (await fetchBandHistories(code, window, signal))[metric] ?? null;
}

const score = z.number().min(0).max(100);
const publishedPoint = z.object({
  as_of: z.iso.date(),
  method_version: z.string().trim().min(1).max(100),
  mvi: score,
  valuation_score: score.nullable(),
  risk_score: score.nullable(),
});
const stabilityBlock = z.object({
  blocks: z.number().int().nullish(),
  mvi_mean_ic: z.number().nullish(),
  valuation_mean_ic: z.number().nullish(),
  risk_mean_ic: z.number().nullish(),
  risk_mdd_mean_ic: z.number().nullish(),
});
const mviWeights = z.object({
  mvi_valuation_weight: z.number().nullish(),
  mvi_risk_weight: z.number().nullish(),
  valuation_metric: z.string().nullish(),
  valuation_source: z.string().nullish(),
  valuation_window: z.number().nullish(),
  ma_window: z.number().nullish(),
  ret_days: z.number().nullish(),
  risk_window: z.number().nullish(),
});
const publication = z.object({
  latest: publishedPoint.extend({ regime: z.string().max(100) }),
  history: z.array(publishedPoint).min(1).max(4096),
  validation: z.object({
    passed: z.literal(true),
    method_version: z.string().min(1),
    benchmark: z.string().min(1).max(32),
    horizon_days: z.literal(252),
    rank_ic: z.number().min(-1).max(1),
    icir: z.number(),
    n: z.number().int().positive(),
    as_of: z.iso.date(),
    // v2 研究证据（可选；旧记录没有这些键，不补 0）。
    mvi_rank_ic: z.number().min(-1).max(1).nullish(),
    val_rank_ic: z.number().min(-1).max(1).nullish(),
    risk_rank_ic: z.number().min(-1).max(1).nullish(),
    risk_mdd_rank_ic: z.number().min(-1).max(1).nullish(),
    mvi_icir: z.number().nullish(),
    val_icir: z.number().nullish(),
    risk_icir: z.number().nullish(),
    mvi_t_stat: z.number().nullish(),
    p_value: z.number().nullish(),
    blocks: z.number().int().nullish(),
    block_sign_consistency: z.number().nullish(),
    pit_basis: z.string().max(64).nullish(),
    pit_complete: z.boolean().nullish(),
    lookahead_free: z.boolean().nullish(),
    retrospective: z.boolean().nullish(),
    label_source: z.string().max(200).nullish(),
    legacy_weekly_labels_used: z.boolean().nullish(),
    stability: z
      .object({
        early: stabilityBlock.nullish(),
        recent: stabilityBlock.nullish(),
        split_year: z.number().int().nullish(),
      })
      .nullish(),
    weights: mviWeights.nullish(),
  }),
  overlay: z.object({
    index_code: z.string().max(32),
    name: z.string().max(100),
    series: z.array(z.object({ trade_date: z.iso.date(), close: z.number().nullable() })).max(4096),
    missing: z.boolean().optional(),
  }).nullish(),
});

/** The publication gate applies to browser, SSR and token-authorized responses alike. */
export function publishedMvi(raw: unknown) {
  const parsed = publication.safeParse(payloadData(raw));
  if (!parsed.success) return null;
  const { latest, validation, history } = parsed.data;
  if (latest.method_version !== validation.method_version) return null;
  if (history.some((point, i) => point.method_version !== validation.method_version ||
    (i > 0 && point.as_of <= history[i - 1].as_of))) return null;
  const last = history.at(-1)!;
  return last.as_of === latest.as_of && last.mvi === latest.mvi ? parsed.data : null;
}

export function mapMviPayload(raw: unknown): MviInfo | null {
  const data = publishedMvi(raw);
  if (!data) return null;
  return {
    latest: data.latest,
    validation: data.validation,
    history: data.history.map((point) => ({ ...point, risk: point.risk_score })),
  };
}

export async function fetchMvi(
  range: PercentileWindow = "3y",
  signal?: AbortSignal,
): Promise<MviInfo | null> {
  return mapMviPayload(await getJson(MVI_PATH + "?range=" + range, signal));
}

export interface MviOverlay {
  code: string;
  name: string;
  series: { date: string; close: number }[];
  mvi: MviPoint[];
  missing: boolean;
}

export function mapMviOverlay(raw: unknown): MviOverlay | null {
  const data = publishedMvi(raw);
  if (!data?.overlay) return null;
  const { index_code: code, name, series, missing } = data.overlay;
  const points = series.flatMap((p) => p.close != null && p.close > 0 ? [{ date: p.trade_date, close: p.close }] : []);
  if (!points.length && !missing) return null;
  return {
    code, name, series: points, missing: Boolean(missing),
    mvi: data.history.map((p) => ({ ...p, risk: p.risk_score })),
  };
}

export async function fetchMviOverlay(
  code: string,
  signal?: AbortSignal,
): Promise<MviOverlay | null> {
  const params = new URLSearchParams({ index: code, range: "3y" });
  const result = mapMviOverlay(await getJson(MVI_PATH + "?" + params, signal));
  return result?.code === code ? result : null;
}

/** 由估值快照行推导首页代表性宽基卡（省掉一次 overview 请求）。 */
export function deriveProxyCards(
  rows: readonly IndexQuoteRow[],
  window: PercentileWindow,
): BroadProxyCard[] {
  const byCode = new Map(rows.map((row) => [row.index_code, row]));
  const cards: BroadProxyCard[] = [];
  for (const code of PROXY_CODES) {
    const row = byCode.get(code);
    if (!row) continue;
    cards.push({
      index_code: row.index_code,
      name: row.name,
      industry: row.industry ?? null,
      trade_date: row.trade_date,
      pe: row.pe_ttm,
      pe_percentile: row.pe_percentile,
      pb: row.pb,
      pb_percentile: row.pb_percentile,
      dividend_yield_pct: row.dividend_yield_pct,
      risk_premium_pct: row.risk_premium_pct,
      window,
    });
  }
  return cards;
}
