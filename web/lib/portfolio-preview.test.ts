import { describe, expect, it } from "vitest";
import {
  computePortfolioPreview,
  extractStressWindows,
  stressWindowTotals,
} from "./portfolio-preview";

describe("portfolio preview calculations", () => {
  it("keeps empty results truly unavailable instead of fake defaults", () => {
    const preview = computePortfolioPreview(null);

    expect(preview.nav).toEqual([]);
    expect(preview.weights).toEqual([]);
    expect(preview.topWeights).toEqual([]);
    expect(preview.restWeight).toBeNull();
    expect(preview.weightTotal).toBeNull();
    expect(preview.weightSlices).toEqual([]);
    expect(preview.metrics).toEqual({
      cagr: null,
      maxDrawdown: null,
      sharpe: null,
      trailingYear: null,
      ytd: null,
    });
  });

  it("puts real top five weights in the donut and aggregates the rest", () => {
    const weights = Array.from({ length: 7 }, (_, index) => ({
      symbol: `S${index}`,
      source: "test",
      weight: (7 - index) / 28,
    }));

    const preview = computePortfolioPreview({ weights, nav: [] });

    expect(preview.weights).toHaveLength(7);
    expect(preview.topWeights.map((w) => w.label)).toEqual([
      "S0",
      "S1",
      "S2",
      "S3",
      "S4",
    ]);
    expect(preview.restWeight).toBeCloseTo(3 / 28, 10);
    expect(preview.weightTotal).toBeCloseTo(1, 10);
    expect(preview.weightSlices).toHaveLength(6);
    expect(preview.weightSlices[5]).toMatchObject({
      label: "其他",
      isRest: true,
    });
    expect(preview.weightSlices[5].weight).toBeCloseTo(3 / 28, 10);
  });

  it("reads list-API other_weight/weight_total and exact 1Y/YTD return", () => {
    const preview = computePortfolioPreview({
      weights: [
        { symbol: "A", source: "s", weight: 0.3, name: "甲" },
        { symbol: "B", source: "s", weight: 0.2 },
        { symbol: "C", source: "s", weight: 0.1 },
        { symbol: "D", source: "s", weight: 0.05 },
      ],
      other_weight: 0.35,
      weight_total: 1,
      weight_count: 12,
      return_1y: 0.1234,
      ytd_return: 0.0567,
      nav: [
        { trade_date: "2025-01-02", nav: 100 },
        { trade_date: "2026-12-25", nav: 110 },
      ],
    });

    expect(preview.topWeights[0].label).toBe("甲");
    expect(preview.restWeight).toBeCloseTo(0.35, 10);
    expect(preview.weightTotal).toBeCloseTo(1, 10);
    expect(preview.weightSlices).toHaveLength(5);
    expect(preview.weightSlices[4]).toMatchObject({ label: "其他", isRest: true });
    expect(preview.metrics.trailingYear).toBeCloseTo(0.1234, 10);
    expect(preview.metrics.ytd).toBeCloseTo(0.0567, 10);
  });

  it("uses prior trading closes without lookahead for trailing year and YTD", () => {
    const preview = computePortfolioPreview({
      nav: [
        { trade_date: "2022-12-30", nav: 80 },
        { trade_date: "2023-06-30", nav: 100 },
        // First trading day after the one-year cutoff; must not be used as
        // trailing-year base, and must not be treated as prior-year close.
        { trade_date: "2023-07-03", nav: 105 },
        { trade_date: "2023-12-29", nav: 120 },
        { trade_date: "2024-01-02", nav: 130 },
        { trade_date: "2024-07-01", nav: 132 },
      ],
    });

    expect(preview.metrics.trailingYear).toBeCloseTo(132 / 100 - 1, 10);
    expect(preview.metrics.ytd).toBeCloseTo(132 / 120 - 1, 10);
    expect(preview.metrics.cagr).not.toBeNull();
    expect(preview.metrics.maxDrawdown).toBe(0);
  });

  it("distinguishes short history from a real zero return", () => {
    const shortHistory = computePortfolioPreview({
      nav: [
        { trade_date: "2024-01-02", nav: 100 },
        { trade_date: "2024-06-28", nav: 110 },
      ],
    });
    expect(shortHistory.metrics.trailingYear).toBeNull();
    expect(shortHistory.metrics.ytd).toBeNull();
    expect(shortHistory.metrics.cagr).not.toBeNull();

    const onePoint = computePortfolioPreview({
      nav: [{ trade_date: "2024-01-02", nav: 100 }],
    });
    expect(onePoint.metrics.cagr).toBeNull();
    expect(onePoint.metrics.maxDrawdown).toBeNull();
    expect(onePoint.metrics.trailingYear).toBeNull();
    expect(onePoint.metrics.ytd).toBeNull();
  });

  it("preserves provided zero metrics and supplied Sharpe", () => {
    const preview = computePortfolioPreview({
      annualized_return: 0,
      max_drawdown: 0,
      sharpe: 1.25,
      nav: [
        { trade_date: "2024-01-02", nav: 100 },
        { trade_date: "2024-01-03", nav: 90 },
      ],
    });

    expect(preview.metrics.cagr).toBe(0);
    expect(preview.metrics.maxDrawdown).toBe(0);
    expect(preview.metrics.sharpe).toBe(1.25);
  });
});

describe("stress window extraction and reconciliation", () => {
  const rawWindow = {
    label: "2020年疫情冲击",
    start_date: "2020-01-23",
    end_date: "2020-03-23",
    return_pct: -12.5,
    fee_pct: -0.4,
    residual_pct: 0.2,
    contributions: [
      { symbol: "A", contribution_pct: -9.0 },
      { symbol: "B", contribution_pct: 1.2 }, // offsetting gain
      { symbol: "C", contribution_pct: -4.5 },
    ],
  };

  it("reads metrics.stress_windows and metrics.portfolio.stress_windows", () => {
    const direct = extractStressWindows({
      stress_windows: [rawWindow],
    });
    const nested = extractStressWindows({
      portfolio: { stress_windows: [rawWindow] },
    });

    expect(direct).toHaveLength(1);
    expect(nested).toHaveLength(1);
    expect(direct[0].contributions.map((c) => c.contribution_pct)).toEqual([
      -9,
      1.2,
      -4.5,
    ]);
  });

  it("reconciles signed asset contributions, costs and residual without rescaling", () => {
    const [window] = extractStressWindows({
      stress_windows: [
        rawWindow,
        // Incomplete legacy item: skip instead of filling missing fields with 0.
        { label: "旧数据不完整", return_pct: 1 },
      ],
    });

    expect(window).toBeDefined();
    const totals = stressWindowTotals(window);

    expect(totals.assetSum).toBeCloseTo(-12.3, 10);
    expect(totals.positiveSum).toBeCloseTo(1.2, 10);
    expect(totals.negativeSum).toBeCloseTo(-13.5, 10);
    expect(totals.net).toBeCloseTo(-12.5, 10);
    expect(totals.difference).toBeCloseTo(0, 10);
  });
});
