import { and, asc, desc, eq, gte, ilike, lte, or, sql } from "drizzle-orm";
import { db } from "@/lib/db";
import {
  bpAssetCoverage,
  bpCryptoIcPublished,
  bpEtfMaster,
  bpFundMaster,
  bpIndexAlias,
  bpIndexConfig,
  bpIndexMaster,
  bpOtcDeal,
  bpStockMaster,
  bpTradingCalendar,
} from "@/lib/db/schema";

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

function mapPublishedIc(r: {
  asOf: unknown; asset: string; factorName: string; horizonDays: number;
  rankIc: number | null; pearsonIc: number | null; icir: number | null;
  tStat: number | null; pValue: number | null; sampleN: number | null;
  windowDays: number | null; labelMaturedAt: unknown;
}) {
  return {
    as_of: isoDate(r.asOf),
    asset: r.asset,
    factor_name: r.factorName,
    horizon_days: r.horizonDays,
    rank_ic: num(r.rankIc),
    pearson_ic: num(r.pearsonIc),
    icir: num(r.icir),
    t_stat: num(r.tStat),
    p_value: num(r.pValue),
    sample_n: r.sampleN == null ? null : Number(r.sampleN),
    window_days: r.windowDays == null ? null : Number(r.windowDays),
    label_matured_at: isoDate(r.labelMaturedAt),
  };
}

/**
 * 公开加密因子 IC 契约（/api/bff/crypto/ic）：只读已审批发布视图 bp_crypto_ic_published，
 * 返回最新 as_of 快照（latest）与窗口内历史（history，升序）。视图为空时返回空数组。
 */
export async function queryCryptoIc(days = 365) {
  const safeDays = Math.min(1095, Math.max(30, Math.trunc(days)));
  const cutoffDate = new Date(Date.now() - safeDays * 86400_000).toISOString().slice(0, 10);
  const latestDateRows = await db
    .select({ maxAsOf: sql<string | null>`max(${bpCryptoIcPublished.asOf})` })
    .from(bpCryptoIcPublished);
  const latestAsOf = latestDateRows[0]?.maxAsOf ?? null;
  const latest = latestAsOf
    ? await db
        .select()
        .from(bpCryptoIcPublished)
        .where(eq(bpCryptoIcPublished.asOf, latestAsOf))
        .orderBy(
          asc(bpCryptoIcPublished.asset),
          asc(bpCryptoIcPublished.factorName),
          asc(bpCryptoIcPublished.horizonDays),
        )
        .limit(500)
    : [];
  // 每个 as_of 最多 2 资产 × 4 因子 × 4 期限 = 32 行；按请求天数动态定上限（留 25% 余量），
  // 避免固定 2000 行只覆盖约 2 个月却在 days=365 时静默丢历史。超限时显式返回 truncated。
  const maxRows = Math.min(60000, Math.ceil(safeDays * 32 * 1.25) + 128);
  const historyDesc = await db
    .select()
    .from(bpCryptoIcPublished)
    .where(gte(bpCryptoIcPublished.asOf, cutoffDate))
    .orderBy(desc(bpCryptoIcPublished.asOf))
    .limit(maxRows + 1);
  const truncated = historyDesc.length > maxRows;
  const kept = truncated ? historyDesc.slice(0, maxRows) : historyDesc;
  return {
    as_of: isoDate(latestAsOf),
    latest: latest.map(mapPublishedIc),
    history: kept.slice().reverse().map((r) => {
      const m = mapPublishedIc(r);
      return {
        as_of: m.as_of,
        asset: m.asset,
        factor_name: m.factor_name,
        horizon_days: m.horizon_days,
        rank_ic: m.rank_ic,
        icir: m.icir,
      };
    }),
    truncated,
  };
}

