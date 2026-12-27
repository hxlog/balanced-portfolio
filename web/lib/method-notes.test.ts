import { describe, expect, it } from "vitest";
import {
  DEFAULT_REBALANCE_BAND,
  DEFAULT_TRADING_DAYS,
  EXAMPLE_ANNUAL_RISK_FREE,
  METHOD_ARTICLES,
  QUADRANT_METHODS,
  SIX_BASKET_METHODS,
  airbagPayoff,
  computeAnnualizedPct,
  computeBasis,
  computePremiumPct,
  computeRollCost,
  impliedRoe,
  industryHeatEqualWeight,
  maxWeightDrift,
  positiveEmpiricalPercentile,
  rebalanceTriggered,
  riskContributionShares2,
  sameUtcCompleteTotalOi,
  spearmanRankCorrelation,
  twoAssetErcWeights,
} from "./method-notes";

describe("methodology metadata", () => {
  it("keeps exactly five articles and legacy anchors", () => {
    expect(METHOD_ARTICLES).toHaveLength(5);
    const aliases = METHOD_ARTICLES.flatMap((article) => [...article.aliases]);
    expect(aliases).toContain("六算法与回测口径");
    expect(aliases).toContain("四象限与风险平价");
    expect(aliases).toContain("指数估值与-pepb");
    expect(aliases).toContain("股指期货升贴水分析");
    expect(aliases).toContain("场外结构化产品定价");
  });

  it("exposes the six actual basket methods, not quadrant methods", () => {
    expect(SIX_BASKET_METHODS.map((method) => method.value)).toEqual([
      "risk_parity",
      "max_sharpe",
      "max_sortino",
      "min_variance",
      "equal_weight",
      "risk_budget",
    ]);
    expect(QUADRANT_METHODS.some((method) => method.value === "quadrant_inner_sharpe_outer_rp")).toBe(true);
  });

  it("keeps example parameters explicit", () => {
    expect(DEFAULT_REBALANCE_BAND).toBe(0.05);
    expect(EXAMPLE_ANNUAL_RISK_FREE).toBe(0.015);
    expect(DEFAULT_TRADING_DAYS).toBe(244);
    expect(EXAMPLE_ANNUAL_RISK_FREE / DEFAULT_TRADING_DAYS).toBeCloseTo(0.015 / 244, 12);
  });
});

describe("valuation formulas", () => {
  it("uses all finite observations with backend-identical midrank percentiles", () => {
    // 与 bp_api/quant/valuation.py::percentile 一致：仅剔除 None/NaN，不过滤非正数。
    const result = positiveEmpiricalPercentile([10, -5, 20, 0, 30], 20);
    expect(result).not.toBeNull();
    expect(result?.n).toBe(5);
    expect(result?.count).toBe(4);
    // midrank：(3 个小于 + 0.5×1 个等于) / 5 = 70%
    expect(result?.percentile).toBeCloseTo(70, 10);
    // 并列值取平均秩：三个相等值 → 50%
    expect(positiveEmpiricalPercentile([5, 5, 5], 5)?.percentile).toBeCloseTo(50, 10);
    // 当前值非有限 / 无有效样本 → null
    expect(positiveEmpiricalPercentile([1, 2], Number.NaN)).toBeNull();
    expect(positiveEmpiricalPercentile([null, undefined], 10)).toBeNull();
  });

  it("equal-weights industries and excludes partial percentile rows", () => {
    const rows = industryHeatEqualWeight([
      { industry: "A", pePct: 10, pbPct: 20 },
      { industry: "A", pePct: 30, pbPct: 40 },
      { industry: "B", pePct: null, pbPct: 50 },
      { industry: "C", pePct: 0, pbPct: 0 },
    ]);
    expect(rows).toHaveLength(2);
    const a = rows.find((row) => row.industry === "A");
    expect(a?.n).toBe(2);
    expect(a?.pePct).toBeCloseTo(20, 10);
    expect(a?.pbPct).toBeCloseTo(30, 10);
    expect(a?.score).toBeCloseTo(25, 10);
  });

  it("computes implied ROE only on the same basis", () => {
    expect(impliedRoe(2.4, 24, true)).toBeCloseTo(0.1, 12);
    expect(impliedRoe(2.4, 24, false)).toBeNull();
    expect(impliedRoe(-2.4, 24, true)).toBeNull();
  });
});

