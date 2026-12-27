import { describe, expect, it } from "vitest";
import {
  addUtcDays,
  calendarBlockKey,
  combineDuoDays,
  computeCoverage,
  computeFactorAnalysis,
  computeHorizonStat,
  futureReturnPairs,
  metricAxisLabel,
  metricUnit,
  metricValue,
  rankAverage,
  spearman,
  utcDatesBetween,
  type DuoDay,
} from "./duo-factor";

type DayOverrides = Partial<DuoDay> & Pick<DuoDay, "date">;

function makeDay(overrides: DayOverrides): DuoDay {
  const date = overrides.date;
  const base: DuoDay = {
    symbol: "BTCUSDT",
    date,
    close: 100,
    quoteVolumeUsdt: 1000,
    takerBuyQuoteUsdt: 600,
    takerRatio: 1.5,
    oiUnits: 10,
    oiUsdt: 2000,
    globalAccounts: 1.1,
    topAccounts: 1.2,
    topPositions: 1.3,
    fundingRate: 0.0001,
    metricsAt: `${date}T23:55:00.000Z`,
    samples: 288,
    expectedSamples: 288,
    gapCount: 0,
    complete: true,
    source: "metrics_archive+klines_monthly_archive",
    metricsSource: "archive",
    klinesSource: "monthly_archive",
    fundingSource: "archive",
  };
  return Object.assign(base, overrides);
}

describe("rankAverage / spearman", () => {
  it("assigns average ranks to tied values", () => {
    expect(rankAverage([10, 20, 20, 30])).toEqual([1, 2.5, 2.5, 4]);
    expect(rankAverage([5, 5, 5])).toEqual([2, 2, 2]);

    expect(spearman([1, 2, 2, 3], [10, 20, 20, 30])).toBeCloseTo(1, 12);
    expect(spearman([1, 2, 2, 3], [1, 3, 2, 4])).toBeCloseTo(
      0.948683,
      6,
    );
  });

  it("returns null for insufficient or degenerate samples", () => {
    expect(spearman([1, 2], [1, 2])).toBeNull();
    expect(spearman([1, 2, 3], [1, 2])).toBeNull();
    expect(spearman([1, 1, 1], [1, 2, 3])).toBeNull();
  });
});

