import { describe, expect, it } from "vitest";
import {
  CN_CURVE_CODES,
  MACRO_TENORS,
  US_CURVE_CODES,
  alignSeriesByDate,
  buildHistorySeries,
  buildLatestMap,
  computeCurveSnapshots,
  formatDisplayValue,
  getDisplaySpec,
  isUsableTradeDate,
  latestDisplayValue,
  latestPointOnOrBefore,
  pickSeriesPointsForRange,
  shiftDaysIso,
  shiftMonthsIso,
  type HistoryBucketRowInput,
  type MacroObservationInput,
  type MacroSeriesHistory,
} from "./macro-analysis";

function completeCurveRows(date: string, cnShift = 0, usShift = 0): MacroObservationInput[] {
  const rows: MacroObservationInput[] = [];
  for (let i = 0; i < MACRO_TENORS.length; i += 1) {
    const cnCode = CN_CURVE_CODES[i];
    const usCode = US_CURVE_CODES[i];
    if (!cnCode || !usCode) continue;
    rows.push({
      seriesCode: cnCode,
      tradeDate: date,
      value: 1.5 + i * 0.1 + cnShift,
      unit: "%",
      source: "cn",
    });
    rows.push({
      seriesCode: usCode,
      tradeDate: date,
      value: 4.0 + i * 0.05 + usShift,
      unit: "%",
      source: "treasury",
    });
  }
  return rows;
}

describe("macro date guards", () => {
  it("shifts month-ends and guards future dates", () => {
    expect(shiftMonthsIso("2024-03-31", -1)).toBe("2024-02-29");
    expect(shiftMonthsIso("2025-03-14", -12)).toBe("2024-03-14");
    expect(shiftDaysIso("2025-03-01", -1)).toBe("2025-02-28");
    expect(isUsableTradeDate("2025-03-14", "2025-03-14")).toBe(true);
    expect(isUsableTradeDate("2025-03-15", "2025-03-14")).toBe(false);
    expect(isUsableTradeDate("not-a-date", "2025-03-14")).toBe(false);
  });
});

describe("term structure snapshots", () => {
  it("uses latest complete common sessions and ignores future rows", () => {
    const rows = [
      ...completeCurveRows("2024-03-14", -0.2, -0.3),
      ...completeCurveRows("2025-02-14", -0.1, -0.2),
      ...completeCurveRows("2025-03-14", 0, 0),
      ...completeCurveRows("2099-01-01", 9, 9),
    ];
    const result = computeCurveSnapshots(rows, "2025-03-14");

    expect(result.latestCommonDate).toBe("2025-03-14");
    expect(result.snapshots.map((item) => [item.key, item.date])).toEqual([
      ["current", "2025-03-14"],
      ["m1", "2025-02-14"],
      ["y1", "2024-03-14"],
    ]);
    expect(result.snapshots[0]?.cn[0]?.value).toBe(1.5);
    expect(result.snapshots[0]?.us[0]?.value).toBe(4);
    expect(result.snapshots[2]?.cn[0]?.value).toBe(1.3);
  });

  it("falls back to prior complete session and refuses incomplete curves", () => {
    const incompleteLatest = completeCurveRows("2025-03-14").filter(
      (row) => row.seriesCode !== "cn_30y_yield",
    );
    const rows = [
      ...completeCurveRows("2025-02-10", -0.1, -0.1),
      ...completeCurveRows("2025-03-13", 0, 0),
      ...incompleteLatest,
    ];
    const result = computeCurveSnapshots(rows, "2025-03-14");
    expect(result.latestCommonDate).toBe("2025-03-13");
    expect(result.snapshots[0]?.date).toBe("2025-03-13");
    expect(result.snapshots[1]?.date).toBe("2025-02-10");

    const wrongUnit = rows.map((row) =>
      row.seriesCode === "us_10y_yield" && row.tradeDate === "2025-03-13"
        ? { ...row, unit: "bp" }
        : row,
    );
    expect(computeCurveSnapshots(wrongUnit, "2025-03-14").latestCommonDate).toBe(
      "2025-02-10",
    );

    const none = computeCurveSnapshots(incompleteLatest, "2025-03-14");
    expect(none.snapshots).toEqual([]);
    expect(none.latestCommonDate).toBeNull();
  });
});

