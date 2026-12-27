import { describe, expect, it } from "vitest";
import { mapValuationHistory } from "./valuation-detail-api-map";

describe("详情历史映射", () => {
  it("保留同日收盘价，缺失收盘保持 null，不向前填充", () => {
    const history = mapValuationHistory({
      series: [
        { trade_date: "2024-01-02", value: "1.2", close: "100.5" },
        { trade_date: "2024-01-03", value: "1.3", close: null },
        { trade_date: "2024-01-04", value: "1.4" },
      ],
      stats: null,
    });

    expect(history.series).toEqual([
      { trade_date: "2024-01-02", value: 1.2, close: 100.5 },
      { trade_date: "2024-01-03", value: 1.3, close: null },
      { trade_date: "2024-01-04", value: 1.4, close: null },
    ]);
  });
});