describe("UTC alignment", () => {
  it("keeps UTC day arithmetic and quarter keys on calendar boundaries", () => {
    expect(addUtcDays("2024-02-28", 1)).toBe("2024-02-29");
    expect(addUtcDays("2024-02-28", 2)).toBe("2024-03-01");
    expect(addUtcDays("2025-01-01", -1)).toBe("2024-12-31");

    expect(calendarBlockKey("2024-03-31", "quarter")).toBe("2024-Q1");
    expect(calendarBlockKey("2024-04-01", "quarter")).toBe("2024-Q2");
    expect(calendarBlockKey("2024-12-31", "year")).toBe("2024");

    expect(utcDatesBetween("2024-01-03", "2024-01-01")).toEqual([]);
    expect(utcDatesBetween("2024-01-01", "2024-01-03")).toHaveLength(3);
  });

  it("combines only same-date complete pairs and sums USDT amounts only", () => {
    const days: DuoDay[] = [
      makeDay({
        symbol: "BTCUSDT",
        date: "2024-01-01",
        oiUsdt: 100,
        quoteVolumeUsdt: 1000,
        takerBuyQuoteUsdt: 600,
        oiUnits: 2,
      }),
      makeDay({
        symbol: "ETHUSDT",
        date: "2024-01-01",
        oiUsdt: 50,
        quoteVolumeUsdt: 500,
        takerBuyQuoteUsdt: 300,
        oiUnits: 20,
      }),
      makeDay({ symbol: "BTCUSDT", date: "2024-01-02", oiUsdt: 110 }),
      makeDay({
        symbol: "ETHUSDT",
        date: "2024-01-02",
        complete: false,
        oiUsdt: 60,
      }),
      makeDay({
        symbol: "BTCUSDT",
        date: "2024-01-03",
        complete: false,
      }),
      makeDay({ symbol: "ETHUSDT", date: "2024-01-03" }),
      makeDay({
        symbol: "BTCUSDT",
        date: "2024-01-04",
        oiUsdt: null,
        quoteVolumeUsdt: 2000,
        takerBuyQuoteUsdt: 1200,
      }),
      makeDay({
        symbol: "ETHUSDT",
        date: "2024-01-04",
        oiUsdt: 75,
        quoteVolumeUsdt: 700,
        takerBuyQuoteUsdt: 400,
      }),
    ];

    const totals = combineDuoDays(days);
    expect(totals.map((total) => total.date)).toEqual([
      "2024-01-01",
      "2024-01-04",
    ]);
    expect(totals[0]).toEqual({
      date: "2024-01-01",
      oiUsdt: 150,
      quoteVolumeUsdt: 1500,
      takerBuyQuoteUsdt: 900,
    });
    // 任一标的缺 OI 时合计为 null，不能补零或只加另一标的。
    expect(totals[1].oiUsdt).toBeNull();
    expect(totals[1].quoteVolumeUsdt).toBe(2700);
    expect(totals[1].takerBuyQuoteUsdt).toBe(1600);

    for (const total of totals) {
      expect(Object.keys(total).sort()).toEqual([
        "date",
        "oiUsdt",
        "quoteVolumeUsdt",
        "takerBuyQuoteUsdt",
      ]);
    }
  });

  it("requires exact contiguous dates for forward returns", () => {
    const days: DuoDay[] = [
      makeDay({
        date: "2024-01-01",
        close: 100,
        topAccounts: 1,
      }),
      makeDay({
        date: "2024-01-02",
        close: 110,
        topAccounts: 2,
      }),
      // 缺失 2024-01-03
      makeDay({
        date: "2024-01-04",
        close: 130,
        topAccounts: 4,
      }),
      makeDay({
        date: "2024-01-05",
        close: 143,
        topAccounts: 5,
      }),
      makeDay({
        date: "2024-01-06",
        close: 156,
        topAccounts: 6,
      }),
    ];

    const pairs = futureReturnPairs(
      days,
      "BTCUSDT",
      "topAccounts",
      2,
    );
    expect(pairs).toHaveLength(1);
    expect(pairs[0].date).toBe("2024-01-04");
    expect(pairs[0].futureDate).toBe("2024-01-06");
    expect(pairs[0].signal).toBe(4);
    expect(pairs[0].futureReturn).toBeCloseTo(0.2, 12);

    const withIncompleteHole = days.map((day) =>
      day.date === "2024-01-05"
        ? { ...day, complete: false }
        : day,
    );
    expect(
      futureReturnPairs(
        withIncompleteHole,
        "BTCUSDT",
        "topAccounts",
        2,
      ),
    ).toHaveLength(0);
  });
});

describe("insufficient samples", () => {
  it("suppresses horizon IC and ICIR below configured minimums", () => {
    const days = Array.from({ length: 30 }, (_, index) =>
      makeDay({
        date: addUtcDays("2024-01-01", index),
        close: 100 + index,
        topAccounts: 1 + index * 0.01,
      }),
    );

    const stat = computeHorizonStat(
      days,
      "BTCUSDT",
      "topAccounts",
      1,
    );
    expect(stat.samples).toBe(29);
    expect(stat.ic).toBeNull();

    const enough = computeHorizonStat(
      days,
      "BTCUSDT",
      "topAccounts",
      1,
      { minIcSamples: 29, minBlocks: 2 },
    );
    expect(enough.samples).toBe(29);
    expect(enough.ic).not.toBeNull();
    expect(enough.ic).toBeCloseTo(-1, 12);
    expect(enough.quarterly.usedBlocks).toBe(1);
    expect(enough.quarterly.icir).toBeNull();
  });
});

