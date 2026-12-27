import { and, asc, desc, eq, inArray, or, sql } from "drizzle-orm";
import { db } from "@/lib/db";
import {
  bpAdminSettings,
  bpAuditLog,
  bpBacktestCov,
  bpBacktestMetric,
  bpBacktestNav,
  bpBasket,
  bpPortfolio,
} from "@/lib/db/schema";
import { trustedBasketResult } from "@/lib/bff/basket-trust";

export const DEFAULT_RISK_FREE_RATE = 0.015;
export const DEFAULT_REBALANCE_BAND = 0.05;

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

export async function getAdminSetting(key: string): Promise<Record<string, unknown> | null> {
  const rows = await db
    .select({ value: bpAdminSettings.value })
    .from(bpAdminSettings)
    .where(eq(bpAdminSettings.key, key))
    .limit(1);
  return rows[0]?.value ?? null;
}

export async function getDefaultRiskFreeRate(): Promise<number> {
  try {
    const val = await getAdminSetting("default_risk_free_rate");
    const rate = num(val?.rate);
    if (rate !== null && rate >= 0 && rate <= 0.1) return rate;
  } catch {
    /* fallback to 1.5% */
  }
  return DEFAULT_RISK_FREE_RATE;
}

export async function upsertAdminSetting(params: {
  key: string;
  value: Record<string, unknown>;
  description?: string;
  updatedBy: number | null;
}) {
  await db
    .insert(bpAdminSettings)
    .values({
      key: params.key,
      value: params.value,
      description: params.description ?? null,
      updatedBy: params.updatedBy,
      updatedAt: new Date(),
    })
    .onConflictDoUpdate({
      target: bpAdminSettings.key,
      set: {
        value: params.value,
        description: params.description ?? sql`${bpAdminSettings.description}`,
        updatedBy: params.updatedBy,
        updatedAt: new Date(),
      },
    });

  if (params.updatedBy !== null) {
    await db
      .insert(bpAuditLog)
      .values({
        actorUserId: params.updatedBy,
        action: "update_admin_setting",
        entityType: "bp_admin_settings",
        entityId: params.key,
        detail: params.value,
      })
      .catch(() => undefined);
  }
}

function top5Weights(weightsObj: Record<string, number> | null | undefined) {
  if (!weightsObj || typeof weightsObj !== "object") return [];
  return Object.entries(weightsObj)
    .map(([key, weight]) => ({ key, weight: Number(weight) || 0 }))
    .filter((item) => Number.isFinite(item.weight) && item.weight > 0)
    .sort((a, b) => b.weight - a.weight)
    .slice(0, 5);
}

function downsampleNav<T extends { trade_date: string; nav: number }>(
  rows: T[],
  maxPoints = 120,
): T[] {
  if (rows.length <= maxPoints) return rows;
  const step = Math.ceil(rows.length / maxPoints);
  const sampled: T[] = [];
  for (let i = 0; i < rows.length; i += step) {
    sampled.push(rows[i]!);
  }
  const last = rows[rows.length - 1]!;
  if (sampled[sampled.length - 1] !== last) sampled.push(last);
  return sampled;
}