export async function queryOtcDeals(
  userId: number | null,
  isSuperAdmin: boolean,
) {
  const condition = isSuperAdmin
    ? undefined
    : userId !== null
      ? or(eq(bpOtcDeal.isExample, true), eq(bpOtcDeal.ownerUserId, userId))
      : eq(bpOtcDeal.isExample, true);

  const deals = await db
    .select({
      dealId: bpOtcDeal.dealId,
      name: bpOtcDeal.name,
      productType: bpOtcDeal.productType,
      engine: bpOtcDeal.engine,
      underlyingSymbol: bpOtcDeal.underlyingSymbol,
      underlyingSource: bpOtcDeal.underlyingSource,
      terms: bpOtcDeal.terms,
      isExample: bpOtcDeal.isExample,
      ownerUserId: bpOtcDeal.ownerUserId,
      lastPrice: bpOtcDeal.lastPrice,
      lastPresentNotional: bpOtcDeal.lastPresentNotional,
      lastGreeks: bpOtcDeal.lastGreeks,
      lastStatus: bpOtcDeal.lastStatus,
      lastValuedAt: bpOtcDeal.lastValuedAt,
      createdAt: bpOtcDeal.createdAt,
      updatedAt: bpOtcDeal.updatedAt,
    })
    .from(bpOtcDeal)
    .where(condition)
    .orderBy(asc(bpOtcDeal.isExample), desc(bpOtcDeal.updatedAt))
    .limit(50);

  return deals.map((d) => ({
    deal_id: d.dealId,
    name: d.name,
    product_type: d.productType,
    engine: d.engine,
    underlying_symbol: d.underlyingSymbol,
    underlying_source: d.underlyingSource,
    terms: d.terms,
    is_example: d.isExample,
    owner_user_id: d.ownerUserId,
    last_price: num(d.lastPrice),
    last_present_notional: num(d.lastPresentNotional),
    last_greeks: d.lastGreeks,
    last_status: d.lastStatus,
    last_valued_at:
      d.lastValuedAt instanceof Date ? d.lastValuedAt.toISOString() : null,
    created_at: d.createdAt.toISOString(),
    updated_at: d.updatedAt.toISOString(),
  }));
}

export async function queryTradingCalendar(dfrom: string, dto: string) {
  const rows = await db
    .select({
      calDate: bpTradingCalendar.calDate,
      isTrading: bpTradingCalendar.isTrading,
      confidence: bpTradingCalendar.confidence,
      note: bpTradingCalendar.note,
    })
    .from(bpTradingCalendar)
    .where(
      and(
        eq(bpTradingCalendar.market, "CN"),
        gte(bpTradingCalendar.calDate, dfrom),
        lte(bpTradingCalendar.calDate, dto),
      ),
    )
    .orderBy(asc(bpTradingCalendar.calDate));

  let tradingDays = 0;
  let holidays = 0;
  const days = rows.map((r) => {
    const dtStr = isoDate(r.calDate)!;
    const dow = new Date(`${dtStr}T00:00:00Z`).getUTCDay();
    const isWeekend = dow === 0 || dow === 6;
    if (r.isTrading) tradingDays += 1;
    else if (!isWeekend) holidays += 1;
    return {
      date: dtStr,
      is_trading: r.isTrading,
      is_weekend: isWeekend,
      confidence: r.confidence,
      note: r.note,
    };
  });

  return {
    market: "CN",
    from: dfrom,
    to: dto,
    trading_days_count: tradingDays,
    weekday_holidays_count: holidays,
    days,
  };
}

export type AssetSearchCategory = "stock" | "index" | "etf" | "fund" | "macro";

export interface AssetSearchResultItem {
  category: AssetSearchCategory;
  category_label: string;
  code: string;
  name: string;
  market: string;
  sub_category: string | null;
  last_date: string | null;
  adjust_modes: string[];
}