describe("history builders and sparse alignment", () => {
  it("filters unauthorized, future, wrong-unit, invalid and duplicate rows", () => {
    const rows: HistoryBucketRowInput[] = [
      {
        bucket: "daily",
        seriesCode: "cn_10y_yield",
        tradeDate: "2025-03-13",
        value: 1.9,
        unit: "%",
        source: "cn",
      },
      {
        bucket: "daily",
        seriesCode: "cn_10y_yield",
        tradeDate: "2025-03-12",
        value: 1.8,
        unit: "%",
        source: "cn",
      },
      {
        bucket: "daily",
        seriesCode: "cn_10y_yield",
        tradeDate: "2025-03-12",
        value: 1.85,
        unit: "%",
        source: "cn",
      },
      {
        bucket: "daily",
        seriesCode: "cn_10y_yield",
        tradeDate: "2025-03-15",
        value: 9,
        unit: "%",
        source: "cn",
      },
      {
        bucket: "daily",
        seriesCode: "cn_10y_yield",
        tradeDate: "2025-03-14",
        value: 2,
        unit: "bp",
        source: "cn",
      },
      {
        bucket: "daily",
        seriesCode: "cn_10y_yield",
        tradeDate: "2025-03-14",
        value: "NaN",
        unit: "%",
        source: "cn",
      },
      {
        bucket: "weekly",
        seriesCode: "walcl",
        tradeDate: "2025-03-12",
        value: 7_000_000,
        unit: "USD millions",
        source: "liquidity",
      },
      {
        bucket: "monthly",
        seriesCode: "gz_spread",
        tradeDate: "2025-02-28",
        value: 0.9,
        unit: "%",
        source: "gz",
      },
      {
        bucket: "daily",
        seriesCode: "us_10y_yield",
        tradeDate: "2025-03-14",
        value: 4.2,
        unit: "%",
        source: "treasury",
      },
    ];

    const result = buildHistorySeries(
      rows,
      ["cn_10y_yield", "walcl", "gz_spread"],
      "2025-03-14",
    );

    expect(result.cn_10y_yield?.daily).toEqual([
      { d: "2025-03-12", v: 1.85 },
      { d: "2025-03-13", v: 1.9 },
    ]);
    expect(result.walcl?.weekly?.[0]).toEqual({ d: "2025-03-12", v: 7_000_000 });
    expect(result.gz_spread?.monthly?.[0]).toEqual({ d: "2025-02-28", v: 0.9 });
    expect(result.us_10y_yield).toBeUndefined();
  });

  it("selects range points by source frequency and excludes future points", () => {
    const series: MacroSeriesHistory = {
      code: "cn_10y_yield",
      unit: "%",
      source: "cn",
      frequency: "daily",
      daily: [
        { d: "2024-12-01", v: 1.8 },
        { d: "2025-03-14", v: 1.9 },
        { d: "2025-03-15", v: 2.0 },
      ],
      weekly: [
        { d: "2023-06-01", v: 2.5 },
        { d: "2025-03-14", v: 1.9 },
        { d: "2025-03-21", v: 2.1 },
      ],
    };

    const threeMonths = pickSeriesPointsForRange(series, "3m", "2025-03-14", "2025-03-14");
    expect(threeMonths).toEqual([{ d: "2025-03-14", v: 1.9 }]);

    const threeYears = pickSeriesPointsForRange(series, "3y", "2025-03-14", "2025-03-14");
    expect(threeYears).toEqual([
      { d: "2023-06-01", v: 2.5 },
      { d: "2025-03-14", v: 1.9 },
    ]);

    expect(
      pickSeriesPointsForRange(series, "1y", "2025-03-14", "invalid-today"),
    ).toEqual([]);
  });

  it("aligns mixed frequencies without forward filling", () => {
    const aligned = alignSeriesByDate(
      [
        {
          key: "dailySeries",
          points: [
            { d: "2025-03-14", v: 1 },
            { d: "2025-03-15", v: 2 },
          ],
        },
        {
          key: "monthlySeries",
          points: [{ d: "2025-02-28", v: 10 }],
        },
      ],
      "2025-03-14",
    );

    expect(aligned.dates).toEqual(["2025-02-28", "2025-03-14"]);
    expect(aligned.valuesByKey.dailySeries?.["2025-03-14"]).toBe(1);
    expect(aligned.valuesByKey.dailySeries?.["2025-02-28"]).toBeUndefined();
    expect(aligned.valuesByKey.monthlySeries?.["2025-02-28"]).toBe(10);
    expect(aligned.valuesByKey.monthlySeries?.["2025-03-14"]).toBeUndefined();
  });

  it("returns latest observation on or before cursor with its own date", () => {
    const points = [
      { d: "2025-01-31", v: 1 },
      { d: "2025-02-28", v: 2 },
    ];
    expect(latestPointOnOrBefore(points, "2025-01-30")).toBeNull();
    expect(latestPointOnOrBefore(points, "2025-02-10")).toEqual({
      d: "2025-01-31",
      v: 1,
    });
    expect(latestPointOnOrBefore(points, "2025-02-28")).toEqual({
      d: "2025-02-28",
      v: 2,
    });
    expect(latestPointOnOrBefore(points, "2025-03-01")).toEqual({
      d: "2025-02-28",
      v: 2,
    });
  });
});