describe("risk parity / rebalance", () => {
  it("computes inverse-volatility ERC weights for two assets", () => {
    const weights = twoAssetErcWeights(0.2, 0.1);
    expect(weights).not.toBeNull();
    expect(weights?.[0]).toBeCloseTo(1 / 3, 12);
    expect(weights?.[1]).toBeCloseTo(2 / 3, 12);
  });

  it("equalizes risk contributions at ERC weights", () => {
    const shares = riskContributionShares2(1 / 3, 0.2, 0.1, 0.3);
    expect(shares).not.toBeNull();
    expect(shares?.[0]).toBeCloseTo(0.5, 10);
    expect(shares?.[1]).toBeCloseTo(0.5, 10);
  });

  it("triggers rebalance in percentage-point drift, not relative drift", () => {
    expect(DEFAULT_REBALANCE_BAND).toBe(0.05);
    expect(rebalanceTriggered([0.55, 0.45], [0.5, 0.5])).toBe(false);
    expect(rebalanceTriggered([0.5501, 0.4499], [0.5, 0.5])).toBe(true);
    expect(maxWeightDrift([0.5501, 0.4499], [0.5, 0.5])).toBeCloseTo(0.0501, 12);
  });
});

describe("CFFEX basis and roll", () => {
  it("computes S-F basis (positive = discount), premium (positive = premium) and ACT/365 annualization", () => {
    // 期货 4060 / 现货 4000 → 升水；基差 = 现货 − 期货 = −60
    const basis = computeBasis(4000, 4060);
    const premium = computePremiumPct(4060, 4000);
    expect(basis).toBe(-60);
    expect(premium).toBeCloseTo(1.5, 12);
    expect(computeAnnualizedPct(premium, 30)).toBeCloseTo(18.25, 12);
    // 期货 3940 / 现货 4000 → 贴水；基差 = +60
    expect(computeBasis(4000, 3940)).toBe(60);
    expect(computePremiumPct(3940, 4000)).toBeCloseTo(-1.5, 12);
    expect(computeAnnualizedPct(1.5, 0)).toBeNull();
  });

  it("computes long far-near roll cost per spot and reverses short", () => {
    const roll = computeRollCost(4060, 4120, 4000);
    expect(roll.longCostPoints).toBe(60);
    expect(roll.longCostPct).toBeCloseTo(1.5, 12);
    expect(roll.shortCostPoints).toBe(-60);
    expect(roll.shortCostPct).toBeCloseTo(-1.5, 12);
  });
});

describe("crypto alignment and IC", () => {
  it("only aggregates BTC/ETH when both legs are complete at the same UTC timestamp", () => {
    const total = sameUtcCompleteTotalOi(
      { "2025-01-01T00:00:00Z": 100, "2025-01-02T00:00:00Z": 110, "2025-01-03T00:00:00Z": 120 },
      { "2025-01-01T00:00:00Z": 50, "2025-01-02T00:00:00Z": null, "2025-01-04T00:00:00Z": 60 },
    );
    expect(total).toEqual([
      { utc: "2025-01-01T00:00:00Z", btcOi: 100, ethOi: 50, totalOi: 150 },
    ]);
  });

  it("computes Spearman IC with average ranks", () => {
    expect(spearmanRankCorrelation([1, 2, 3, 4], [10, 20, 30, 40])).toBeCloseTo(1, 12);
    expect(spearmanRankCorrelation([1, 2, 3, 4], [40, 30, 20, 10])).toBeCloseTo(-1, 12);
    expect(spearmanRankCorrelation([1, 2, 2, 3], [1, 2, 2, 3])).toBeCloseTo(1, 12);
    expect(spearmanRankCorrelation([1], [1])).toBeNull();
  });
});

describe("OTC airbag payoff example", () => {
  const base = {
    s0: 100,
    strike: 100,
    callParti: 1,
    resetCallParti: 1,
    knockinParti: 1,
    notional: 100,
    discount: 1,
  };

  it("matches the four payoff branches", () => {
    expect(airbagPayoff({ ...base, terminal: 110, touched: false })).toBeCloseTo(10, 12);
    expect(airbagPayoff({ ...base, terminal: 90, touched: false })).toBe(0);
    expect(airbagPayoff({ ...base, terminal: 90, touched: true })).toBeCloseTo(-10, 12);
    expect(airbagPayoff({ ...base, terminal: 110, touched: true })).toBeCloseTo(10, 12);
  });
});