export async function queryAssetsLazySearch(params: {
  q?: string | null;
  category?: string | null;
  market?: string | null;
  industry?: string | null;
  adjust?: string | null;
  limit?: number;
  offset?: number;
}): Promise<{
  items: AssetSearchResultItem[];
  total: number;
  limit: number;
  offset: number;
}> {
  const keyword = (params.q ?? "").trim();
  const category = (params.category ?? "").trim().toLowerCase() || null;
  const market = (params.market ?? "").trim().toUpperCase() || null;
  const industry = (params.industry ?? "").trim() || null;
  const adjust = ["bfq", "hfq"].includes((params.adjust ?? "").toLowerCase())
    ? (params.adjust as string).toLowerCase()
    : "bfq";
  const limit = Math.min(30, Math.max(1, Math.trunc(params.limit ?? 30)));
  const offset = Math.max(0, Math.trunc(params.offset ?? 0));

  if (keyword.length < 2 && !category && !market && !industry) {
    throw new Error("LAZY_SEARCH_FILTER_REQUIRED");
  }

  const like = `%${keyword}%`;
  const includeAll = !category;
  const items: AssetSearchResultItem[] = [];

  if (includeAll || category === "stock") {
    const stockRows = await db
      .select({
        code: bpStockMaster.stockCode,
        name: bpStockMaster.name,
        market: bpStockMaster.market,
        industryL1: bpStockMaster.industryL1,
        adjustModes: bpStockMaster.adjustModes,
        lastDate: bpAssetCoverage.lastDate,
      })
      .from(bpStockMaster)
      .leftJoin(
        bpAssetCoverage,
        and(
          eq(bpAssetCoverage.kind, "stock"),
          eq(bpAssetCoverage.code, bpStockMaster.stockCode),
          eq(bpAssetCoverage.adjust, adjust),
        ),
      )
      .where(
        and(
          eq(bpStockMaster.isDelisted, false),
          keyword
            ? or(
                ilike(bpStockMaster.stockCode, like),
                ilike(bpStockMaster.name, like),
              )
            : undefined,
          market ? eq(bpStockMaster.market, market) : undefined,
          industry ? eq(bpStockMaster.industryL1, industry) : undefined,
        ),
      )
      .orderBy(bpStockMaster.stockCode)
      .limit(limit)
      .offset(category === "stock" ? offset : 0);

    for (const r of stockRows) {
      items.push({
        category: "stock",
        category_label: "A股股票",
        code: r.code,
        name: r.name,
        market: r.market,
        sub_category: r.industryL1,
        last_date: isoDate(r.lastDate),
        adjust_modes: r.adjustModes ?? ["bfq", "hfq"],
      });
    }
  }

  if (includeAll || category === "index") {
    // Also match alias codes via bp_index_alias
    const indexRows = await db
      .select({
        code: bpIndexMaster.indexCode,
        name: bpIndexMaster.name,
        market: bpIndexMaster.market,
        indexType: bpIndexMaster.indexType,
        lastDate: bpAssetCoverage.lastDate,
      })
      .from(bpIndexMaster)
      .leftJoin(
        bpAssetCoverage,
        and(
          eq(bpAssetCoverage.kind, "index"),
          eq(bpAssetCoverage.code, bpIndexMaster.indexCode),
          eq(bpAssetCoverage.adjust, "bfq"),
        ),
      )
      .where(
        and(
          eq(bpIndexMaster.isActive, true),
          keyword
            ? or(
                ilike(bpIndexMaster.indexCode, like),
                ilike(bpIndexMaster.name, like),
                sql`EXISTS (SELECT 1 FROM ${bpIndexAlias} a WHERE a.canonical_code = ${bpIndexMaster.indexCode} AND a.alias_code ILIKE ${like})`,
              )
            : undefined,
          market ? eq(bpIndexMaster.market, market) : undefined,
          industry ? eq(bpIndexMaster.industry, industry) : undefined,
        ),
      )
      .orderBy(bpIndexMaster.indexCode)
      .limit(limit)
      .offset(category === "index" ? offset : 0);

    for (const r of indexRows) {
      items.push({
        category: "index",
        category_label: "指数",
        code: r.code,
        name: r.name,
        market: r.market,
        sub_category: r.indexType,
        last_date: isoDate(r.lastDate),
        adjust_modes: ["bfq"],
      });
    }
  }

  if (includeAll || category === "etf") {
    const etfRows = await db
      .select({
        code: bpEtfMaster.etfCode,
        name: bpEtfMaster.name,
        market: bpEtfMaster.market,
        subCat: bpEtfMaster.category,
        lastDate: bpAssetCoverage.lastDate,
      })
      .from(bpEtfMaster)
      .leftJoin(
        bpAssetCoverage,
        and(
          eq(bpAssetCoverage.kind, "etf"),
          eq(bpAssetCoverage.code, bpEtfMaster.etfCode),
          eq(bpAssetCoverage.adjust, "bfq"),
        ),
      )
      .where(
        and(
          keyword
            ? or(
                ilike(bpEtfMaster.etfCode, like),
                ilike(bpEtfMaster.name, like),
              )
            : undefined,
          market ? eq(bpEtfMaster.market, market) : undefined,
        ),
      )
      .orderBy(bpEtfMaster.etfCode)
      .limit(limit)
      .offset(category === "etf" ? offset : 0);

    for (const r of etfRows) {
      items.push({
        category: "etf",
        category_label: "场内ETF",
        code: r.code,
        name: r.name ?? r.code,
        market: r.market ?? "CN",
        sub_category: r.subCat,
        last_date: isoDate(r.lastDate),
        adjust_modes: ["bfq", "hfq"],
      });
    }
  }

  if (includeAll || category === "fund") {
    const fundRows = await db
      .select({
        code: bpFundMaster.fundCode,
        name: bpFundMaster.name,
        fundType: bpFundMaster.fundType,
        lastDate: bpAssetCoverage.lastDate,
      })
      .from(bpFundMaster)
      .leftJoin(
        bpAssetCoverage,
        and(
          eq(bpAssetCoverage.kind, "fund"),
          eq(bpAssetCoverage.code, bpFundMaster.fundCode),
          eq(bpAssetCoverage.adjust, ""),
        ),
      )
      .where(
        keyword
          ? or(
              ilike(bpFundMaster.fundCode, like),
              ilike(bpFundMaster.name, like),
            )
          : undefined,
      )
      .orderBy(bpFundMaster.fundCode)
      .limit(limit)
      .offset(category === "fund" ? offset : 0);

    for (const r of fundRows) {
      items.push({
        category: "fund",
        category_label: "公募基金",
        code: r.code,
        name: r.name,
        market: "CN",
        sub_category: r.fundType,
        last_date: isoDate(r.lastDate),
        adjust_modes: ["nav"],
      });
    }
  }

  if (includeAll || category === "macro") {
    const macroRows = await db
      .select({
        code: bpIndexConfig.symbol,
        name: bpIndexConfig.name,
        cat: bpIndexConfig.category,
        currency: bpIndexConfig.currency,
      })
      .from(bpIndexConfig)
      .where(
        and(
          eq(bpIndexConfig.isDeleted, 0),
          or(
            eq(bpIndexConfig.category, "bond"),
            eq(bpIndexConfig.category, "commodity"),
          ),
          keyword
            ? or(
                ilike(bpIndexConfig.symbol, like),
                ilike(bpIndexConfig.name, like),
              )
            : undefined,
        ),
      )
      .orderBy(bpIndexConfig.symbol)
      .limit(limit)
      .offset(category === "macro" ? offset : 0);

    for (const r of macroRows) {
      items.push({
        category: "macro",
        category_label: "宏观/商品/债券",
        code: r.code,
        name: r.name ?? r.code,
        market: r.currency,
        sub_category: r.cat,
        last_date: null,
        adjust_modes: ["bfq"],
      });
    }
  }

  const sliced = items.slice(0, limit);
  return {
    items: sliced,
    total: sliced.length,
    limit,
    offset,
  };
}