describe("forward return lag and mutation", () => {
  it("aligns signal t with close(t+1)/close(t)-1 directionally", () => {
    const returns = [
      0.02, -0.01, 0.03, -0.02, 0.01, 0.04, -0.03, 0.02, 0.015, -0.005,
      0.025, 0.01,
    ];
    const closes: number[] = [100];
    for (const r of returns) {
      closes.push(closes[closes.length - 1] * (1 + r));
    }

    const days = closes.map((close, index) =>
      makeDay({
        date: addUtcDays("2024-01-01", index),
        close,
        topAccounts:
          index < returns.length ? 2 + returns[index] * 10 : 2,
      }),
    );

    const pairs = futureReturnPairs(
      days,
      "BTCUSDT",
      "topAccounts",
      1,
    );
    expect(pairs).toHaveLength(12);
    pairs.forEach((pair, index) => {
      expect(pair.date).toBe(addUtcDays("2024-01-01", index));
      expect(pair.futureDate).toBe(
        addUtcDays("2024-01-01", index + 1),
      );
      expect(pair.signal).toBeCloseTo(2 + returns[index] * 10, 12);
      expect(pair.futureReturn).toBeCloseTo(returns[index], 12);
    });

    const ic = spearman(
      pairs.map((pair) => pair.signal),
      pairs.map((pair) => pair.futureReturn),
    );
    expect(ic).toBeCloseTo(1, 12);
  });

  it("does not mutate inputs and reacts only to future-leg changes", () => {
    const base: DuoDay[] = [
      makeDay({
        date: "2024-01-01",
        close: 100,
        topAccounts: 1,
      }),
      makeDay({
        date: "2024-01-02",
        close: 110,
        topAccounts: 2,
      }),
      makeDay({
        date: "2024-01-03",
        close: 120,
        topAccounts: 3,
      }),
    ];
    const snapshot = base.map((day) => ({ ...day }));

    const before = futureReturnPairs(
      base,
      "BTCUSDT",
      "topAccounts",
      2,
    );
    expect(base).toEqual(snapshot);
    expect(before).toHaveLength(1);
    expect(before[0].signal).toBe(1);
    expect(before[0].futureReturn).toBeCloseTo(0.2, 12);

    const changed = base.map((day) =>
      day.date === "2024-01-03" ? { ...day, close: 150 } : day,
    );
    const after = futureReturnPairs(
      changed,
      "BTCUSDT",
      "topAccounts",
      2,
    );
    expect(after[0].signal).toBe(1);
    expect(after[0].futureReturn).toBeCloseTo(0.5, 12);
    expect(base[2].close).toBe(120);
  });
});

describe("units", () => {
  it("keeps explicit units and never exposes combined coin units", () => {
    expect(metricUnit("BTCUSDT", "price")).toBe("USDT");
    expect(metricUnit("BTCUSDT", "oiUnits")).toBe("BTC");
    expect(metricUnit("ETHUSDT", "oiUnits")).toBe("ETH");
    expect(metricUnit("BTCUSDT", "fundingRate")).toBe("%");
    expect(metricUnit("BTCUSDT", "topAccounts")).toBe("x");

    expect(metricUnit("DUO_USDT", "oiUsdt")).toBe("USDT");
    expect(metricUnit("DUO_USDT", "oiUnits")).toBe("—");
    expect(metricUnit("DUO_USDT", "price")).toBe("—");

    expect(metricAxisLabel("DUO_USDT", "oiUsdt")).toBe(
      "合计 OI (USDT)",
    );
    expect(metricAxisLabel("ETHUSDT", "oiUnits")).toBe("OI (ETH)");
    expect(metricAxisLabel("BTCUSDT", "fundingRate")).toBe(
      "资金费率 (%)",
    );
  });

  it("converts funding rates to percent and preserves nulls", () => {
    const day = makeDay({
      date: "2024-01-01",
      fundingRate: 0.0001,
      close: 123.45,
      oiUsdt: null,
    });
    expect(metricValue(day, "fundingRate")).toBeCloseTo(0.01, 12);
    expect(metricValue(day, "price")).toBe(123.45);
    expect(metricValue(day, "oiUsdt")).toBeNull();
    expect(
      metricValue(
        makeDay({ date: "2024-01-01", fundingRate: null }),
        "fundingRate",
      ),
    ).toBeNull();
  });
});

