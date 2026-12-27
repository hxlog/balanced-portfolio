import { z } from "zod";
import * as dbModule from "@/lib/db";

export interface McpToolDefinition {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
}

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const ISO_TS_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?Z$/;
const MAX_DATE_SPAN_DAYS = 1095;
const MAX_ROWS = 500;
const RISK_CAP = 505;
const QUERY_TIMEOUT_MS = 7500;
const SEARCH_MAX = 20;

// 加密货币行情后续放入独立模块；此处仅保留延后钩子，不暴露工具或查询。
export const MCP_DEFERRED_CRYPTO_SYMBOLS = ["BTCUSDT", "ETHUSDT"] as const;

/*
public.bp_source_policy 精确 dataset/source 键（allow_mcp=true 且 reviewed_at IS NOT NULL，默认拒绝；
种子见 ddl/102_mcp_source_onboarding.sql）：
stock_master/bp_stock_master
stock_quote/{tencent_qt,sina_kline,tencent_kline,sina_hk_kline,tencent_hk_kline,
             tencent_hk_kline:ratio,sina_hk_kline:anchored,em_kline,em_kline:anchored}
etf_master/{sina_fund_list}
etf_quote/{tencent_qt,tencent_etf_kline,sina_etf_kline,sina_etf_kline:factor,
           tencent_etf_kline:ratio,em_kline}
fund_master/bp_fund_master
fund_nav/{em_rankhandler,em_lsjz,em_pingzhongdata}
fund_performance/bp_fund_performance
fund_tracking/<ads.fund_tracking_latest.benchmark_source>（csindex_perf）
index_master/bp_index_master
index_quote/{csindex_perf,cni_index,cn_index_em,cn_index_sina,cn_index_tx}（显式排除 cn_index_xueqiu）
index_valuation/<bp_index_valuation_latest.calc_src>（pingan_index,csindex_value,csindex_perf）
cffex_futures/cffex
cffex_basis/cffex
macro_rates/{treasury,real,cn,cn2,gz,sofr,liquidity,derived}
mvi_published/bp_mvi_published
*/

type Row = Record<string, unknown>;
type QueryPool = {
  query: (text: string, values?: unknown[]) => Promise<{ rows?: unknown[] }>;
};

