import { describe, expect, it } from "vitest";
import { mapBandHistories } from "./valuation-snapshot";

describe("估值带历史映射", () => {
  it("拆分 PE/PB/股息/ERP 时保留同日收盘，空指标不生成假历史", () => {
    const histories = mapBandHistories("000300", "5y", {
      data: {
        series: [
          {
            trade_date: "2024-01-02",
            pe_ttm: "11.2",
            pb: 1.2,
            dividend_yield_ttm: null,
            erp: null,
            close: "3900.5",
          },
          {
            trade_date: "2024-01-03",
            pe_ttm: null,
            pb: "1.3",
            dividend_yield_ttm: null,
            erp: null,
            close: null,
          },
        ],
        stats: {
          pe_ttm: { pct: 30, sample_size: 200 },
        },
      },
      meta: { index_code: "000300", window: "5y", truncated: true },
    });

    expect(histories.pe_ttm?.series).toEqual([
      { trade_date: "2024-01-02", value: 11.2, close: 3900.5 },
    ]);
    expect(histories.pb?.series).toEqual([
      { trade_date: "2024-01-02", value: 1.2, close: 3900.5 },
      { trade_date: "2024-01-03", value: 1.3, close: null },
    ]);
    expect(histories.pe_ttm?.truncated).toBe(true);
    expect(histories.dividend_yield_ttm).toBeUndefined();
    expect(histories.erp).toBeUndefined();
  });
});