describe("coverage", () => {
  it("reports expected/complete/missing counts and contiguous gaps", () => {
    const expected = utcDatesBetween("2024-01-01", "2024-01-07");
    const coverage = computeCoverage(expected, [
      "2024-01-02",
      "2024-01-03",
      "2024-01-06",
    ]);

    expect(coverage.expectedDays).toBe(7);
    expect(coverage.completeDays).toBe(3);
    expect(coverage.missingDays).toBe(4);
    expect(coverage.gaps).toEqual([
      { start: "2024-01-01", end: "2024-01-01", days: 1 },
      { start: "2024-01-04", end: "2024-01-05", days: 2 },
      { start: "2024-01-07", end: "2024-01-07", days: 1 },
    ]);

    expect(computeCoverage([], [])).toEqual({
      expectedDays: 0,
      completeDays: 0,
      missingDays: 0,
      gaps: [],
    });
  });
});

describe("block ICIR and methodology", () => {
  it("computes quarter block ICIR, suppresses undersized blocks, and gates blocks", () => {
    const pattern = [
      0.01, -0.005, 0.02, -0.01, 0.004, -0.003, 0.015, -0.008,
    ];
    const dates = utcDatesBetween("2024-01-01", "2024-07-10");
    const closes: number[] = [100];
    for (let index = 0; index < dates.length - 1; index += 1) {
      const r = pattern[index % pattern.length];
      closes.push(closes[closes.length - 1] * (1 + r));
    }

    const days = dates.map((date, index) => {
      const futureReturn =
        index < dates.length - 1
          ? closes[index + 1] / closes[index] - 1
          : 0;
      const inQ2 =
        calendarBlockKey(date, "quarter") === "2024-Q2";
      return makeDay({
        date,
        close: closes[index],
        topAccounts: inQ2
          ? 2 - futureReturn * 10
          : 2 + futureReturn * 10,
      });
    });

    const stat = computeHorizonStat(
      days,
      "BTCUSDT",
      "topAccounts",
      1,
    );
    expect(stat.samples).toBe(191);

    // Q1 +1、Q2 -1、Q3(仅 9 对) 被抑制；两个 Q 块可计算 ICIR。
    expect(stat.quarterly.usedBlocks).toBe(2);
    expect(stat.quarterly.suppressedBlocks).toBe(1);
    expect(stat.quarterly.meanIc).toBeCloseTo(0, 12);
    expect(stat.quarterly.dispersion).toBeCloseTo(
      Math.SQRT2,
      12,
    );
    expect(stat.quarterly.icir).not.toBeNull();
    expect(stat.quarterly.icir).toBeCloseTo(0, 12);

    // 同一年只有一个年度块，未达 minBlocks=2，不输出 ICIR。
    expect(stat.annual.usedBlocks).toBe(1);
    expect(stat.annual.suppressedBlocks).toBe(0);
    expect(stat.annual.icir).toBeNull();
  });

  it("exposes transparent retrospective methodology metadata", () => {
    const analysis = computeFactorAnalysis([], { horizons: [1, 3] });
    expect(analysis.config.method).toBe("spearman_time_series_ic");
    expect(analysis.config.horizons).toEqual([1, 3]);
    expect(analysis.config.blockModes).toEqual(["quarter", "year"]);
    expect(analysis.config.caution).toContain("重叠");
    expect(analysis.config.caution).toContain("不是预测");
    expect(
      analysis.stats.BTCUSDT.price.map((item) => item.horizonDays),
    ).toEqual([1, 3]);
    expect(
      analysis.stats.BTCUSDT.price.every(
        (item) => item.ic === null && item.quarterly.icir === null,
      ),
    ).toBe(true);

    const defaults = computeFactorAnalysis([]);
    expect(defaults.config.horizons).toEqual([1, 3, 7, 14, 30]);
    expect(defaults.config.minIcSamples).toBe(30);
    expect(defaults.config.minBlockPairs).toBe(15);
    expect(defaults.config.minBlocks).toBe(2);
  });
});
