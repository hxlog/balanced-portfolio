import { and, asc, desc, eq, gte, ilike, lte, or, sql } from "drizzle-orm";
import { z } from "zod";
import { db } from "@/lib/db";
import {
  bpFundMaster,
  bpFundNavDaily,
  bpFundPerformance,
  bpFundRisk,
  bpIndexMaster,
  bpIndexPercentile,
  bpIndexValuationLatest,
  bpIndexValuationSeries,
  bpMarketValuationIndex,
  bpMviDaily,
  bpStockMaster,
  bpStockQuoteDaily,
} from "@/lib/db/schema";
import { resolveCanonicalIndexCode } from "@/lib/bff/queries-valuation";

export interface McpToolDefinition {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
}

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const MAX_DATE_SPAN_DAYS = 1095; // 3 年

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
  if (!Number.isFinite(startMs) || startMs < minAllowedMs) {
    startMs = minAllowedMs;
  }
  if (startMs > endMs) {
    startMs = defaultStartMs;
  }
  return {
    start: new Date(startMs).toISOString().slice(0, 10),
    end,
  };
}

export const MCP_TOOL_DEFINITIONS: McpToolDefinition[] = [
  {
    name: "search_a_shares",
    description:
      "检索 A 股上市公司基础信息（代码、名称、交易所、申万行业、ST/退市状态）。需至少提供 q 或 industry。",
    inputSchema: {
      type: "object",
      properties: {
        q: { type: "string", description: "股票代码或名称关键字（如 600519 / 茅台）" },
        industry: { type: "string", description: "申万一级行业名称（可选）" },
        include_delisted: { type: "boolean", default: false },
        limit: { type: "integer", minimum: 1, maximum: 30, default: 15 },
      },
    },
  },
  {
    name: "get_a_share_quotes",
    description:
      "查询单只 A 股日线 OHLCV 行情，支持不复权(bfq)、前复权(qfq)、后复权(hfq)。单次最多返回 3 年 / 500 行。",
    inputSchema: {
      type: "object",
      required: ["symbol"],
      properties: {
        symbol: { type: "string", description: "6 位 A 股代码（如 600519）" },
        adjust: { type: "string", enum: ["bfq", "qfq", "hfq"], default: "qfq" },
        start_date: { type: "string", description: "起始日 YYYY-MM-DD（最多回溯 3 年）" },
        end_date: { type: "string", description: "截止日 YYYY-MM-DD" },
        limit: { type: "integer", minimum: 1, maximum: 500, default: 250 },
      },
    },
  },
  {
    name: "get_a_share_risk",
    description:
      "计算单只 A 股相对沪深300 的年化波动率与 Beta（基于后复权全收益序列，支持 60~504 日窗口）。",
    inputSchema: {
      type: "object",
      required: ["symbol"],
      properties: {
        symbol: { type: "string", description: "6 位 A 股代码（如 600519）" },
        window: { type: "integer", minimum: 60, maximum: 504, default: 252 },
      },
    },
  },
  {
    name: "search_indices",
    description:
      "检索指数主数据与最新估值快照（支持代码别名映射，如 399300 -> 000300，返回 PE/PB/股息率及 5Y 分位）。",
    inputSchema: {
      type: "object",
      properties: {
        q: { type: "string", description: "指数代码或名称关键字（如 沪深300 / 000985）" },
        index_type: { type: "string", description: "指数类别（宽基/行业/主题/策略）" },
        only_with_valuation: { type: "boolean", default: true },
        limit: { type: "integer", minimum: 1, maximum: 30, default: 15 },
      },
    },
  },
  {
    name: "get_index_valuation",
    description:
      "获取指定指数的估值现状、历史分位统计（1y/3y/5y/10y/all）及估值序列（最多 3 年 / 500 行）。",
    inputSchema: {
      type: "object",
      required: ["index_code"],
      properties: {
        index_code: { type: "string", description: "指数代码（如 000300 / 000985）" },
        metric: {
          type: "string",
          enum: ["pe_ttm", "pb", "dividend_yield_ttm", "erp"],
          default: "pe_ttm",
        },
        window: {
          type: "string",
          enum: ["1y", "3y", "5y", "10y", "all"],
          default: "5y",
        },
        start_date: { type: "string", description: "序列起始日 YYYY-MM-DD" },
        end_date: { type: "string", description: "序列截止日 YYYY-MM-DD" },
        limit: { type: "integer", minimum: 1, maximum: 500, default: 250 },
      },
    },
  },
  {
    name: "get_market_mvi",
    description:
      "获取全市场估值指数 MVI（日频，0=极度低估/左，100=极度高估/右）、估值分/风险分及未来 1 年 Rank IC/ICIR 回测检验。",
    inputSchema: {
      type: "object",
      properties: {
        days: { type: "integer", minimum: 1, maximum: 365, default: 90 },
      },
    },
  },
  {
    name: "search_mutual_funds",
    description:
      "检索全市场公募基金与场内 ETF（含基金经理、规模、业绩与 1 年跟踪误差/信息比率）。",
    inputSchema: {
      type: "object",
      required: ["q"],
      properties: {
        q: { type: "string", minLength: 1, description: "基金代码或名称关键字" },
        is_etf: { type: "boolean", description: "可选过滤：true 仅 ETF，false 仅场外" },
        limit: { type: "integer", minimum: 1, maximum: 30, default: 15 },
      },
    },
  },
  {
    name: "get_fund_nav_and_risk",
    description:
      "获取单只公募基金/ETF 的基本面、阶段业绩、跟踪误差风险指标及单位/累计净值历史（最多 3 年 / 500 行）。",
    inputSchema: {
      type: "object",
      required: ["fund_code"],
      properties: {
        fund_code: { type: "string", description: "6 位基金代码（如 510300 / 110011）" },
        start_date: { type: "string", description: "起始日 YYYY-MM-DD" },
        end_date: { type: "string", description: "截止日 YYYY-MM-DD" },
        limit: { type: "integer", minimum: 1, maximum: 500, default: 250 },
      },
    },
  },
];