describe("units and latest guards", () => {
  it("converts pp to bp, keeps AAA bp unchanged and formats USD millions", () => {
    const spreadSpec = getDisplaySpec("us_10y_2y_spread");
    expect(spreadSpec.factor).toBe(100);
    expect(formatDisplayValue(spreadSpec, 0.36 * 100)).toBe("36.0 bp");

    const aaaSpec = getDisplaySpec("cn_aaa_3y_spread_bp");
    expect(aaaSpec.factor).toBe(1);
    expect(formatDisplayValue(aaaSpec, 85.2)).toBe("85.2 bp");

    const breakevenSpec = getDisplaySpec("us_10y_breakeven");
    expect(formatDisplayValue(breakevenSpec, 2.31 * 100)).toBe("231.0 bp");

    expect(formatDisplayValue(getDisplaySpec("cn_10y_yield"), 1.9)).toBe("1.900%");
    expect(formatDisplayValue(getDisplaySpec("gz_spread"), 0.8)).toBe("0.800%");
    expect(formatDisplayValue(getDisplaySpec("walcl"), 7_000_000)).toBe(
      "7,000,000 百万美元",
    );
  });

  it("builds latest map and rejects future or wrong-unit values", () => {
    const latest = buildLatestMap(
      [
        {
          seriesCode: "cn_10y_yield",
          tradeDate: "2025-03-13",
          value: 1.8,
          unit: "%",
          source: "cn",
        },
        {
          seriesCode: "cn_10y_yield",
          tradeDate: "2025-03-14",
          value: 1.9,
          unit: "%",
          source: "cn",
        },
        {
          seriesCode: "cn_10y_yield",
          tradeDate: "2025-03-15",
          value: 9.9,
          unit: "%",
          source: "cn",
        },
        {
          seriesCode: "us_10y_yield",
          tradeDate: "2025-03-14",
          value: 4.2,
          unit: "bp",
          source: "treasury",
        },
      ],
      ["cn_10y_yield", "us_10y_yield"],
      "2025-03-14",
    );

    expect(latest.cn_10y_yield).toEqual({
      date: "2025-03-14",
      value: 1.9,
      unit: "%",
      source: "cn",
    });
    expect(latest.us_10y_yield).toBeUndefined();

    const display = latestDisplayValue(latest, "cn_10y_yield", "2025-03-14");
    expect(display?.text).toBe("1.900%");
    expect(display?.date).toBe("2025-03-14");
    expect(latestDisplayValue(latest, "cn_10y_yield", "2025-03-13")).toBeNull();
  });
});
