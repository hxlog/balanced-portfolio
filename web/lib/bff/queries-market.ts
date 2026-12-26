import { and, asc, desc, eq, gte, ilike, lte, or, sql } from "drizzle-orm";
import { db } from "@/lib/db";
import {
  bpAssetCoverage,
  bpCryptoCorrDaily,
  bpCryptoFactorIcDaily,
  bpCryptoMeta,
  bpCryptoOiDaily,
  bpCryptoPriceDaily,
  bpCryptoTopRatioHistory,
  bpEtfMaster,
  bpFundMaster,
  bpIndexAlias,
  bpIndexConfig,
  bpIndexMaster,
  bpMacroSeries,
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

export async function queryCryptoAnalytics(days = 365) {
  const safeDays = Math.min(730, Math.max(30, Math.trunc(days)));
  const cutoffDate = new Date(Date.now() - safeDays * 86400_000)
    .toISOString()
    .slice(0, 10);

  // 1) Binance OI & Top-Trader daily series
  const oiRows = await db
    .select()
    .from(bpCryptoOiDaily)
    .where(gte(bpCryptoOiDaily.tradeDate, cutoffDate))
    .orderBy(asc(bpCryptoOiDaily.tradeDate));

  const oiByAsset: Record<
    string,
    Array<{
      trade_date: string;
      oi_contracts: number | null;
      oi_notional_usd: number | null;
      top_account_ratio: number | null;
      top_position_ratio: number | null;
      long_short_account_ratio: number | null;
      funding_rate_avg: number | null;
      close_price: number | null;
    }>
  > = {};
  for (const r of oiRows) {
    const arr = oiByAsset[r.asset] ?? [];
    arr.push({
      trade_date: isoDate(r.tradeDate)!,
      oi_contracts: r.oiContracts ?? null,
      oi_notional_usd: r.oiNotionalUsd ?? null,
      top_account_ratio: r.topAccountRatio ?? null,
      top_position_ratio: r.topPositionRatio ?? null,
      long_short_account_ratio: r.longShortAccountRatio ?? null,
      funding_rate_avg: r.fundingRateAvg ?? null,
      close_price: r.closePrice ?? null,
    });
    oiByAsset[r.asset] = arr;
  }

  // 2) Top-trader high-frequency ratio history (recent 14d for BTCUSDT / ETHUSDT)
  const ratioCutoff = new Date(Date.now() - 14 * 86400_000);
  const topRatioRows = await db
    .select({
      contractCode: bpCryptoTopRatioHistory.contractCode,
      ts: bpCryptoTopRatioHistory.ts,
      topAccountRatio: bpCryptoTopRatioHistory.topAccountRatio,
      topPositionRatio: bpCryptoTopRatioHistory.topPositionRatio,
    })
    .from(bpCryptoTopRatioHistory)
    .where(gte(bpCryptoTopRatioHistory.ts, ratioCutoff))
    .orderBy(asc(bpCryptoTopRatioHistory.ts))
    .limit(1000);

  // 3) Forward-return Rank IC / ICIR table
  const latestIcDateRows = await db
    .select({ maxAsOf: sql<string | null>`max(${bpCryptoFactorIcDaily.asOf})` })
    .from(bpCryptoFactorIcDaily);
  const latestIcAsOf = latestIcDateRows[0]?.maxAsOf ?? null;

  const factorIcLatest = latestIcAsOf
    ? await db
        .select()
        .from(bpCryptoFactorIcDaily)
        .where(eq(bpCryptoFactorIcDaily.asOf, latestIcAsOf))
        .orderBy(
          bpCryptoFactorIcDaily.asset,
          bpCryptoFactorIcDaily.factorName,
          bpCryptoFactorIcDaily.horizonDays,
        )
    : [];

  const factorIcHistory = await db
    .select()
    .from(bpCryptoFactorIcDaily)
    .where(gte(bpCryptoFactorIcDaily.asOf, cutoffDate))
    .orderBy(asc(bpCryptoFactorIcDaily.asOf))
    .limit(1200);

  // 4) 5m futures snapshot latest per contract + funding
  const snapshotRes = await db.execute<{
    contract_code: string;
    base_asset: string;
    oi_notional_rank: number | null;
    captured_at: string;
    mark_price: number | null;
    index_price: number | null;
    oi_contracts: number | null;
    oi_notional: number | null;
    long_short_ratio: number | null;
    taker_buy_sell_ratio: number | null;
    basis_pct: number | null;
    top_account_ratio: string | null;
    top_position_ratio: string | null;
    funding_rate: string | null;
  }>(sql`
    SELECT DISTINCT ON (s.contract_code)
           s.contract_code, c.base_asset, c.oi_notional_rank,
           s.captured_at, s.mark_price, s.index_price,
           s.oi_contracts, s.oi_notional, s.long_short_ratio,
           s.taker_buy_sell_ratio, s.basis_pct,
           s.top_account_ratio, s.top_position_ratio,
           f.funding_rate
    FROM bp_crypto_futures_snapshot_5m s
    JOIN bp_crypto_contract c USING (contract_code)
    LEFT JOIN LATERAL (
      SELECT fh.funding_rate
      FROM bp_crypto_funding_history fh
      WHERE fh.contract_code = s.contract_code
      ORDER BY fh.funding_time DESC
      LIMIT 1
    ) f ON TRUE
    WHERE c.is_active
    ORDER BY s.contract_code, s.captured_at DESC
    LIMIT 40
  `);

  // 5) Rolling correlations + BTC/DXY prices + meta
  const [metaRows, corrRows, priceRows, macroDxyRows] = await Promise.all([
    db.select().from(bpCryptoMeta),
    db
      .select()
      .from(bpCryptoCorrDaily)
      .where(gte(bpCryptoCorrDaily.tradeDate, cutoffDate))
      .orderBy(asc(bpCryptoCorrDaily.tradeDate)),
    db
      .select()
      .from(bpCryptoPriceDaily)
      .where(gte(bpCryptoPriceDaily.tradeDate, cutoffDate))
      .orderBy(asc(bpCryptoPriceDaily.tradeDate)),
    db
      .select()
      .from(bpMacroSeries)
      .where(
        and(
          or(
            eq(bpMacroSeries.seriesCode, "dxy"),
            eq(bpMacroSeries.seriesCode, "DX-Y.NYB"),
          ),
          gte(bpMacroSeries.tradeDate, cutoffDate),
        ),
      )
      .orderBy(asc(bpMacroSeries.tradeDate)),
  ]);

  const meta = Object.fromEntries(metaRows.map((m) => [m.key, m.value]));

  return {
    oi_daily: oiByAsset,
    top_ratio_history: topRatioRows.map((r) => ({
      contract_code: r.contractCode,
      ts: r.ts instanceof Date ? r.ts.toISOString() : String(r.ts),
      top_account_ratio: num(r.topAccountRatio),
      top_position_ratio: num(r.topPositionRatio),
    })),
    factor_ic: {
      as_of: isoDate(latestIcAsOf),
      latest: factorIcLatest.map((r) => ({
        as_of: isoDate(r.asOf),
        asset: r.asset,
        factor_name: r.factorName,
        horizon_days: r.horizonDays,
        rank_ic: r.rankIc,
        pearson_ic: r.pearsonIc,
        icir: r.icir,
        t_stat: r.tStat,
        p_value: r.pValue,
        sample_n: r.sampleN,
        window_days: r.windowDays,
      })),
      history: factorIcHistory.map((r) => ({
        as_of: isoDate(r.asOf),
        asset: r.asset,
        factor_name: r.factorName,
        horizon_days: r.horizonDays,
        rank_ic: r.rankIc,
        icir: r.icir,
      })),
    },
    futures_contracts: (snapshotRes.rows ?? []).map((r) => ({
      contract_code: r.contract_code,
      base_asset: r.base_asset,
      oi_notional_rank: r.oi_notional_rank,
      captured_at: r.captured_at,
      mark_price: r.mark_price,
      index_price: r.index_price,
      oi_contracts: r.oi_contracts,
      oi_notional: r.oi_notional,
      long_short_ratio: r.long_short_ratio,
      taker_buy_sell_ratio: r.taker_buy_sell_ratio,
      basis_pct: r.basis_pct,
      top_account_ratio: num(r.top_account_ratio),
      top_position_ratio: num(r.top_position_ratio),
      funding_rate: num(r.funding_rate),
    })),
    correlations: corrRows.map((c) => ({
      trade_date: isoDate(c.tradeDate),
      pair_key: c.pairKey,
      asset_a: c.assetA,
      asset_b: c.assetB,
      method: c.method,
      corr_3m: num(c.corr3m),
      corr_6m: num(c.corr6m),
      corr_9m: num(c.corr9m),
      corr_12m: num(c.corr12m),
    })),
    prices: priceRows.map((p) => ({
      trade_date: isoDate(p.tradeDate),
      symbol: p.symbol,
      close: num(p.close),
    })),
    dxy_macro: macroDxyRows.map((m) => ({
      trade_date: isoDate(m.tradeDate),
      series_code: m.seriesCode,
      value: num(m.value),
    })),
    meta,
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
  const adjust = ["bfq", "qfq", "hfq"].includes((params.adjust ?? "").toLowerCase())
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
        adjust_modes: r.adjustModes ?? ["bfq", "qfq", "hfq"],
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