const SearchASharesSchema = z.object({
  q: z.string().trim().max(50).optional(),
  industry: z.string().trim().max(40).optional(),
  include_delisted: z.boolean().optional().default(false),
  limit: z.number().int().min(1).max(30).optional().default(15),
});

const GetAShareQuotesSchema = z.object({
  symbol: z.string().trim().min(4).max(16),
  adjust: z.enum(["bfq", "qfq", "hfq"]).optional().default("qfq"),
  start_date: z.string().optional(),
  end_date: z.string().optional(),
  limit: z.number().int().min(1).max(500).optional().default(250),
});

const GetAShareRiskSchema = z.object({
  symbol: z.string().trim().min(4).max(16),
  window: z.number().int().min(60).max(504).optional().default(252),
});

const SearchIndicesSchema = z.object({
  q: z.string().trim().max(50).optional(),
  index_type: z.string().trim().max(30).optional(),
  only_with_valuation: z.boolean().optional().default(true),
  limit: z.number().int().min(1).max(30).optional().default(15),
});

const GetIndexValuationSchema = z.object({
  index_code: z.string().trim().min(2).max(20),
  metric: z
    .enum(["pe_ttm", "pb", "dividend_yield_ttm", "erp"])
    .optional()
    .default("pe_ttm"),
  window: z.enum(["1y", "3y", "5y", "10y", "all"]).optional().default("5y"),
  start_date: z.string().optional(),
  end_date: z.string().optional(),
  limit: z.number().int().min(1).max(500).optional().default(250),
});

const GetMarketMviSchema = z.object({
  days: z.number().int().min(1).max(365).optional().default(90),
});

const SearchMutualFundsSchema = z.object({
  q: z.string().trim().min(1).max(50),
  is_etf: z.boolean().optional(),
  limit: z.number().int().min(1).max(30).optional().default(15),
});

const GetFundNavSchema = z.object({
  fund_code: z.string().trim().min(4).max(16),
  start_date: z.string().optional(),
  end_date: z.string().optional(),
  limit: z.number().int().min(1).max(500).optional().default(250),
});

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