function num(v: unknown): number | null {
  if (v === null || v === undefined || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function str(v: unknown): string | null {
  return typeof v === "string" && v.length > 0 ? v : null;
}

function isoDate(v: unknown): string | null {
  if (!v) return null;
  if (v instanceof Date) return v.toISOString().slice(0, 10);
  const s = String(v);
  return s.length >= 10 ? s.slice(0, 10) : null;
}

function isoDateTime(v: unknown): string | null {
  if (!v) return null;
  if (v instanceof Date) return v.toISOString();
  const ms = Date.parse(String(v));
  return Number.isFinite(ms) ? new Date(ms).toISOString() : null;
}

function todayIso(): string {
  return new Date().toISOString().slice(0, 10);
}

function isIsoDate(s: string): boolean {
  if (!ISO_DATE_RE.test(s)) return false;
  const ms = Date.parse(`${s}T00:00:00Z`);
  return Number.isFinite(ms) && new Date(ms).toISOString().slice(0, 10) === s;
}

function isFutureDate(s: string): boolean {
  return s > todayIso();
}

function isValidTimestamp(s: string): boolean {
  if (!ISO_TS_RE.test(s)) return false;
  const ms = Date.parse(s);
  return Number.isFinite(ms);
}

export function clampDateWindow3Y(
  startInput?: string | null,
  endInput?: string | null,
): { start: string; end: string } {
  const today = new Date().toISOString().slice(0, 10);
  const end = endInput && ISO_DATE_RE.test(endInput) ? endInput : today;
  const endMs = Date.parse(`${end}T00:00:00Z`);
  const minAllowedMs = endMs - MAX_DATE_SPAN_DAYS * 86_400_000;
  const defaultStartMs = endMs - 365 * 86_400_000;
  let startMs =
    startInput && ISO_DATE_RE.test(startInput)
      ? Date.parse(`${startInput}T00:00:00Z`)
      : defaultStartMs;
  if (!Number.isFinite(startMs) || startMs < minAllowedMs) startMs = minAllowedMs;
  if (startMs > endMs) startMs = defaultStartMs;
  return {
    start: new Date(startMs).toISOString().slice(0, 10),
    end,
  };
}

export function computeSampleVolAndBeta(
  assetPairs: Array<{ date: string; close: number }>,
  benchPairs: Array<{ date: string; close: number }>,
  window: number,
): {
  vol_ann_pct: number | null;
  beta: number | null;
  obs: number;
  as_of: string | null;
} {
  const benchMap = new Map<string, number>();
  for (const b of benchPairs) {
    if (b.close > 0) benchMap.set(b.date, b.close);
  }
  const aligned: Array<{ date: string; a: number; b: number }> = [];
  for (const a of assetPairs) {
    const bc = benchMap.get(a.date);
    if (a.close > 0 && bc && bc > 0) {
      aligned.push({ date: a.date, a: a.close, b: bc });
    }
  }
  if (aligned.length < 3) {
    return {
      vol_ann_pct: null,
      beta: null,
      obs: 0,
      as_of: aligned.at(-1)?.date ?? null,
    };
  }
  const sliced = aligned.slice(-(window + 1));
  const ra: number[] = [];
  const rb: number[] = [];
  for (let i = 1; i < sliced.length; i += 1) {
    ra.push(sliced[i]!.a / sliced[i - 1]!.a - 1);
    rb.push(sliced[i]!.b / sliced[i - 1]!.b - 1);
  }
  const n = ra.length;
  if (n < 2) {
    return {
      vol_ann_pct: null,
      beta: null,
      obs: n,
      as_of: sliced.at(-1)?.date ?? null,
    };
  }
  const meanA = ra.reduce((s, x) => s + x, 0) / n;
  const meanB = rb.reduce((s, x) => s + x, 0) / n;
  let varA = 0;
  let varB = 0;
  let cov = 0;
  for (let i = 0; i < n; i += 1) {
    const da = ra[i]! - meanA;
    const dbv = rb[i]! - meanB;
    varA += da * da;
    varB += dbv * dbv;
    cov += da * dbv;
  }
  varA /= n - 1;
  varB /= n - 1;
  cov /= n - 1;
  const volAnn = Math.sqrt(varA) * Math.sqrt(252) * 100;
  const beta = varB > 1e-12 ? cov / varB : null;
  return {
    vol_ann_pct: Number(volAnn.toFixed(4)),
    beta: beta !== null ? Number(beta.toFixed(4)) : null,
    obs: n,
    as_of: sliced.at(-1)?.date ?? null,
  };
}

async function queryRows<T = Row>(
  text: string,
  values: unknown[] = [],
  cap = MAX_ROWS,
): Promise<T[]> {
  const p = (dbModule as unknown as { pool?: QueryPool }).pool;
  if (!p || typeof p.query !== "function") throw new Error("数据服务不可用");
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    const result = await Promise.race([
      p.query(text, values),
      new Promise<never>((_, reject) => {
        timer = setTimeout(() => reject(new Error("timeout")), QUERY_TIMEOUT_MS);
      }),
    ]);
    const rows = Array.isArray(result?.rows) ? result.rows : [];
    if (rows.length > cap) throw new Error("cap");
    return rows as T[];
  } catch {
    throw new Error("数据查询失败");
  } finally {
    if (timer) clearTimeout(timer);
  }
}

async function requireSources(dataset: string): Promise<string[]> {
  const rows = await queryRows<{ source?: unknown }>(
    `SELECT source FROM public.bp_source_policy
     WHERE dataset = $1 AND allow_mcp = true AND reviewed_at IS NOT NULL
     ORDER BY source`,
    [dataset],
    50,
  );
  const sources = rows
    .map((r) => str(r.source))
    .filter((s): s is string => s !== null);
  if (sources.length === 0) throw new Error(`未授权数据集 ${dataset}`);
  return sources;
}

async function requireExact(dataset: string, source: string): Promise<void> {
  const rows = await queryRows<{ ok?: unknown }>(
    `SELECT 1 AS ok FROM public.bp_source_policy
     WHERE dataset = $1 AND source = $2
       AND allow_mcp = true AND reviewed_at IS NOT NULL
     LIMIT 1`,
    [dataset, source],
    1,
  );
  if (rows.length === 0) throw new Error(`未授权数据源 ${dataset}/${source}`);
}

function meta(
  tool: string,
  timezone: string,
  units: Record<string, string>,
  observations: number,
  missing: number,
  sources: Array<string | null | undefined>,
  dates: Array<string | null | undefined>,
  extra: Record<string, unknown> = {},
) {
  const src = Array.from(
    new Set(sources.filter((s): s is string => typeof s === "string" && s.length > 0)),
  );
  const cov = dates
    .filter((d): d is string => typeof d === "string" && d.length > 0)
    .sort();
  return {
    tool,
    timezone,
    units,
    coverage: { start_date: cov[0] ?? null, end_date: cov.at(-1) ?? null },
    observations,
    missing,
    sources: src,
    ...extra,
  };
}

// 同一 (symbol, trade_date) 可能同时存在多源行：按来源优先级「按日择优」拼接，保证跨源连续。
// v3 口径：bfq 为原始价、跨源一致（实测 sina_kline/tencent_kline/tencent_qt 重叠日收盘 0 差异）；
// hfq 回退源（:anchored / :factor / :ratio）已按锚定源基准重锚，同尺度可比；锚定源始终排在派生源前。
// 不按 bp_data_source.is_backup 排除：v3 的 bfq/hfq 历史分区间落在不同 source
// （如 600519 bfq: sina_kline →2026-11-13、tencent_qt 2026-11-16→），排除回退/历史源会丢历史。
const STOCK_PRIORITY = `CASE q.source
  WHEN 'tencent_qt' THEN 0
  WHEN 'tencent_hk_kline' THEN 0
  WHEN 'sina_kline' THEN 1
  WHEN 'sina_hk_kline' THEN 1
  WHEN 'tencent_etf_kline' THEN 1
  WHEN 'tencent_kline' THEN 2
  WHEN 'sina_etf_kline' THEN 2
  WHEN 'sina_etf_kline:factor' THEN 3
  WHEN 'tencent_etf_kline:ratio' THEN 4
  WHEN 'tencent_hk_kline:ratio' THEN 4
  WHEN 'sina_hk_kline:anchored' THEN 5
  WHEN 'em_kline' THEN 6
  WHEN 'em_kline:anchored' THEN 6
  ELSE 9 END`;
const INDEX_PRIORITY = `CASE q.source
  WHEN 'csindex_perf' THEN 0 WHEN 'cni_index' THEN 1 WHEN 'cn_index_em' THEN 2
  WHEN 'cn_index_sina' THEN 3 WHEN 'cn_index_tx' THEN 4 ELSE 9 END`;

function distinctSources(rows: Array<{ source?: string | null }>): string[] {
  return Array.from(
    new Set(
      rows
        .map((r) => r.source)
        .filter((s): s is string => typeof s === "string" && s.length > 0),
    ),
  );
}

async function resolveIndexCode(code: string): Promise<string> {
  const rows = await queryRows<{ canonical_code?: unknown }>(
    `SELECT canonical_code FROM public.bp_index_alias WHERE alias_code = $1 LIMIT 1`,
    [code],
    1,
  );
  return str(rows[0]?.canonical_code) ?? code;
}

async function getIndexMaster(code: string): Promise<Row | null> {
  const rows = await queryRows<Row>(
    `SELECT index_code, name, short_name, market, index_type, publisher, base_date::text AS base_date, status
     FROM public.bp_index_master
     WHERE index_code = $1 AND is_active = true AND status = 'active'
     LIMIT 1`,
    [code],
    1,
  );
  return rows[0] ?? null;
}

async function fetchStockQuotes(
  symbol: string,
  adjust: string,
  start: string,
  end: string,
  allowed: string[],
  limit: number,
) {
  const rows = await queryRows<Row>(
    `WITH ranked AS (
       SELECT q.trade_date, q.source, q.open, q.high, q.low, q.close,
              q.volume, q.amount, q.pct_change,
              ROW_NUMBER() OVER (
                PARTITION BY q.trade_date ORDER BY ${STOCK_PRIORITY}, q.source
              ) AS rn
       FROM public.bp_stock_quote_daily q
       JOIN public.bp_data_source d ON d.code = q.source
       WHERE q.symbol = $1 AND q.adjust = $2
         AND q.trade_date BETWEEN $3::date AND $4::date
         AND q.source = ANY($5::text[]) AND q.source <> 'cn_index_xueqiu'
         AND d.is_enabled
     )
     SELECT trade_date::text AS trade_date, source, open, high, low, close,
            volume, amount, pct_change
     FROM ranked
     WHERE rn = 1
     ORDER BY trade_date DESC
     LIMIT $6`,
    [symbol, adjust, start, end, allowed, limit],
    limit,
  );
  const quotes = rows
    .slice()
    .reverse()
    .map((r) => ({
      trade_date: isoDate(r.trade_date),
      source: str(r.source),
      open: num(r.open),
      high: num(r.high),
      low: num(r.low),
      close: num(r.close),
      volume: num(r.volume),
      amount: num(r.amount),
      pct_change: num(r.pct_change),
    }));
  return { quotes, source: str(rows[0]?.source), sources: distinctSources(quotes) };
}

async function fetchStockSeries(
  symbol: string,
  adjust: string,
  allowed: string[],
  cap: number,
) {
  const rows = await queryRows<Row>(
    `WITH ranked AS (
       SELECT q.trade_date, q.close, q.source,
              ROW_NUMBER() OVER (
                PARTITION BY q.trade_date ORDER BY ${STOCK_PRIORITY}, q.source
              ) AS rn
       FROM public.bp_stock_quote_daily q
       JOIN public.bp_data_source d ON d.code = q.source
       WHERE q.symbol = $1 AND q.adjust = $2 AND q.close IS NOT NULL
         AND q.source = ANY($3::text[]) AND q.source <> 'cn_index_xueqiu'
         AND d.is_enabled
     )
     SELECT trade_date::text AS trade_date, close, source
     FROM ranked
     WHERE rn = 1
     ORDER BY trade_date DESC
     LIMIT $4`,
    [symbol, adjust, allowed, cap],
    cap,
  );
  const points = rows
    .slice()
    .reverse()
    .map((r) => ({ date: isoDate(r.trade_date) ?? "", close: num(r.close), source: str(r.source) }))
    .filter((p): p is { date: string; close: number; source: string | null } => p.date.length > 0 && p.close !== null && p.close > 0);
  return {
    points: points.map((p) => ({ date: p.date, close: p.close })),
    source: str(rows[0]?.source),
    sources: distinctSources(points),
  };
}

async function fetchIndexSeries(symbol: string, allowed: string[], cap: number) {
  const rows = await queryRows<Row>(
    `WITH ranked AS (
       SELECT q.trade_date, q.close, q.source,
              ROW_NUMBER() OVER (
                PARTITION BY q.trade_date ORDER BY ${INDEX_PRIORITY}, q.source
              ) AS rn
       FROM public.bp_index_quote_daily q
       JOIN public.bp_data_source d ON d.code = q.source
       WHERE q.symbol = $1 AND q.adjust = 'bfq' AND q.close IS NOT NULL
         AND q.source = ANY($2::text[]) AND q.source <> 'cn_index_xueqiu'
         AND d.is_enabled
     )
     SELECT trade_date::text AS trade_date, close, source
     FROM ranked
     WHERE rn = 1
     ORDER BY trade_date DESC
     LIMIT $3`,
    [symbol, allowed, cap],
    cap,
  );
  const points = rows
    .slice()
    .reverse()
    .map((r) => ({ date: isoDate(r.trade_date) ?? "", close: num(r.close), source: str(r.source) }))
    .filter((p): p is { date: string; close: number; source: string | null } => p.date.length > 0 && p.close !== null && p.close > 0);
  return {
    points: points.map((p) => ({ date: p.date, close: p.close })),
    source: str(rows[0]?.source),
    sources: distinctSources(points),
  };
}

async function fetchIndexLevels(
  code: string,
  start: string,
  end: string,
  allowed: string[],
  limit: number,
) {
  const rows = await queryRows<Row>(
    `WITH ranked AS (
       SELECT q.trade_date, q.source, q.open, q.high, q.low, q.close,
              q.volume, q.amount, q.pct_change, q.turnover_rate,
              ROW_NUMBER() OVER (
                PARTITION BY q.trade_date ORDER BY ${INDEX_PRIORITY}, q.source
              ) AS rn
       FROM public.bp_index_quote_daily q
       JOIN public.bp_data_source d ON d.code = q.source
       WHERE q.symbol = $1 AND q.adjust = 'bfq'
         AND q.trade_date BETWEEN $2::date AND $3::date
         AND q.source = ANY($4::text[]) AND q.source <> 'cn_index_xueqiu'
         AND d.is_enabled
     )
     SELECT trade_date::text AS trade_date, source, open, high, low, close,
            volume, amount, pct_change, turnover_rate
     FROM ranked
     WHERE rn = 1
     ORDER BY trade_date DESC
     LIMIT $5`,
    [code, start, end, allowed, limit],
    limit,
  );
  const levels = rows
    .slice()
    .reverse()
    .map((r) => ({
      trade_date: isoDate(r.trade_date),
      source: str(r.source),
      open: num(r.open),
      high: num(r.high),
      low: num(r.low),
      close: num(r.close),
      volume: num(r.volume),
      amount: num(r.amount),
      pct_change: num(r.pct_change),
      turnover_rate: num(r.turnover_rate),
    }));
  return { levels, source: str(rows[0]?.source), sources: distinctSources(levels) };
}

async function fetchEtfQuotes(
  etfCode: string,
  adjust: string,
  start: string,
  end: string,
  allowed: string[],
  limit: number,
) {
  const rows = await queryRows<Row>(
    `WITH ranked AS (
       SELECT q.trade_date, q.source, q.open, q.high, q.low, q.close,
              q.volume, q.amount, q.pct_change,
              ROW_NUMBER() OVER (
                PARTITION BY q.trade_date ORDER BY ${STOCK_PRIORITY}, q.source
              ) AS rn
       FROM public.bp_etf_quote_daily q
       JOIN public.bp_data_source d ON d.code = q.source
       WHERE q.etf_code = $1 AND q.adjust = $2
         AND q.trade_date BETWEEN $3::date AND $4::date
         AND q.source = ANY($5::text[]) AND q.source <> 'cn_index_xueqiu'
         AND d.is_enabled
     )
     SELECT trade_date::text AS trade_date, source, open, high, low, close,
            volume, amount, pct_change
     FROM ranked
     WHERE rn = 1
     ORDER BY trade_date DESC
     LIMIT $6`,
    [etfCode, adjust, start, end, allowed, limit],
    limit,
  );
  const quotes = rows
    .slice()
    .reverse()
    .map((r) => ({
      trade_date: isoDate(r.trade_date),
      source: str(r.source),
      open: num(r.open),
      high: num(r.high),
      low: num(r.low),
      close: num(r.close),
      volume: num(r.volume),
      amount: num(r.amount),
      pct_change: num(r.pct_change),
    }));
  return { quotes, source: str(rows[0]?.source), sources: distinctSources(quotes) };
}

async function fetchFundNav(
  fundCode: string,
  start: string,
  end: string,
  allowed: string[],
  limit: number,
) {
  // bp_fund_nav_daily 主键 (fund_code, trade_date)：每日仅一行（source 随写入更新），无需按日择优。
  const rows = await queryRows<Row>(
    `SELECT q.trade_date::text AS trade_date, q.nav, q.acc_nav, q.source
     FROM public.bp_fund_nav_daily q
     JOIN public.bp_data_source d ON d.code = q.source
     WHERE q.fund_code = $1 AND q.trade_date BETWEEN $2::date AND $3::date
       AND q.source = ANY($4::text[]) AND d.is_enabled
     ORDER BY q.trade_date DESC
     LIMIT $5`,
    [fundCode, start, end, allowed, limit],
    limit,
  );
  const nav = rows
    .slice()
    .reverse()
    .map((r) => ({
      trade_date: isoDate(r.trade_date),
      nav: num(r.nav),
      acc_nav: num(r.acc_nav),
      source: str(r.source),
    }));
  return { nav, source: str(rows[0]?.source), sources: distinctSources(nav) };
}

const stockCodeField = z.string().regex(/^\d{6}$/, "代码须为6位数字");
const dateField = z
  .string()
  .refine(isIsoDate, "日期须为有效的 YYYY-MM-DD")
  .refine((s) => !isFutureDate(s), "日期不得晚于今日")
  .optional();

function dateRangeRefine(v: unknown, ctx: z.RefinementCtx) {
  const x = v as { start_date?: string; end_date?: string };
  const end = x.end_date ?? todayIso();
  const endMs = Date.parse(`${end}T00:00:00Z`);
  if (!Number.isFinite(endMs)) return;
  const start = x.start_date
    ? x.start_date
    : new Date(endMs - 365 * 86_400_000).toISOString().slice(0, 10);
  const startMs = Date.parse(`${start}T00:00:00Z`);
  if (!Number.isFinite(startMs)) return;
  if (start > end) ctx.addIssue({ code: "custom", message: "起始日不能晚于截止日" });
  else if (endMs - startMs > MAX_DATE_SPAN_DAYS * 86_400_000) {
    ctx.addIssue({ code: "custom", message: "日期范围最多3年" });
  }
}

const range = <T extends z.ZodType>(schema: T) => schema.superRefine(dateRangeRefine);
const limitField = (max = MAX_ROWS, def = 250) =>
  z.number().int().min(1).max(max).default(def);
const searchLimitField = limitField(SEARCH_MAX, 15);

const SearchASharesSchema = z
  .object({
    q: z.string().trim().min(1).max(50).optional(),
    industry: z.string().trim().min(1).max(40).optional(),
    include_delisted: z.boolean().default(false),
    limit: searchLimitField,
  })
  .strict()
  .superRefine((v, ctx) => {
    if (!v.q && !v.industry) ctx.addIssue({ code: "custom", message: "q 或 industry 至少填写一个" });
  });

const GetAShareQuotesSchema = range(
  z
    .object({
      symbol: stockCodeField,
      adjust: z.enum(["bfq", "hfq"]).default("bfq"),
      start_date: dateField,
      end_date: dateField,
      limit: limitField(),
    })
    .strict(),
);

const GetAShareRiskSchema = z
  .object({
    symbol: stockCodeField,
    window: z.number().int().min(60).max(504).default(252),
  })
  .strict();

const SearchIndicesSchema = z
  .object({
    q: z.string().trim().min(1).max(50).optional(),
    index_type: z.string().trim().min(1).max(30).optional(),
    only_with_valuation: z.boolean().default(true),
    limit: searchLimitField,
  })
  .strict()
  .superRefine((v, ctx) => {
    if (!v.q && !v.index_type) {
      ctx.addIssue({ code: "custom", message: "q 或 index_type 至少填写一个" });
    }
  });

const GetIndexValuationSchema = range(
  z
    .object({
      index_code: stockCodeField,
      metric: z.enum(["pe_ttm", "pb", "dividend_yield_ttm", "erp"]).default("pe_ttm"),
      window: z.enum(["1y", "3y", "5y", "10y", "all"]).default("5y"),
      start_date: dateField,
      end_date: dateField,
      limit: limitField(),
    })
    .strict(),
);

const GetMarketMviSchema = z
  .object({ days: z.number().int().min(1).max(252).default(90) })
  .strict();

const SearchMutualFundsSchema = z
  .object({
    q: z.string().trim().min(1).max(50),
    is_etf: z.boolean().optional(),
    limit: searchLimitField,
  })
  .strict();

const GetFundNavSchema = range(
  z
    .object({
      fund_code: stockCodeField,
      start_date: dateField,
      end_date: dateField,
      limit: limitField(),
    })
    .strict(),
);

const SearchEtfsSchema = z
  .object({
    q: z.string().trim().min(1).max(50).optional(),
    category: z.string().trim().min(1).max(30).optional(),
    limit: searchLimitField,
  })
  .strict()
  .superRefine((v, ctx) => {
    if (!v.q && !v.category) ctx.addIssue({ code: "custom", message: "q 或 category 至少填写一个" });
  });

const GetEtfQuotesSchema = range(
  z
    .object({
      etf_code: stockCodeField,
      adjust: z.enum(["bfq", "hfq"]).default("bfq"),
      start_date: dateField,
      end_date: dateField,
      limit: limitField(),
    })
    .strict(),
);

const GetIndexLevelsSchema = range(
  z
    .object({
      index_code: stockCodeField,
      start_date: dateField,
      end_date: dateField,
      limit: limitField(),
    })
    .strict(),
);

const CFFEX_CONTRACT_RE = /^(IF|IC|IH|IM)\d{4}$/;
const cffexVariety = z.enum(["IF", "IC", "IH", "IM"]);

const GetCffexFuturesSchema = range(
  z
    .object({
      contract: z.string().regex(CFFEX_CONTRACT_RE, "合约须为 IF/IC/IH/IM + 4位年月"),
      start_date: dateField,
      end_date: dateField,
      limit: limitField(),
    })
    .strict(),
);

const GetCffexBasisSchema = range(
  z
    .object({
      variety: cffexVariety,
      contract_symbol: z.string().regex(CFFEX_CONTRACT_RE, "合约须为 IF/IC/IH/IM + 4位年月").optional(),
      start_date: dateField,
      end_date: dateField,
      limit: limitField(),
    })
    .strict()
    .superRefine((v, ctx) => {
      if (v.contract_symbol && !v.contract_symbol.startsWith(v.variety)) {
        ctx.addIssue({ code: "custom", message: "contract_symbol 与 variety 不一致" });
      }
    }),
);

const MACRO_SERIES = [
  "us_10y_yield",
  "us_2y_yield",
  "cn_10y_yield",
  "cn_2y_yield",
  "cn_3y_yield",
  "cn_aaa_3y_yield",
  "us_10y_real_yield",
  "sofr",
  "us_10y_2y_spread",
  "cn_10y_2y_spread",
  "cn_us_10y_spread",
  "cn_aaa_3y_spread_bp",
  "us_10y_breakeven",
] as const;

const GetMacroRatesSchema = range(
  z
    .object({
      series_code: z.enum(MACRO_SERIES),
      start_date: dateField,
      end_date: dateField,
      as_of: z
        .string()
        .refine(isValidTimestamp, "as_of 须为 UTC ISO8601 时间")
        .refine((s) => Date.parse(s) <= Date.now(), "as_of 不得晚于当前时间")
        .optional(),
      limit: limitField(),
    })
    .strict(),
);

const TOOL_SCHEMAS = {
  search_a_shares: SearchASharesSchema,
  get_a_share_quotes: GetAShareQuotesSchema,
  get_a_share_risk: GetAShareRiskSchema,
  search_indices: SearchIndicesSchema,
  get_index_valuation: GetIndexValuationSchema,
  get_market_mvi: GetMarketMviSchema,
  search_mutual_funds: SearchMutualFundsSchema,
  get_fund_nav_and_risk: GetFundNavSchema,
  search_etfs: SearchEtfsSchema,
  get_etf_quotes: GetEtfQuotesSchema,
  get_index_levels: GetIndexLevelsSchema,
  get_cffex_futures: GetCffexFuturesSchema,
  get_cffex_basis: GetCffexBasisSchema,
  get_macro_rates: GetMacroRatesSchema,
} as const;

export type McpToolName = keyof typeof TOOL_SCHEMAS;

export function validateMcpArguments(name: string, args: unknown): unknown {
  if (!Object.prototype.hasOwnProperty.call(TOOL_SCHEMAS, name)) {
    throw new Error("未知工具");
  }
  const schema = (TOOL_SCHEMAS as unknown as Record<string, z.ZodType>)[name]!;
  const input = args === undefined ? {} : args;
  const parsed = schema.safeParse(input);
  if (!parsed.success) {
    // 字段级错误：指出具体字段路径与原因（产品原型要求「非法输入明确返回字段错误」）。
    const issues = parsed.error.issues.slice(0, 6).map((issue) => ({
      path: issue.path.length > 0 ? issue.path.join(".") : "(root)",
      message: issue.message,
      code: issue.code,
    }));
    const detail = issues.map((i) => `${i.path}: ${i.message}`).join("; ");
    const err = new Error(`参数无效（${detail}）`) as Error & { issues?: unknown };
    err.issues = issues;
    throw err;
  }
  return parsed.data;
}

const S = (description: string, extra: Record<string, unknown> = {}) => ({
  type: "string",
  description,
  ...extra,
});
const I = (description: string, minimum: number, maximum: number, def: number) => ({
  type: "integer",
  minimum,
  maximum,
  default: def,
  description,
});
const B = (description: string, def: boolean) => ({
  type: "boolean",
  default: def,
  description,
});
const DT = (description: string) => S(description, { format: "date" });
const objSchema = (
  properties: Record<string, unknown>,
  required: string[] = [],
  extra: Record<string, unknown> = {},
) => ({
  type: "object",
  additionalProperties: false,
  properties,
  ...(required.length ? { required } : {}),
  ...extra,
});

export const MCP_TOOL_DEFINITIONS: McpToolDefinition[] = [
  {
    name: "search_a_shares",
    description: "检索A股基础信息（代码、名称、申万行业、ST/退市状态），仅用于学习研究；最多返回20条。",
    inputSchema: objSchema(
      {
        q: S("股票代码或名称关键字（非空，与 industry 至少提供一个）", { minLength: 1, maxLength: 50 }),
        industry: S("申万一级行业（非空，与 q 至少提供一个）", { minLength: 1, maxLength: 40 }),
        include_delisted: B("是否包含已退市股票（默认 false，仅返回在市）", false),
        limit: I("返回条数上限（单位：条，最多20）", 1, 20, 15),
      },
      [],
      { anyOf: [{ required: ["q"] }, { required: ["industry"] }] },
    ),
  },
  {
    name: "get_a_share_quotes",
    description: "查询单只A股日线OHLCV行情；单来源非混用、单复权口径，最多3年/500行。",
    inputSchema: objSchema(
      {
        symbol: S("6位A股代码（如 600519）", { pattern: "^\\d{6}$" }),
        adjust: S("复权口径（bfq/hfq）", { enum: ["bfq", "hfq"], default: "bfq" }),
        start_date: DT("起始日 YYYY-MM-DD（不得为未来日期，区间最多3年）"),
        end_date: DT("截止日 YYYY-MM-DD（不得为未来日期）"),
        limit: I("返回条数上限（单位：行，最多500）", 1, 500, 250),
      },
      ["symbol"],
    ),
  },
  {
    name: "get_a_share_risk",
    description: "计算单只A股相对沪深300的年化波动率与Beta；单来源后复权，窗口单位：交易日（60~504）。",
    inputSchema: objSchema(
      {
        symbol: S("6位A股代码（如 600519）", { pattern: "^\\d{6}$" }),
        window: I("滚动窗口（单位：交易日，60~504）", 60, 504, 252),
      },
      ["symbol"],
    ),
  },
  {
    name: "search_indices",
    description: "检索在市指数主数据与最新估值快照（最多20条；q/index_type 至少一个非空）。",
    inputSchema: objSchema(
      {
        q: S("指数代码或名称关键字（非空）", { minLength: 1, maxLength: 50 }),
        index_type: S("指数类别（如 宽基/行业/主题/策略，非空）", { minLength: 1, maxLength: 30 }),
        only_with_valuation: B("仅返回有估值快照的指数（默认 true）", true),
        limit: I("返回条数上限（单位：条，最多20）", 1, 20, 15),
      },
      [],
      { anyOf: [{ required: ["q"] }, { required: ["index_type"] }] },
    ),
  },
  {
    name: "get_index_valuation",
    description: "获取单只指数估值现状、分位统计与历史序列（最多3年/500行）；来源固定为同一 calc_src。",
    inputSchema: objSchema(
      {
        index_code: S("6位指数代码（如 000300，支持别名映射）", { pattern: "^\\d{6}$" }),
        metric: S("估值指标", { enum: ["pe_ttm", "pb", "dividend_yield_ttm", "erp"], default: "pe_ttm" }),
        window: S("分位窗口", { enum: ["1y", "3y", "5y", "10y", "all"], default: "5y" }),
        start_date: DT("序列起始日 YYYY-MM-DD（最多3年）"),
        end_date: DT("序列截止日 YYYY-MM-DD"),
        limit: I("返回条数上限（单位：行，最多500）", 1, 500, 250),
      },
      ["index_code"],
    ),
  },
  {
    name: "get_market_mvi",
    description: "获取日频市场估值指数MVI、估值/风险分及检验证据；仅读取已审阅发布视图 bp_mvi_published，不使用旧周频MVI。",
    inputSchema: objSchema({
      days: I("返回最近交易日数量（单位：交易日，最多252）", 1, 252, 90),
    }),
  },
  {
    name: "search_mutual_funds",
    description: "检索公募基金与ETF（最多20条）；跟踪误差/信息比率仅来自 ads.fund_tracking_latest 已审阅视图。",
    inputSchema: objSchema(
      {
        q: S("基金代码或名称关键字（非空）", { minLength: 1, maxLength: 50 }),
        is_etf: { type: "boolean", description: "可选过滤：true 仅ETF，false 仅场外基金" },
        limit: I("返回条数上限（单位：条，最多20）", 1, 20, 15),
      },
      ["q"],
    ),
  },
  {
    name: "get_fund_nav_and_risk",
    description: "获取单只基金/ETF基本面、阶段业绩、净值历史与已审阅跟踪风险；最多3年/500行。",
    inputSchema: objSchema(
      {
        fund_code: S("6位基金代码（如 510300/110011）", { pattern: "^\\d{6}$" }),
        start_date: DT("起始日 YYYY-MM-DD（最多3年）"),
        end_date: DT("截止日 YYYY-MM-DD"),
        limit: I("返回条数上限（单位：行，最多500）", 1, 500, 250),
      },
      ["fund_code"],
    ),
  },
  {
    name: "search_etfs",
    description: "检索在市ETF/LOF主数据（最多20条；q/category 至少一个非空）。",
    inputSchema: objSchema(
      {
        q: S("ETF/LOF代码或名称关键字（非空）", { minLength: 1, maxLength: 50 }),
        category: S("ETF/LOF分类（非空）", { minLength: 1, maxLength: 30 }),
        limit: I("返回条数上限（单位：条，最多20）", 1, 20, 15),
      },
      [],
      { anyOf: [{ required: ["q"] }, { required: ["category"] }] },
    ),
  },
  {
    name: "get_etf_quotes",
    description: "查询单只ETF/LOF日线行情；单来源非混用，最多3年/500行。",
    inputSchema: objSchema(
      {
        etf_code: S("6位ETF/LOF代码（如 510300）", { pattern: "^\\d{6}$" }),
        adjust: S("复权口径", { enum: ["bfq", "hfq"], default: "bfq" }),
        start_date: DT("起始日 YYYY-MM-DD（最多3年）"),
        end_date: DT("截止日 YYYY-MM-DD"),
        limit: I("返回条数上限（单位：行，最多500）", 1, 500, 250),
      },
      ["etf_code"],
    ),
  },
  {
    name: "get_index_levels",
    description: "查询单只指数日线点位与成交数据；单来源、bfq，最多3年/500行。",
    inputSchema: objSchema(
      {
        index_code: S("6位指数代码（支持别名映射）", { pattern: "^\\d{6}$" }),
        start_date: DT("起始日 YYYY-MM-DD（最多3年）"),
        end_date: DT("截止日 YYYY-MM-DD"),
        limit: I("返回条数上限（单位：行，最多500）", 1, 500, 250),
      },
      ["index_code"],
    ),
  },
  {
    name: "get_cffex_futures",
    description: "查询单只中金所股指期货合约日线行情（价格单位：指数点，成交/持仓单位：手）。",
    inputSchema: objSchema(
      {
        contract: S("合约代码 IF/IC/IH/IM + 4位年月（如 IF2406）", { pattern: "^(IF|IC|IH|IM)\\d{4}$" }),
        start_date: DT("起始日 YYYY-MM-DD（最多3年）"),
        end_date: DT("截止日 YYYY-MM-DD"),
        limit: I("返回条数上限（单位：行，最多500）", 1, 500, 250),
      },
      ["contract"],
    ),
  },
  {
    name: "get_cffex_basis",
    description: "查询中金所股指期货基差（现货价、期货价、S-F=现货价-期货价（正=贴水）、升贴水率=(F/S-1)×100（正=升水），价格单位：指数点，比率单位：%）。",
    inputSchema: objSchema(
      {
        variety: S("品种", { enum: ["IF", "IC", "IH", "IM"] }),
        contract_symbol: S("可选单合约代码（须与品种一致，如 IF2406）", { pattern: "^(IF|IC|IH|IM)\\d{4}$" }),
        start_date: DT("起始日 YYYY-MM-DD（最多3年）"),
        end_date: DT("截止日 YYYY-MM-DD"),
        limit: I("返回条数上限（单位：行，最多500）", 1, 500, 250),
      },
      ["variety"],
    ),
  },
  {
    name: "get_macro_rates",
    description: "获取单条宏观利率/利差曲线（单位随序列，% / pp / bp / ratio）；支持 as_of 时点 PIT 查询。",
    inputSchema: objSchema(
      {
        series_code: S("宏观序列代码", { enum: MACRO_SERIES }),
        start_date: DT("起始日 YYYY-MM-DD（最多3年）"),
        end_date: DT("截止日 YYYY-MM-DD"),
        as_of: S("可选 PIT 时点（UTC ISO8601，如 2026-01-01T00:00:00Z）"),
        limit: I("返回条数上限（单位：行，最多500）", 1, 500, 250),
      },
      ["series_code"],
    ),
  },
];

export async function executeMcpTool(toolName: string, rawArgs: unknown): Promise<unknown> {
  const args = validateMcpArguments(toolName, rawArgs);

  switch (toolName) {
    case "search_a_shares": {
      const a = args as z.infer<typeof SearchASharesSchema>;
      await requireExact("stock_master", "bp_stock_master");
      const rows = await queryRows<Row>(
        `SELECT stock_code, name, market, board, industry_l1, industry_l2,
                is_st, is_delisted, listed_at::text AS listed_at
         FROM public.bp_stock_master
         WHERE ($1::boolean OR is_delisted = false)
           AND ($2::text IS NULL OR strpos(lower(stock_code), lower($2)) > 0
                OR strpos(lower(name), lower($2)) > 0)
           AND ($3::text IS NULL OR industry_l1 = $3)
         ORDER BY stock_code
         LIMIT $4`,
        [a.include_delisted, a.q ?? null, a.industry ?? null, a.limit],
        a.limit,
      );
      const items = rows.map((r) => ({
        stock_code: str(r.stock_code),
        name: str(r.name),
        market: str(r.market),
        board: str(r.board),
        industry_l1: str(r.industry_l1),
        industry_l2: str(r.industry_l2),
        is_st: r.is_st,
        is_delisted: r.is_delisted,
        listed_at: isoDate(r.listed_at),
      }));
      return {
        count: items.length,
        items,
        metadata: meta("search_a_shares", "Asia/Shanghai", { count: "条" }, items.length, 0, ["bp_stock_master"], []),
      };
    }

    case "get_a_share_quotes": {
      const a = args as z.infer<typeof GetAShareQuotesSchema>;
      const allowed = await requireSources("stock_quote");
      const { start, end } = clampDateWindow3Y(a.start_date, a.end_date);
      const { quotes, sources } = await fetchStockQuotes(
        a.symbol,
        a.adjust,
        start,
        end,
        allowed,
        a.limit,
      );
      return {
        symbol: a.symbol,
        adjust: a.adjust,
        start_date: start,
        end_date: end,
        rows: quotes.length,
        quotes,
        metadata: meta(
          "get_a_share_quotes",
          "Asia/Shanghai",
          { open: "CNY", high: "CNY", low: "CNY", close: "CNY", volume: "股", amount: "CNY", pct_change: "%" },
          quotes.length,
          quotes.filter((q) => q.close === null).length,
          sources,
          quotes.map((q) => q.trade_date),
        ),
      };
    }

    case "get_a_share_risk": {
      const a = args as z.infer<typeof GetAShareRiskSchema>;
      await requireExact("stock_master", "bp_stock_master");
      const [stockAllowed, indexAllowed] = await Promise.all([
        requireSources("stock_quote"),
        requireSources("index_quote"),
      ]);
      const masterRows = await queryRows<Row>(
        `SELECT name, market, industry_l1
         FROM public.bp_stock_master
         WHERE stock_code = $1 AND is_delisted = false
         LIMIT 1`,
        [a.symbol],
        1,
      );
      if (!masterRows[0]) throw new Error("未找到在市股票");
      const [asset, bench] = await Promise.all([
        fetchStockSeries(a.symbol, "hfq", stockAllowed, RISK_CAP),
        fetchIndexSeries("000300", indexAllowed, RISK_CAP),
      ]);
      const metrics = computeSampleVolAndBeta(asset.points, bench.points, a.window);
      const master = masterRows[0];
      return {
        symbol: a.symbol,
        name: str(master.name),
        market: str(master.market),
        industry_l1: str(master.industry_l1),
        benchmark: "000300",
        window: a.window,
        basis: "hfq",
        ...metrics,
        asset_source: asset.source,
        benchmark_source: bench.source,
        asset_observations: asset.points.length,
        benchmark_observations: bench.points.length,
        metadata: meta(
          "get_a_share_risk",
          "Asia/Shanghai",
          { vol_ann_pct: "%", beta: "比率" },
          metrics.obs,
          metrics.vol_ann_pct === null ? 1 : 0,
          Array.from(new Set([...asset.sources, ...bench.sources])),
          [metrics.as_of],
        ),
      };
    }

    case "search_indices": {
      const a = args as z.infer<typeof SearchIndicesSchema>;
      await requireExact("index_master", "bp_index_master");
      const valSources = await requireSources("index_valuation");
      const rows = await queryRows<Row>(
        `SELECT m.index_code, m.name, m.market, m.index_type, m.industry,
                v.trade_date::text AS trade_date, v.calc_src,
                v.pe_ttm, v.pb, v.dividend_yield_ttm, v.roe_ttm,
                v.pe_percentile, v.pb_percentile, v.close_price
         FROM public.bp_index_master m
         LEFT JOIN public.bp_index_valuation_latest v
           ON v.index_code = m.index_code AND v.calc_src = ANY($1::text[])
         WHERE m.is_active = true AND m.status = 'active'
           AND ($2::text IS NULL OR strpos(lower(m.index_code), lower($2)) > 0
                OR strpos(lower(m.name), lower($2)) > 0
                OR strpos(lower(COALESCE(m.short_name, '')), lower($2)) > 0)
           AND ($3::text IS NULL OR m.index_type = $3)
           AND ($4::boolean = false OR v.index_code IS NOT NULL)
         ORDER BY m.index_code
         LIMIT $5`,
        [valSources, a.q ?? null, a.index_type ?? null, a.only_with_valuation, a.limit],
        a.limit,
      );
      const items = rows.map((r) => ({
        index_code: str(r.index_code),
        name: str(r.name),
        market: str(r.market),
        index_type: str(r.index_type),
        industry: str(r.industry),
        trade_date: isoDate(r.trade_date),
        calc_src: str(r.calc_src),
        pe_ttm: num(r.pe_ttm),
        pb: num(r.pb),
        dividend_yield_ttm: num(r.dividend_yield_ttm),
        roe_ttm: num(r.roe_ttm),
        pe_percentile_5y: num(r.pe_percentile),
        pb_percentile_5y: num(r.pb_percentile),
        close_price: num(r.close_price),
      }));
      return {
        count: items.length,
        items,
        metadata: meta(
          "search_indices",
          "Asia/Shanghai",
          { pe_ttm: "倍", pb: "倍", dividend_yield_ttm: "%", roe_ttm: "%", pe_percentile_5y: "%", pb_percentile_5y: "%", close_price: "指数点" },
          items.length,
          items.filter((i) => i.trade_date === null).length,
          ["bp_index_master", ...items.map((i) => i.calc_src)],
          items.map((i) => i.trade_date),
        ),
      };
    }

    case "get_index_valuation": {
      const a = args as z.infer<typeof GetIndexValuationSchema>;
      await requireExact("index_master", "bp_index_master");
      const valSources = await requireSources("index_valuation");
      const code = await resolveIndexCode(a.index_code);
      const master = await getIndexMaster(code);
      if (!master) throw new Error("未找到在市指数");
      const { start, end } = clampDateWindow3Y(a.start_date, a.end_date);
      const latestRows = await queryRows<Row>(
        `SELECT calc_src, trade_date::text AS trade_date, pe_ttm, pb,
                dividend_yield_ttm, roe_ttm, erp,
                close_price, price_trade_date::text AS price_trade_date,
                coverage_start::text AS coverage_start, updated_at
         FROM public.bp_index_valuation_latest
         WHERE index_code = $1 AND calc_src = ANY($2::text[])
         LIMIT 1`,
        [code, valSources],
        1,
      );
      const latestRow = latestRows[0];
      const calcSrc = str(latestRow?.calc_src);
      let pctRow: Row | undefined;
      let seriesRows: Row[] = [];
      if (calcSrc) {
        const [pcts, series] = await Promise.all([
          queryRows<Row>(
            `SELECT metric, window_key, as_of_date::text AS as_of_date, pct, mean, p20, p50, p80, sample_size
             FROM public.bp_index_percentile
             WHERE index_code = $1 AND metric = $2 AND window_key = $3 AND calc_src = $4
             ORDER BY as_of_date DESC
             LIMIT 1`,
            [code, a.metric, a.window, calcSrc],
            1,
          ),
          queryRows<Row>(
            // 系列含日频 (is_weekly=false) 与周频 (is_weekly=true) 两档：周频覆盖完整历史
            // （如 pingan_index 2021→），日频仅近期；同一交易日两者并存时优先日频，否则
            // 只要日频会只剩数个点（000300 pe_ttm 仅 8 行）。
            `WITH dedup AS (
               SELECT trade_date, value,
                      ROW_NUMBER() OVER (
                        PARTITION BY trade_date ORDER BY is_weekly ASC
                      ) AS rn
               FROM public.bp_index_valuation_series
               WHERE index_code = $1 AND metric = $2 AND calc_src = $3
                 AND trade_date BETWEEN $4::date AND $5::date
             )
             SELECT trade_date::text AS trade_date, value
             FROM dedup
             WHERE rn = 1
             ORDER BY trade_date DESC
             LIMIT $6`,
            [code, a.metric, calcSrc, start, end, a.limit],
            a.limit,
          ),
        ]);
        pctRow = pcts[0];
        seriesRows = series;
      }
      const latest = latestRow
        ? {
            trade_date: isoDate(latestRow.trade_date),
            calc_src: calcSrc,
            pe_ttm: num(latestRow.pe_ttm),
            pb: num(latestRow.pb),
            dividend_yield_ttm: num(latestRow.dividend_yield_ttm),
            roe_ttm: num(latestRow.roe_ttm),
            erp: num(latestRow.erp),
            close_price: num(latestRow.close_price),
            price_trade_date: isoDate(latestRow.price_trade_date),
            coverage_start: isoDate(latestRow.coverage_start),
            updated_at: isoDateTime(latestRow.updated_at),
          }
        : null;
      const percentile = pctRow
        ? {
            metric: str(pctRow.metric),
            window: str(pctRow.window_key),
            as_of_date: isoDate(pctRow.as_of_date),
            pct: num(pctRow.pct),
            mean: num(pctRow.mean),
            p20: num(pctRow.p20),
            p50: num(pctRow.p50),
            p80: num(pctRow.p80),
            sample_size: num(pctRow.sample_size),
          }
        : null;
      const series = seriesRows
        .slice()
        .reverse()
        .map((s) => ({ trade_date: isoDate(s.trade_date), value: num(s.value) }));
      return {
        index: {
          index_code: str(master.index_code),
          name: str(master.name),
          short_name: str(master.short_name),
          market: str(master.market),
          index_type: str(master.index_type),
          publisher: str(master.publisher),
          base_date: isoDate(master.base_date),
          status: str(master.status),
        },
        metric: a.metric,
        window: a.window,
        latest,
        percentile,
        series,
        metadata: meta(
          "get_index_valuation",
          "Asia/Shanghai",
          { pe_ttm: "倍", pb: "倍", dividend_yield_ttm: "%", erp: "%", roe_ttm: "%", close_price: "指数点", percentiles: "%" },
          series.length,
          (latest ? 0 : 1) + (percentile ? 0 : 1) + series.filter((s) => s.value === null).length,
          ["bp_index_master", calcSrc],
          [...series.map((s) => s.trade_date), latest?.trade_date],
        ),
      };
    }

    case "get_market_mvi": {
      const a = args as z.infer<typeof GetMarketMviSchema>;
      await requireExact("mvi_published", "bp_mvi_published");
      const rows = await queryRows<Row>(
        `SELECT trade_date::text AS trade_date, mvi, valuation_score, risk_score,
                regime, method_version, validation
         FROM public.bp_mvi_published
         WHERE trade_date <= CURRENT_DATE
         ORDER BY trade_date DESC
         LIMIT $1`,
        [a.days + 1],
        a.days + 1,
      );
      const truncated = rows.length > a.days;
      const visible = rows.slice(0, a.days).reverse();
      if (visible.length === 0) {
        return {
          method_version: null,
          published: false,
          direction_note:
            "日频 MVI 仅在通过样本外检验并进入 bp_mvi_published 后提供；当前无已发布版本。",
          latest: null,
          history: [],
          validation: null,
          truncated: false,
          metadata: meta(
            "get_market_mvi",
            "Asia/Shanghai",
            { mvi: "分(0-100)", valuation_score: "分(0-100)", risk_score: "分(0-100)" },
            0,
            1,
            ["bp_mvi_published"],
            [],
          ),
        };
      }
      const latestRow = visible[visible.length - 1]!;
      const history = visible.map((r) => ({
        as_of: isoDate(r.trade_date),
        mvi: num(r.mvi),
        valuation_score: num(r.valuation_score),
        risk_score: num(r.risk_score),
        method_version: str(r.method_version),
      }));
      const latest = {
        ...history[history.length - 1]!,
        regime: str(latestRow.regime),
      };
      const validation =
        latestRow.validation && typeof latestRow.validation === "object"
          ? latestRow.validation
          : null;
      return {
        method_version: latest.method_version,
        published: true,
        direction_note:
          "MVI 越高代表未来一年机会假设越强；估值分 0=便宜/100=昂贵；风险分越高风险越大。",
        latest,
        history,
        validation,
        truncated,
        metadata: meta(
          "get_market_mvi",
          "Asia/Shanghai",
          { mvi: "分(0-100)", valuation_score: "分(0-100)", risk_score: "分(0-100)" },
          history.length,
          history.filter((h) => h.mvi === null).length,
          ["bp_mvi_published"],
          history.map((h) => h.as_of),
          { as_of: latest.as_of },
        ),
      };
    }

    case "search_mutual_funds": {
      const a = args as z.infer<typeof SearchMutualFundsSchema>;
      await requireExact("fund_master", "bp_fund_master");
      const trackSources = await requireSources("fund_tracking");
      const rows = await queryRows<Row>(
        `SELECT m.fund_code, m.name, m.company_name, m.is_etf, m.manager,
                m.fund_type, m.fund_scale, m.benchmark,
                t.as_of_date::text AS as_of_date, t.benchmark_source,
                t.tracking_error_1y, t.info_ratio_1y, t.missing_status,
                t.ret_1y, t.max_dd_1y
         FROM public.bp_fund_master m
         LEFT JOIN ads.fund_tracking_latest t
           ON t.fund_code = m.fund_code AND t.benchmark_source = ANY($2::text[])
         WHERE (strpos(lower(m.fund_code), lower($1)) > 0
                OR strpos(lower(m.name), lower($1)) > 0)
           AND ($3::boolean IS NULL OR m.is_etf = $3::boolean)
         ORDER BY m.fund_scale DESC NULLS LAST, m.fund_code
         LIMIT $4`,
        [a.q, trackSources, a.is_etf ?? null, a.limit],
        a.limit,
      );
      const items = rows.map((r) => ({
        fund_code: str(r.fund_code),
        name: str(r.name),
        company_name: str(r.company_name),
        is_etf: r.is_etf,
        manager: str(r.manager),
        fund_type: str(r.fund_type),
        fund_scale: num(r.fund_scale),
        benchmark: str(r.benchmark),
        tracking_as_of: isoDate(r.as_of_date),
        tracking_benchmark_source: str(r.benchmark_source),
        tracking_missing_status: str(r.missing_status),
        tracking_error_1y: num(r.tracking_error_1y),
        info_ratio_1y: num(r.info_ratio_1y),
        ret_1y: num(r.ret_1y),
        max_dd_1y: num(r.max_dd_1y),
      }));
      return {
        count: items.length,
        items,
        metadata: meta(
          "search_mutual_funds",
          "Asia/Shanghai",
          { fund_scale: "亿元", ret_1y: "%", max_dd_1y: "%", tracking_error_1y: "%", info_ratio_1y: "比率" },
          items.length,
          items.filter((i) => i.tracking_as_of === null).length,
          ["bp_fund_master", ...items.map((i) => i.tracking_benchmark_source)],
          items.map((i) => i.tracking_as_of),
        ),
      };
    }

    case "get_fund_nav_and_risk": {
      const a = args as z.infer<typeof GetFundNavSchema>;
      await requireExact("fund_master", "bp_fund_master");
      const navSources = await requireSources("fund_nav");
      const trackSources = await requireSources("fund_tracking");
      await requireExact("fund_performance", "bp_fund_performance");
      const { start, end } = clampDateWindow3Y(a.start_date, a.end_date);
      const masterRows = await queryRows<Row>(
        `SELECT fund_code, name, company_name, is_etf, manager, fund_type,
                management_fee, custody_fee, established_date::text AS established_date,
                fund_scale, benchmark
         FROM public.bp_fund_master
         WHERE fund_code = $1
         LIMIT 1`,
        [a.fund_code],
        1,
      );
      const master = masterRows[0];
      if (!master) throw new Error("未找到基金");
      const [perfRows, trackRows, navResult] = await Promise.all([
        queryRows<Row>(
          `SELECT as_of::text AS as_of, ret_1m, ret_3m, ret_6m, ret_12m, ret_3y, ytd
           FROM public.bp_fund_performance
           WHERE fund_code = $1
           ORDER BY as_of DESC
           LIMIT 1`,
          [a.fund_code],
          1,
        ),
        queryRows<Row>(
          `SELECT as_of_date::text AS as_of_date, benchmark_code, benchmark_source,
                  missing_status, reason, tracking_error_1y, info_ratio_1y,
                  fund_ann_vol_1y, ret_1y, max_dd_1y, n_obs
           FROM ads.fund_tracking_latest
           WHERE fund_code = $1 AND benchmark_source = ANY($2::text[])
           ORDER BY as_of_date DESC
           LIMIT 1`,
          [a.fund_code, trackSources],
          1,
        ),
        fetchFundNav(a.fund_code, start, end, navSources, a.limit),
      ]);
      const perf = perfRows[0];
      const track = trackRows[0];
      return {
        fund: {
          fund_code: str(master.fund_code),
          name: str(master.name),
          company_name: str(master.company_name),
          is_etf: master.is_etf,
          manager: str(master.manager),
          fund_type: str(master.fund_type),
          management_fee: num(master.management_fee),
          custody_fee: num(master.custody_fee),
          established_date: isoDate(master.established_date),
          fund_scale: num(master.fund_scale),
          benchmark: str(master.benchmark),
        },
        performance: perf
          ? {
              as_of: isoDate(perf.as_of),
              ret_1m: num(perf.ret_1m),
              ret_3m: num(perf.ret_3m),
              ret_6m: num(perf.ret_6m),
              ret_12m: num(perf.ret_12m),
              ret_3y: num(perf.ret_3y),
              ytd: num(perf.ytd),
            }
          : null,
        risk: track
          ? {
              as_of: isoDate(track.as_of_date),
              benchmark_code: str(track.benchmark_code),
              benchmark_source: str(track.benchmark_source),
              missing_status: str(track.missing_status),
              reason: str(track.reason),
              ret_1y: num(track.ret_1y),
              ann_vol_1y: num(track.fund_ann_vol_1y),
              max_dd_1y: num(track.max_dd_1y),
              tracking_error_1y: num(track.tracking_error_1y),
              info_ratio_1y: num(track.info_ratio_1y),
              n_obs: num(track.n_obs),
            }
          : null,
        nav_history: navResult.nav,
        metadata: meta(
          "get_fund_nav_and_risk",
          "Asia/Shanghai",
          { nav: "CNY/份", acc_nav: "CNY/份", performance: "%", ann_vol_1y: "%", max_dd_1y: "%", tracking_error_1y: "%", info_ratio_1y: "比率" },
          navResult.nav.length,
          (perf ? 0 : 1) + (track ? 0 : 1) + navResult.nav.filter((n) => n.nav === null).length,
          ["bp_fund_master", ...navResult.sources, track ? str(track.benchmark_source) : null],
          navResult.nav.map((n) => n.trade_date),
        ),
      };
    }

    case "search_etfs": {
      const a = args as z.infer<typeof SearchEtfsSchema>;
      const allowed = await requireSources("etf_master");
      const rows = await queryRows<Row>(
        `SELECT etf_code, name, market, category, source,
                listed_at::text AS listed_at, delisted_at::text AS delisted_at
         FROM public.bp_etf_master
         WHERE source = ANY($1::text[])
           AND (delisted_at IS NULL OR delisted_at > CURRENT_DATE)
           AND (listed_at IS NULL OR listed_at <= CURRENT_DATE)
           AND ($2::text IS NULL OR strpos(lower(etf_code), lower($2)) > 0
                OR strpos(lower(COALESCE(name, '')), lower($2)) > 0)
           AND ($3::text IS NULL OR category = $3)
         ORDER BY etf_code
         LIMIT $4`,
        [allowed, a.q ?? null, a.category ?? null, a.limit],
        a.limit,
      );
      const items = rows.map((r) => ({
        etf_code: str(r.etf_code),
        name: str(r.name),
        market: str(r.market),
        category: str(r.category),
        source: str(r.source),
        listed_at: isoDate(r.listed_at),
        delisted_at: isoDate(r.delisted_at),
      }));
      return {
        count: items.length,
        items,
        metadata: meta(
          "search_etfs",
          "Asia/Shanghai",
          { count: "条" },
          items.length,
          0,
          items.map((i) => i.source),
          [],
        ),
      };
    }

    case "get_etf_quotes": {
      const a = args as z.infer<typeof GetEtfQuotesSchema>;
      const masterSources = await requireSources("etf_master");
      const quoteSources = await requireSources("etf_quote");
      const masterRows = await queryRows<Row>(
        `SELECT etf_code, name, market, category, source
         FROM public.bp_etf_master
         WHERE etf_code = $1 AND source = ANY($2::text[])
           AND (delisted_at IS NULL OR delisted_at > CURRENT_DATE)
           AND (listed_at IS NULL OR listed_at <= CURRENT_DATE)
         LIMIT 1`,
        [a.etf_code, masterSources],
        1,
      );
      const master = masterRows[0];
      if (!master) throw new Error("未找到在市ETF/LOF");
      const { start, end } = clampDateWindow3Y(a.start_date, a.end_date);
      const { quotes, sources } = await fetchEtfQuotes(
        a.etf_code,
        a.adjust,
        start,
        end,
        quoteSources,
        a.limit,
      );
      return {
        etf: {
          etf_code: str(master.etf_code),
          name: str(master.name),
          market: str(master.market),
          category: str(master.category),
          source: str(master.source),
        },
        adjust: a.adjust,
        start_date: start,
        end_date: end,
        rows: quotes.length,
        quotes,
        metadata: meta(
          "get_etf_quotes",
          "Asia/Shanghai",
          { open: "CNY", high: "CNY", low: "CNY", close: "CNY", volume: "份", amount: "CNY", pct_change: "%" },
          quotes.length,
          quotes.filter((q) => q.close === null).length,
          [str(master.source), ...sources],
          quotes.map((q) => q.trade_date),
        ),
      };
    }

    case "get_index_levels": {
      const a = args as z.infer<typeof GetIndexLevelsSchema>;
      await requireExact("index_master", "bp_index_master");
      const quoteSources = await requireSources("index_quote");
      const code = await resolveIndexCode(a.index_code);
      const master = await getIndexMaster(code);
      if (!master) throw new Error("未找到在市指数");
      const { start, end } = clampDateWindow3Y(a.start_date, a.end_date);
      const { levels, sources } = await fetchIndexLevels(
        code,
        start,
        end,
        quoteSources,
        a.limit,
      );
      return {
        index: {
          index_code: str(master.index_code),
          name: str(master.name),
          short_name: str(master.short_name),
          market: str(master.market),
          index_type: str(master.index_type),
          publisher: str(master.publisher),
          status: str(master.status),
        },
        adjust: "bfq",
        start_date: start,
        end_date: end,
        rows: levels.length,
        levels,
        metadata: meta(
          "get_index_levels",
          "Asia/Shanghai",
          { open: "指数点", high: "指数点", low: "指数点", close: "指数点", volume: "股", amount: "CNY", pct_change: "%", turnover_rate: "%" },
          levels.length,
          levels.filter((l) => l.close === null).length,
          sources,
          levels.map((l) => l.trade_date),
        ),
      };
    }

    case "get_cffex_futures": {
      const a = args as z.infer<typeof GetCffexFuturesSchema>;
      await requireExact("cffex_futures", "cffex");
      const { start, end } = clampDateWindow3Y(a.start_date, a.end_date);
      const rows = await queryRows<Row>(
        `SELECT trade_date::text AS trade_date, symbol, variety, open, high, low, close,
                settle, volume, open_interest, pre_settle, turnover
         FROM public.bp_cffex_contract_daily
         WHERE symbol = $1 AND trade_date BETWEEN $2::date AND $3::date
         ORDER BY trade_date DESC
         LIMIT $4`,
        [a.contract, start, end, a.limit],
        a.limit,
      );
      const bars = rows
        .slice()
        .reverse()
        .map((r) => ({
          trade_date: isoDate(r.trade_date),
          symbol: str(r.symbol),
          variety: str(r.variety),
          open: num(r.open),
          high: num(r.high),
          low: num(r.low),
          close: num(r.close),
          settle: num(r.settle),
          volume: num(r.volume),
          open_interest: num(r.open_interest),
          pre_settle: num(r.pre_settle),
          turnover: num(r.turnover),
        }));
      return {
        contract: a.contract,
        variety: str(rows[0]?.variety) ?? a.contract.slice(0, 2),
        start_date: start,
        end_date: end,
        rows: bars.length,
        bars,
        metadata: meta(
          "get_cffex_futures",
          "Asia/Shanghai",
          { open: "指数点", high: "指数点", low: "指数点", close: "指数点", settle: "指数点", pre_settle: "指数点", volume: "手", open_interest: "手", turnover: "元" },
          bars.length,
          bars.filter((b) => b.close === null).length,
          ["cffex"],
          bars.map((b) => b.trade_date),
        ),
      };
    }

    case "get_cffex_basis": {
      const a = args as z.infer<typeof GetCffexBasisSchema>;
      await requireExact("cffex_basis", "cffex");
      const { start, end } = clampDateWindow3Y(a.start_date, a.end_date);
      const rows = await queryRows<Row>(
        `WITH chosen AS (
           SELECT contract_symbol
           FROM public.bp_cffex_premium_daily
           WHERE variety = $1
             AND ($2::text IS NULL OR contract_symbol = $2)
             AND trade_date BETWEEN $3::date AND $4::date
           ORDER BY trade_date DESC, days_to_expiry ASC, contract_symbol
           LIMIT 1
         )
         SELECT b.trade_date::text AS trade_date, b.variety, b.contract_symbol,
                b.contract_type, b.days_to_expiry, b.spot_price, b.futures_price,
                b.basis, b.premium_rate, b.ann_premium_rate, b.composite_rate
         FROM public.bp_cffex_premium_daily b
         JOIN chosen c ON c.contract_symbol = b.contract_symbol
         WHERE b.variety = $1 AND b.trade_date BETWEEN $3::date AND $4::date
         ORDER BY b.trade_date DESC
         LIMIT $5`,
        [a.variety, a.contract_symbol ?? null, start, end, a.limit],
        a.limit,
      );
      const bars = rows
        .slice()
        .reverse()
        .map((r) => {
          const spot = num(r.spot_price);
          const futures = num(r.futures_price);
          const fMinusS =
            spot !== null && futures !== null ? Number((futures - spot).toFixed(4)) : null;
          return {
            trade_date: isoDate(r.trade_date),
            variety: str(r.variety),
            contract_symbol: str(r.contract_symbol),
            contract_type: str(r.contract_type),
            days_to_expiry: num(r.days_to_expiry),
            spot_price: spot,
            futures_price: futures,
            f_s: fMinusS,
            basis: num(r.basis),
            premium_rate: num(r.premium_rate),
            ann_premium_rate: num(r.ann_premium_rate),
            composite_rate: num(r.composite_rate),
          };
        });
      return {
        variety: a.variety,
        contract_symbol: str(bars.at(-1)?.contract_symbol) ?? a.contract_symbol ?? null,
        start_date: start,
        end_date: end,
        rows: bars.length,
        latest: bars.at(-1) ?? null,
        bars,
        metadata: meta(
          "get_cffex_basis",
          "Asia/Shanghai",
          { spot_price: "指数点", futures_price: "指数点", f_s: "指数点", basis: "指数点", premium_rate: "%", ann_premium_rate: "%", composite_rate: "%", days_to_expiry: "天" },
          bars.length,
          bars.filter((b) => b.f_s === null).length,
          ["cffex"],
          bars.map((b) => b.trade_date),
        ),
      };
    }

    case "get_macro_rates": {
      const a = args as z.infer<typeof GetMacroRatesSchema>;
      const allowed = await requireSources("macro_rates");
      const { start, end } = clampDateWindow3Y(a.start_date, a.end_date);
      const asOf = a.as_of ?? new Date().toISOString();
      const rows = await queryRows<Row>(
        `WITH hist AS MATERIALIZED (
           SELECT series_code, trade_date, value, unit, source, observed_at, published_at
           FROM public.bp_macro_as_of($1::timestamptz)
           WHERE series_code = $2 AND source = ANY($3::text[])
         ),
         chosen AS (
           SELECT source FROM hist
           GROUP BY source
           ORDER BY MAX(observed_at) DESC, source
           LIMIT 1
         )
         SELECT h.series_code, h.trade_date::text AS trade_date, h.value, h.unit,
                h.source, h.observed_at, h.published_at
         FROM hist h
         JOIN chosen c ON c.source = h.source
         WHERE h.trade_date BETWEEN $4::date AND $5::date
         ORDER BY h.trade_date DESC
         LIMIT $6`,
        [asOf, a.series_code, allowed, start, end, a.limit],
        a.limit,
      );
      const series = rows
        .slice()
        .reverse()
        .map((r) => ({
          trade_date: isoDate(r.trade_date),
          value: num(r.value),
          unit: str(r.unit),
          source: str(r.source),
          observed_at: isoDateTime(r.observed_at),
          published_at: isoDateTime(r.published_at),
        }));
      return {
        series_code: a.series_code,
        as_of: asOf,
        point_in_time: true,
        start_date: start,
        end_date: end,
        rows: series.length,
        series,
        metadata: meta(
          "get_macro_rates",
          "UTC",
          { value: str(series[0]?.unit) ?? "来源单位" },
          series.length,
          series.filter((s) => s.value === null).length,
          series.map((s) => s.source),
          series.map((s) => s.trade_date),
          { point_in_time: true, as_of: asOf, published_at_unknown_is_null: true },
        ),
      };
    }

    default:
      throw new Error("未知工具");
  }
}