export async function queryDashboardSummary(
  userId: number | null,
  isSuperAdmin: boolean,
) {
  const defaultRf = await getDefaultRiskFreeRate();

  const portfolioCondition = isSuperAdmin
    ? undefined
    : userId !== null
      ? or(eq(bpPortfolio.isDemo, true), eq(bpPortfolio.ownerUserId, userId))
      : eq(bpPortfolio.isDemo, true);

  // 非示例组合排在前面，示例组合（is_demo = TRUE）固定置底
  const portfolios = await db
    .select({
      portfolioId: bpPortfolio.portfolioId,
      name: bpPortfolio.name,
      description: bpPortfolio.description,
      method: bpPortfolio.method,
      ratio: bpPortfolio.ratio,
      lookbackDays: bpPortfolio.lookbackDays,
      startDate: bpPortfolio.startDate,
      effectiveStartDate: bpPortfolio.effectiveStartDate,
      benchmarkKey: bpPortfolio.benchmarkKey,
      maxWeight: bpPortfolio.maxWeight,
      rebalanceBand: bpPortfolio.rebalanceBand,
      riskFreeRate: bpPortfolio.riskFreeRate,
      isDemo: bpPortfolio.isDemo,
      ownerUserId: bpPortfolio.ownerUserId,
      status: bpPortfolio.status,
      error: bpPortfolio.error,
      dataAsOfDate: bpPortfolio.dataAsOfDate,
      displayOrder: bpPortfolio.displayOrder,
      updatedAt: bpPortfolio.updatedAt,
    })
    .from(bpPortfolio)
    .where(portfolioCondition)
    .orderBy(
      asc(bpPortfolio.isDemo),
      asc(bpPortfolio.displayOrder),
      desc(bpPortfolio.updatedAt),
    )
    .limit(50);

  const portfolioIds = portfolios.map((p) => p.portfolioId);

  const metricsMap = new Map<string, Record<string, unknown>>();
  const weightsMap = new Map<string, Array<{ key: string; weight: number }>>();
  const navMap = new Map<
    string,
    Array<{ trade_date: string; nav: number; benchmark_nav: number | null }>
  >();

  if (portfolioIds.length > 0) {
    const metricRows = await db
      .select({
        portfolioId: bpBacktestMetric.portfolioId,
        method: bpBacktestMetric.method,
        scope: bpBacktestMetric.scope,
        metrics: bpBacktestMetric.metrics,
      })
      .from(bpBacktestMetric)
      .where(
        and(
          inArray(bpBacktestMetric.portfolioId, portfolioIds),
          eq(bpBacktestMetric.scope, "portfolio"),
        ),
      );
    for (const r of metricRows) {
      metricsMap.set(`${r.portfolioId}:${r.method}`, r.metrics);
    }

    const covRows = await db
      .select({
        portfolioId: bpBacktestCov.portfolioId,
        method: bpBacktestCov.method,
        optimalWeights: bpBacktestCov.optimalWeights,
      })
      .from(bpBacktestCov)
      .where(inArray(bpBacktestCov.portfolioId, portfolioIds));
    for (const r of covRows) {
      weightsMap.set(
        `${r.portfolioId}:${r.method}`,
        top5Weights(r.optimalWeights),
      );
    }

    const navRows = await db
      .select({
        portfolioId: bpBacktestNav.portfolioId,
        method: bpBacktestNav.method,
        tradeDate: bpBacktestNav.tradeDate,
        nav: bpBacktestNav.nav,
        benchmarkNav: bpBacktestNav.benchmarkNav,
      })
      .from(bpBacktestNav)
      .where(inArray(bpBacktestNav.portfolioId, portfolioIds))
      .orderBy(bpBacktestNav.portfolioId, bpBacktestNav.tradeDate);
    for (const r of navRows) {
      const k = `${r.portfolioId}:${r.method}`;
      const list = navMap.get(k) ?? [];
      list.push({
        trade_date: isoDate(r.tradeDate)!,
        nav: r.nav,
        benchmark_nav: r.benchmarkNav ?? null,
      });
      navMap.set(k, list);
    }
  }

  const portfolioSummaries = portfolios.map((p) => {
    const key = `${p.portfolioId}:${p.method}`;
    const m = metricsMap.get(key) ?? null;
    const rawNav = navMap.get(key) ?? [];
    return {
      portfolio_id: p.portfolioId,
      name: p.name,
      description: p.description,
      method: p.method,
      ratio: p.ratio,
      lookback_days: p.lookbackDays,
      start_date: isoDate(p.startDate),
      effective_start_date: isoDate(p.effectiveStartDate),
      benchmark_key: p.benchmarkKey,
      max_weight: num(p.maxWeight),
      rebalance_band: num(p.rebalanceBand) ?? DEFAULT_REBALANCE_BAND,
      risk_free_rate: num(p.riskFreeRate) ?? defaultRf,
      is_demo: p.isDemo,
      status: p.status,
      error: p.error,
      data_as_of_date: isoDate(p.dataAsOfDate),
      metrics: m,
      top_weights: weightsMap.get(key) ?? [],
      nav_sparkline: downsampleNav(rawNav, 120),
    };
  });

  // 一篮子资产同样遵循：用户自建篮子在前，示例篮子（is_demo = TRUE）固定置底
  const basketCondition = isSuperAdmin
    ? undefined
    : userId !== null
      ? or(eq(bpBasket.isDemo, true), eq(bpBasket.ownerUserId, userId))
      : eq(bpBasket.isDemo, true);

  const baskets = await db
    .select({
      basketId: bpBasket.basketId,
      ownerUserId: bpBasket.ownerUserId,
      name: bpBasket.name,
      description: bpBasket.description,
      method: bpBasket.method,
      assets: bpBasket.assets,
      params: bpBasket.params,
      latestResult: bpBasket.latestResult,
      isDemo: bpBasket.isDemo,
      displayOrder: bpBasket.displayOrder,
      updatedAt: bpBasket.updatedAt,
    })
    .from(bpBasket)
    .where(basketCondition)
    .orderBy(
      asc(bpBasket.isDemo),
      asc(bpBasket.displayOrder),
      desc(bpBasket.updatedAt),
    )
    .limit(50);

  const basketSummaries = baskets.map((b) => {
    // 与服务端列表接口同口径：只信任服务端生成（generated_by='server'/schema_version=1）
    // 且 method/资产指纹对应当前定义的结果，防止被客户端伪造的 latest_result 进入公开摘要。
    const trusted = trustedBasketResult(b.latestResult, {
      method: b.method,
      assets: b.assets,
      params: b.params,
    });
    const lr = (trusted ?? {}) as Record<string, unknown>;
    const rawWeights = Array.isArray(lr.weights)
      ? (lr.weights as Array<{ symbol?: string; source?: string; weight?: number }>)
      : [];
    const topWeights = rawWeights
      .map((w) => ({
        key: w.symbol || "",
        weight: Number(w.weight) || 0,
      }))
      .filter((w) => w.key && w.weight > 0)
      .sort((a, b2) => b2.weight - a.weight)
      .slice(0, 5);

    const rawNav = Array.isArray(lr.nav)
      ? (lr.nav as Array<{ trade_date: string; nav: number }>)
      : [];

    return {
      basket_id: b.basketId,
      name: b.name,
      description: b.description,
      method: b.method,
      assets: b.assets,
      params: b.params,
      is_demo: b.isDemo,
      as_of: trusted ? ((lr.as_of as string | undefined) ?? null) : null,
      metrics: trusted && lr.as_of
        ? {
            annualized_return: num(lr.annualized_return),
            annualized_vol: num(lr.annualized_vol),
            max_drawdown: num(lr.max_drawdown),
            sharpe: num(lr.sharpe),
            sortino: num(lr.sortino),
            calmar: num(lr.calmar),
            rebalance_count: num(lr.rebalance_count),
          }
        : null,
      top_weights: topWeights,
      nav_sparkline: downsampleNav(rawNav, 120),
    };
  });

  return {
    default_risk_free_rate: defaultRf,
    default_rebalance_band: DEFAULT_REBALANCE_BAND,
    portfolios: portfolioSummaries,
    baskets: basketSummaries,
  };
}