export async function executeMcpTool(
  toolName: string,
  rawArgs: unknown,
): Promise<unknown> {
  switch (toolName) {
    case "search_a_shares": {
      const args = SearchASharesSchema.parse(rawArgs ?? {});
      if (!args.q && !args.industry) {
        throw new Error("请至少提供搜索关键字 q 或行业 industry");
      }
      const like = args.q ? `%${args.q}%` : null;
      const rows = await db
        .select({
          stock_code: bpStockMaster.stockCode,
          name: bpStockMaster.name,
          market: bpStockMaster.market,
          board: bpStockMaster.board,
          industry_l1: bpStockMaster.industryL1,
          industry_l2: bpStockMaster.industryL2,
          is_st: bpStockMaster.isSt,
          is_delisted: bpStockMaster.isDelisted,
          listed_at: bpStockMaster.listedAt,
        })
        .from(bpStockMaster)
        .where(
          and(
            args.include_delisted ? undefined : eq(bpStockMaster.isDelisted, false),
            like
              ? or(ilike(bpStockMaster.stockCode, like), ilike(bpStockMaster.name, like))
              : undefined,
            args.industry ? eq(bpStockMaster.industryL1, args.industry) : undefined,
          ),
        )
        .orderBy(bpStockMaster.stockCode)
        .limit(args.limit);

      return {
        count: rows.length,
        items: rows.map((r) => ({ ...r, listed_at: isoDate(r.listed_at) })),
      };
    }

    case "get_a_share_quotes": {
      const args = GetAShareQuotesSchema.parse(rawArgs ?? {});
      const { start, end } = clampDateWindow3Y(args.start_date, args.end_date);
      const res = await db.execute<{
        trade_date: string;
        source: string;
        open: string | null;
        high: string | null;
        low: string | null;
        close: string | null;
        volume: string | null;
        amount: string | null;
        pct_change: string | null;
      }>(sql`
        SELECT DISTINCT ON (trade_date)
               trade_date::text AS trade_date, source,
               open, high, low, close, volume::text, amount, pct_change
        FROM bp_stock_quote_daily
        WHERE symbol = ${args.symbol}
          AND adjust = ${args.adjust}
          AND trade_date >= ${start}::date
          AND trade_date <= ${end}::date
        ORDER BY trade_date DESC,
          CASE source
            WHEN 'stock_tx' THEN 0
            WHEN 'stock_em' THEN 1
            WHEN 'stock_sina' THEN 2
            ELSE 9
          END
        LIMIT ${args.limit}
      `);

      const rows = (res.rows ?? [])
        .map((r) => ({
          trade_date: r.trade_date,
          open: num(r.open),
          high: num(r.high),
          low: num(r.low),
          close: num(r.close),
          volume: num(r.volume),
          amount: num(r.amount),
          pct_change: num(r.pct_change),
        }))
        .reverse();

      return {
        symbol: args.symbol,
        adjust: args.adjust,
        start_date: start,
        end_date: end,
        rows: rows.length,
        quotes: rows,
      };
    }

    case "get_a_share_risk": {
      const args = GetAShareRiskSchema.parse(rawArgs ?? {});
      const cutoff = new Date(Date.now() - 800 * 86_400_000)
        .toISOString()
        .slice(0, 10);

      const masterRows = await db
        .select({
          stockCode: bpStockMaster.stockCode,
          name: bpStockMaster.name,
          market: bpStockMaster.market,
          industryL1: bpStockMaster.industryL1,
        })
        .from(bpStockMaster)
        .where(eq(bpStockMaster.stockCode, args.symbol))
        .limit(1);

      const [stockRes, benchRes] = await Promise.all([
        db.execute<{ trade_date: string; close: string }>(sql`
          SELECT DISTINCT ON (trade_date) trade_date::text AS trade_date, close
          FROM bp_stock_quote_daily
          WHERE symbol = ${args.symbol}
            AND adjust = 'hfq'
            AND close IS NOT NULL
            AND trade_date >= ${cutoff}::date
          ORDER BY trade_date ASC,
            CASE source WHEN 'stock_tx' THEN 0 WHEN 'stock_em' THEN 1 ELSE 9 END
        `),
        db.execute<{ trade_date: string; close: string }>(sql`
          SELECT DISTINCT ON (trade_date) trade_date::text AS trade_date, close
          FROM bp_index_quote_daily
          WHERE symbol = '000300'
            AND adjust = 'bfq'
            AND close IS NOT NULL
            AND trade_date >= ${cutoff}::date
          ORDER BY trade_date ASC,
            CASE source WHEN 'csindex_perf' THEN 0 WHEN 'cn_index_em' THEN 1 ELSE 9 END
        `),
      ]);

      const assetPairs = (stockRes.rows ?? [])
        .map((r) => ({ date: r.trade_date, close: Number(r.close) }))
        .filter((x) => Number.isFinite(x.close) && x.close > 0);
      const benchPairs = (benchRes.rows ?? [])
        .map((r) => ({ date: r.trade_date, close: Number(r.close) }))
        .filter((x) => Number.isFinite(x.close) && x.close > 0);

      const metrics = computeSampleVolAndBeta(assetPairs, benchPairs, args.window);
      return {
        symbol: args.symbol,
        name: masterRows[0]?.name ?? null,
        market: masterRows[0]?.market ?? null,
        industry_l1: masterRows[0]?.industryL1 ?? null,
        benchmark: "000300",
        window: args.window,
        basis: "hfq",
        ...metrics,
      };
    }

    case "search_indices": {
      const args = SearchIndicesSchema.parse(rawArgs ?? {});
      const like = args.q ? `%${args.q}%` : null;
      const rows = await db
        .select({
          index_code: bpIndexMaster.indexCode,
          name: bpIndexMaster.name,
          market: bpIndexMaster.market,
          index_type: bpIndexMaster.indexType,
          industry: bpIndexMaster.industry,
          trade_date: bpIndexValuationLatest.tradeDate,
          pe_ttm: bpIndexValuationLatest.peTtm,
          pb: bpIndexValuationLatest.pb,
          dividend_yield_ttm: bpIndexValuationLatest.dividendYieldTtm,
          roe_ttm: bpIndexValuationLatest.roeTtm,
          pe_percentile_5y: bpIndexValuationLatest.pePercentile,
          pb_percentile_5y: bpIndexValuationLatest.pbPercentile,
          close_price: bpIndexValuationLatest.closePrice,
        })
        .from(bpIndexMaster)
        .leftJoin(
          bpIndexValuationLatest,
          eq(bpIndexValuationLatest.indexCode, bpIndexMaster.indexCode),
        )
        .where(
          and(
            eq(bpIndexMaster.isActive, true),
            like
              ? or(
                  ilike(bpIndexMaster.indexCode, like),
                  ilike(bpIndexMaster.name, like),
                )
              : undefined,
            args.index_type ? eq(bpIndexMaster.indexType, args.index_type) : undefined,
            args.only_with_valuation
              ? sql`${bpIndexValuationLatest.indexCode} IS NOT NULL`
              : undefined,
          ),
        )
        .orderBy(bpIndexMaster.indexCode)
        .limit(args.limit);

      return {
        count: rows.length,
        items: rows.map((r) => ({
          ...r,
          trade_date: isoDate(r.trade_date),
          pe_ttm: num(r.pe_ttm),
          pb: num(r.pb),
          dividend_yield_ttm: num(r.dividend_yield_ttm),
          roe_ttm: num(r.roe_ttm),
          pe_percentile_5y: num(r.pe_percentile_5y),
          pb_percentile_5y: num(r.pb_percentile_5y),
          close_price: num(r.close_price),
        })),
      };
    }

    case "get_index_valuation": {
      const args = GetIndexValuationSchema.parse(rawArgs ?? {});
      const code = await resolveCanonicalIndexCode(args.index_code);
      const { start, end } = clampDateWindow3Y(args.start_date, args.end_date);

      const masterRows = await db
        .select({
          index_code: bpIndexMaster.indexCode,
          name: bpIndexMaster.name,
          market: bpIndexMaster.market,
          index_type: bpIndexMaster.indexType,
          publisher: bpIndexMaster.publisher,
        })
        .from(bpIndexMaster)
        .where(eq(bpIndexMaster.indexCode, code))
        .limit(1);

      if (!masterRows[0]) {
        throw new Error(`未找到指数 ${args.index_code}`);
      }

      const [latestRows, pctRows, seriesRows] = await Promise.all([
        db
          .select()
          .from(bpIndexValuationLatest)
          .where(eq(bpIndexValuationLatest.indexCode, code))
          .limit(1),
        db
          .select()
          .from(bpIndexPercentile)
          .where(
            and(
              eq(bpIndexPercentile.indexCode, code),
              eq(bpIndexPercentile.metric, args.metric),
              eq(bpIndexPercentile.windowKey, args.window),
            ),
          )
          .orderBy(desc(bpIndexPercentile.asOfDate))
          .limit(1),
        db
          .select({
            trade_date: bpIndexValuationSeries.tradeDate,
            value: bpIndexValuationSeries.value,
          })
          .from(bpIndexValuationSeries)
          .where(
            and(
              eq(bpIndexValuationSeries.indexCode, code),
              eq(bpIndexValuationSeries.metric, args.metric),
              gte(bpIndexValuationSeries.tradeDate, start),
              lte(bpIndexValuationSeries.tradeDate, end),
            ),
          )
          .orderBy(desc(bpIndexValuationSeries.tradeDate))
          .limit(args.limit),
      ]);

      const latest = latestRows[0];
      const pct = pctRows[0];

      return {
        index: masterRows[0],
        latest: latest
          ? {
              trade_date: isoDate(latest.tradeDate),
              pe_ttm: num(latest.peTtm),
              pb: num(latest.pb),
              dividend_yield_ttm: num(latest.dividendYieldTtm),
              roe_ttm: num(latest.roeTtm),
              erp: num(latest.erp),
              close_price: num(latest.closePrice),
            }
          : null,
        percentile: pct
          ? {
              metric: pct.metric,
              window: pct.windowKey,
              as_of_date: isoDate(pct.asOfDate),
              pct: num(pct.pct),
              mean: num(pct.mean),
              p20: num(pct.p20),
              p50: num(pct.p50),
              p80: num(pct.p80),
              sample_size: pct.sampleSize,
            }
          : null,
        series: seriesRows
          .map((s) => ({
            trade_date: isoDate(s.trade_date),
            value: num(s.value),
          }))
          .reverse(),
      };
    }

    case "get_market_mvi": {
      const args = GetMarketMviSchema.parse(rawArgs ?? {});
      const rows = await db
        .select()
        .from(bpMviDaily)
        .orderBy(desc(bpMviDaily.tradeDate))
        .limit(args.days);

      if (rows.length > 0) {
        const latest = rows[0]!;
        return {
          method_version: latest.methodVersion,
          direction_note: "0 = 极度低估（偏左机会区），100 = 极度高估（偏右危险区）",
          latest: {
            trade_date: isoDate(latest.tradeDate),
            mvi: num(latest.mvi),
            valuation_score: num(latest.valuationScore),
            risk_score: num(latest.riskScore),
            regime: latest.regime,
            ic_val_1y: num(latest.icVal1y),
            ic_risk_1y: num(latest.icRisk1y),
            ic_mvi_1y: num(latest.icMvi1y),
            icir_1y: num(latest.icir1y),
          },
          history: rows
            .map((r) => ({
              trade_date: isoDate(r.tradeDate),
              mvi: num(r.mvi),
              valuation_score: num(r.valuationScore),
              risk_score: num(r.riskScore),
            }))
            .reverse(),
        };
      }

      const legacy = await db
        .select()
        .from(bpMarketValuationIndex)
        .orderBy(desc(bpMarketValuationIndex.asOf))
        .limit(Math.min(52, args.days));

      const top = legacy[0];
      return {
        method_version: "legacy_weekly",
        latest: top
          ? {
              trade_date: isoDate(top.asOf),
              mvi: num(top.mvi),
              risk_score: num(top.riskScore),
              regime: top.zone,
            }
          : null,
        history: legacy
          .map((r) => ({
            trade_date: isoDate(r.asOf),
            mvi: num(r.mvi),
            risk_score: num(r.riskScore),
          }))
          .reverse(),
      };
    }

    case "search_mutual_funds": {
      const args = SearchMutualFundsSchema.parse(rawArgs ?? {});
      const like = `%${args.q}%`;
      const rows = await db
        .select({
          fund_code: bpFundMaster.fundCode,
          name: bpFundMaster.name,
          company_name: bpFundMaster.companyName,
          is_etf: bpFundMaster.isEtf,
          manager: bpFundMaster.manager,
          fund_type: bpFundMaster.fundType,
          fund_scale: bpFundMaster.fundScale,
          benchmark: bpFundMaster.benchmark,
          ret_1y: bpFundRisk.ret1y,
          tracking_error_1y: bpFundRisk.trackingError1y,
          info_ratio_1y: bpFundRisk.infoRatio1y,
        })
        .from(bpFundMaster)
        .leftJoin(bpFundRisk, eq(bpFundRisk.fundCode, bpFundMaster.fundCode))
        .where(
          and(
            or(ilike(bpFundMaster.fundCode, like), ilike(bpFundMaster.name, like)),
            args.is_etf !== undefined ? eq(bpFundMaster.isEtf, args.is_etf) : undefined,
          ),
        )
        .orderBy(desc(bpFundMaster.fundScale), asc(bpFundMaster.fundCode))
        .limit(args.limit);

      return {
        count: rows.length,
        items: rows.map((r) => ({
          ...r,
          fund_scale: num(r.fund_scale),
          ret_1y: num(r.ret_1y),
          tracking_error_1y: num(r.tracking_error_1y),
          info_ratio_1y: num(r.info_ratio_1y),
        })),
      };
    }

    case "get_fund_nav_and_risk": {
      const args = GetFundNavSchema.parse(rawArgs ?? {});
      const { start, end } = clampDateWindow3Y(args.start_date, args.end_date);

      const [masterRows, perfRows, riskRows, navRows] = await Promise.all([
        db
          .select()
          .from(bpFundMaster)
          .where(eq(bpFundMaster.fundCode, args.fund_code))
          .limit(1),
        db
          .select()
          .from(bpFundPerformance)
          .where(eq(bpFundPerformance.fundCode, args.fund_code))
          .orderBy(desc(bpFundPerformance.asOf))
          .limit(1),
        db
          .select()
          .from(bpFundRisk)
          .where(eq(bpFundRisk.fundCode, args.fund_code))
          .limit(1),
        db
          .select({
            trade_date: bpFundNavDaily.tradeDate,
            nav: bpFundNavDaily.nav,
            acc_nav: bpFundNavDaily.accNav,
          })
          .from(bpFundNavDaily)
          .where(
            and(
              eq(bpFundNavDaily.fundCode, args.fund_code),
              gte(bpFundNavDaily.tradeDate, start),
              lte(bpFundNavDaily.tradeDate, end),
            ),
          )
          .orderBy(desc(bpFundNavDaily.tradeDate))
          .limit(args.limit),
      ]);

      const master = masterRows[0];
      if (!master) {
        throw new Error(`未找到基金 ${args.fund_code}`);
      }
      const perf = perfRows[0];
      const risk = riskRows[0];

      return {
        fund: {
          fund_code: master.fundCode,
          name: master.name,
          company_name: master.companyName,
          is_etf: master.isEtf,
          manager: master.manager,
          fund_type: master.fundType,
          management_fee: num(master.managementFee),
          custody_fee: num(master.custodyFee),
          established_date: isoDate(master.establishedDate),
          fund_scale: num(master.fundScale),
          benchmark: master.benchmark,
        },
        performance: perf
          ? {
              as_of: isoDate(perf.asOf),
              ret_1m: num(perf.ret1m),
              ret_3m: num(perf.ret3m),
              ret_6m: num(perf.ret6m),
              ret_12m: num(perf.ret12m),
              ret_3y: num(perf.ret3y),
              ytd: num(perf.ytd),
            }
          : null,
        risk: risk
          ? {
              as_of: isoDate(risk.asOf),
              benchmark_code: risk.benchmarkCode,
              ret_1y: num(risk.ret1y),
              ann_vol_1y: num(risk.annVol1y),
              max_dd_1y: num(risk.maxDd1y),
              tracking_error_1y: num(risk.trackingError1y),
              info_ratio_1y: num(risk.infoRatio1y),
            }
          : null,
        nav_history: navRows
          .map((n) => ({
            trade_date: isoDate(n.trade_date),
            nav: num(n.nav),
            acc_nav: num(n.acc_nav),
          }))
          .reverse(),
      };
    }

    default:
      throw new Error(`未知工具: ${toolName}`);
  }
}
