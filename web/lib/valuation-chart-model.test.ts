import { describe, expect, it } from "vitest";
import { getChartTheme } from "./chart-theme";
import {
  CONSTITUENT_PIE_TOP,
  DIVIDEND_QUADRANTS,
  alignPriceToDates,
  buildMviOverlayOption,
  buildValuationPriceOption,
  buildMviTrendOption,
  constituentPieSlices,
  dailyLast,
  dividendPoints,
  industryHeatmap,
  matrixPoints,
  scaleColor,
  histogramSeries,
  dividendQuadrant,
  isoWeekKey,
  isDividendRow,
  isWeekendDate,
  linearFit,
  logFit,
  medianOf,
  positiveLogRange,
  sampleLogLine,
  weeklyLast,
  zoneOfMvi,
} from "./valuation-chart-model";
import type { IndexQuoteRow, MviPoint } from "./valuation-types";

const theme = getChartTheme(false);

function row(overrides: Partial<IndexQuoteRow> & { index_code: string; name: string }): IndexQuoteRow {
  return {
    category: "策略",
    publisher: null,
    has_etf: true,
    has_valuation: true,
    trade_date: "2026-11-27",
    close: 5000,
    change_pct: 0.5,
    change_52w_pct: 3.2,
    distance_from_high_pct: -2.1,
    pe_ttm: 8,
    pe_percentile: 30,
    pb: 1.2,
    pb_percentile: 20,
    dividend_yield_pct: 4.5,
    risk_premium_pct: 3.1,
    dividend_percentile: 80,
    fund_aum: 1e10,
    fund_count: 4,
    ...overrides,
  };
}

describe("红利指数取点", () => {
  it("只取名称含红利/股息且有完整字段的指数", () => {
    const rows = [
      row({ index_code: "000922", name: "中证红利" }),
      row({ index_code: "000300", name: "沪深300" }),
      row({ index_code: "930000", name: "红利低波", pb: null }),
      row({ index_code: "930001", name: "股息龙头", dividend_yield_pct: null }),
      row({ index_code: "930002", name: "红利质量", pb: 0 }),
    ];
    const points = dividendPoints(rows, "absolute");
    expect(points.map((point) => point.code)).toEqual(["000922"]);
    expect(isDividendRow(rows[1])).toBe(false);
  });

  it("绝对模式用 PB/股息率当前值，按基金规模降序", () => {
    const points = dividendPoints(
      [
        row({ index_code: "A", name: "红利A", pb: 0.9, dividend_yield_pct: 5.1, fund_aum: 2e9 }),
        row({ index_code: "B", name: "红利B", pb: 1.4, dividend_yield_pct: 4.2, fund_aum: 8e9 }),
      ],
      "absolute",
    );
    expect(points.map((point) => point.code)).toEqual(["B", "A"]);
    expect(points[0].x).toBeCloseTo(1.4);
    expect(points[0].y).toBeCloseTo(4.2);
  });

  it("相对模式用 PB / 股息率 5y 分位，缺分位或分位为 null 的不入图", () => {
    const points = dividendPoints(
      [
        row({ index_code: "A", name: "红利A", pb_percentile: 18.2, dividend_percentile: 82.1 }),
        row({ index_code: "B", name: "红利B", pb_percentile: null, dividend_percentile: 70 }),
        row({ index_code: "C", name: "红利C", pb_percentile: 12, dividend_percentile: null }),
      ],
      "relative",
    );
    expect(points).toHaveLength(1);
    expect(points[0].x).toBeCloseTo(18.2);
    expect(points[0].y).toBeCloseTo(82.1);
  });

  it("无规模时 size 记 0（不产生 NaN 气泡）", () => {
    const points = dividendPoints([row({ index_code: "A", name: "红利A", fund_aum: null })], "absolute");
    expect(points[0].size).toBe(0);
  });
});

describe("中位数与回归", () => {
  it("medianOf 处理奇偶与空数组", () => {
    expect(medianOf([3, 1, 2])).toBe(2);
    expect(medianOf([1, 2, 3, 4])).toBe(2.5);
    expect(medianOf([])).toBeNull();
  });

  it("linearFit 还原 y = 2x + 1 且 R²=1", () => {
    const fit = linearFit([
      { x: 1, y: 3 },
      { x: 2, y: 5 },
      { x: 3, y: 7 },
      { x: 4, y: 9 },
    ])!;
    expect(fit.slope).toBeCloseTo(2);
    expect(fit.intercept).toBeCloseTo(1);
    expect(fit.r2).toBeCloseTo(1);
    expect(fit.equation).toContain("y = 2.000x + 1.000");
  });

  it("logFit 还原 y = 2·ln(x) + 1（对数轴口径）", () => {
    const fit = logFit(
      [1, 2, 3, 4, 5].map((x) => ({ x, y: 2 * Math.log(x) + 1 })),
    )!;
    expect(fit.slope).toBeCloseTo(2);
    expect(fit.intercept).toBeCloseTo(1);
    expect(fit.r2).toBeCloseTo(1);
    expect(fit.equation).toContain("ln(x)");
    expect(logFit([{ x: 0, y: 1 }, { x: 1, y: 2 }, { x: 2, y: 3 }])).toBeNull();
  });

  it("logFit 可用业务字段名替换方程里的 x/y（ROE = a·ln(PE) + b）", () => {
    const fit = logFit(
      [8, 10, 12, 15].map((x) => ({ x, y: 1.5 * Math.log(x) + 0.4 })),
      { xName: "PE", yName: "ROE" },
    )!;
    expect(fit.equation).toContain("ROE =");
    expect(fit.equation).toContain("ln(PE)");
    expect(fit.equation).not.toContain("ln(x)");
  });

  it("sampleLogLine 在对数尺度均匀采样且落在回归线上", () => {
    const fit = logFit([1, 10, 100].map((x) => ({ x, y: 2 * Math.log(x) + 1 })))!;
    const samples = sampleLogLine([{ x: 1 }, { x: 100 }], fit, 5);
    expect(samples).toHaveLength(5);
    expect(samples[0][0]).toBeCloseTo(1);
    expect(samples.at(-1)![0]).toBeCloseTo(100);
    for (const [x, y] of samples) {
      expect(y).toBeCloseTo(2 * Math.log(x) + 1);
    }
  });

  it("positiveLogRange 恒为正数并留 padding", () => {
    const [low, high] = positiveLogRange([1.2, 2.4]);
    expect(low).toBeGreaterThan(0);
    expect(low).toBeLessThan(1.2);
    expect(high).toBeGreaterThan(2.4);
    expect(positiveLogRange([])[0]).toBeGreaterThan(0);
  });
});

describe("四象限与分位", () => {
  it("四象限定义覆盖 0~100 且互不重叠", () => {
    expect(DIVIDEND_QUADRANTS).toHaveLength(4);
    const area = DIVIDEND_QUADRANTS.reduce(
      (sum, quadrant) => sum + (quadrant.xMax - quadrant.xMin) * (quadrant.yMax - quadrant.yMin),
      0,
    );
    expect(area).toBe(100 * 100);
  });

  it("象限归类：低 PB 分位 + 高股息分位 = 最具吸引力", () => {
    expect(dividendQuadrant(18, 82)).toBe("cheap_high_yield");
    expect(dividendQuadrant(82, 18)).toBe("rich_low_yield");
    expect(dividendQuadrant(80, 80)).toBe("rich_high_yield");
    expect(dividendQuadrant(20, 20)).toBe("cheap_low_yield");
    // 边界 50 归入「高」侧
    expect(dividendQuadrant(50, 50)).toBe("rich_high_yield");
  });

  it("zoneOfMvi 表示机会强弱：MVI 越高机会越强", () => {
    expect(zoneOfMvi(19.99)).toBe("机会很弱");
    expect(zoneOfMvi(20)).toBe("机会偏弱");
    expect(zoneOfMvi(40)).toBe("中性");
    expect(zoneOfMvi(60)).toBe("机会较强");
    expect(zoneOfMvi(80)).toBe("机会很强");
    expect(zoneOfMvi(Number.NaN)).toBe("—");
  });
});

describe("MVI 周频平滑", () => {
  it("isoWeekKey 按 ISO 周归属（跨年边界）", () => {
    expect(isoWeekKey("2024-01-01")).toBe("2024-W01");
    expect(isoWeekKey("2024-01-07")).toBe("2024-W01");
    expect(isoWeekKey("2024-01-08")).toBe("2024-W02");
    expect(isoWeekKey("2023-12-31")).toBe("2023-W52");
    expect(isoWeekKey("bad-date")).toBeNull();
  });

  it("同周只保留最后一个交易日，周末点直接丢弃", () => {
    const points: MviPoint[] = [
      { as_of: "2024-01-01", mvi: 30, risk: 60 },
      { as_of: "2024-01-05", mvi: 32, risk: 61 },
      { as_of: "2024-01-06", mvi: 99, risk: 99 }, // 周六脏点
      { as_of: "2024-01-08", mvi: 33, risk: 62 },
    ];
    const weekly = weeklyLast(points);
    expect(weekly.map((point) => point.as_of)).toEqual(["2024-01-05", "2024-01-08"]);
    expect(weekly[0].mvi).toBe(32);
    expect(isWeekendDate("2024-01-06")).toBe(true);
    expect(isWeekendDate("2024-01-05")).toBe(false);
  });

  it("日频序列不降采样：周一至周五均保留，周末脏点丢弃", () => {
    const points: MviPoint[] = [
      { as_of: "2024-01-01", mvi: 30, risk: 60 },
      { as_of: "2024-01-02", mvi: 31, risk: 60 },
      { as_of: "2024-01-03", mvi: 32, risk: 61 },
      { as_of: "2024-01-06", mvi: 99, risk: 99 },
      { as_of: "2024-01-08", mvi: 33, risk: 62 },
    ];
    expect(dailyLast(points).map((point) => point.as_of)).toEqual([
      "2024-01-01", "2024-01-02", "2024-01-03", "2024-01-08",
    ]);
  });
});

describe("ECharts option 构造", () => {
  const mviPoints: MviPoint[] = [
    { as_of: "2024-01-01", mvi: 20, risk: 50 },
    { as_of: "2024-01-05", mvi: 35, risk: 55 },
    { as_of: "2024-01-06", mvi: null, risk: 55 },
    { as_of: "2024-01-10", mvi: 42, risk: 60 },
  ];

  it("MVI 小走势图：0~100 固定轴、5 段分位带背景、hover 带 zone", () => {
    const option = buildMviTrendOption(mviPoints, theme);
    const series = (option.series as Array<Record<string, unknown>>)[0];
    expect((option.yAxis as Record<string, unknown>).min).toBe(0);
    expect((option.yAxis as Record<string, unknown>).max).toBe(100);
    expect(series.data).toEqual([20, 35, 42]); // 仅剔除周末点，不再按周降采样
    expect((series.markArea as Record<string, unknown[]>).data).toHaveLength(5);
    const formatter = (option.tooltip as Record<string, unknown>).formatter as (
      params: Array<{ dataIndex: number }>,
    ) => string;
    const text = formatter([{ dataIndex: 2 }]);
    expect(text).toContain("2024-01-10");
    expect(text).toContain("MVI 42.00");
    expect(text).toContain("中性");
  });

  it("MVI 双轴 overlay：time 轴 + 两个 y 轴 + sky/amber 两色", () => {
    const option = buildMviOverlayOption({
      mvi: mviPoints,
      indexPoints: [
        { date: "2024-01-02", close: 4200 },
        { date: "2024-01-10", close: 4350 },
      ],
      indexName: "中证全指",
      theme,
    });
    expect((option.xAxis as Record<string, unknown>).type).toBe("time");
    expect(option.yAxis as unknown[]).toHaveLength(2);
    const series = option.series as Array<Record<string, unknown>>;
    expect(series).toHaveLength(2);
    expect(series[0].yAxisIndex).toBe(0);
    expect(series[1].yAxisIndex).toBe(1);
    expect(series[0].data).toHaveLength(3);
    expect(series[1].data).toHaveLength(2);
    expect((series[0].lineStyle as Record<string, unknown>).color).toBe(theme.palette[0]);
    expect((series[1].lineStyle as Record<string, unknown>).color).toBe(theme.palette[2]);
    expect(((option.legend as Record<string, unknown>).data as string[])).toEqual(["MVI", "中证全指"]);
  });
});

describe("估值 × 点位双轴图", () => {
  it("alignPriceToDates 只对齐同日收盘，休市和未发布的日期均保留空值", () => {
    const prices = [
      { trade_date: "2024-01-01", close: 100 },
      { trade_date: "2024-01-02", close: 101 },
      { trade_date: "2024-01-05", close: 105 },
      { trade_date: "2024-01-08", close: 108 },
    ];
    expect(
      alignPriceToDates(["2024-01-01", "2024-01-04", "2024-01-05", "2024-01-09"], prices),
    ).toEqual([100, null, 105, null]);
    // 估值首日早于行情首日 -> null（不向前填充未来价格）
    expect(alignPriceToDates(["2023-12-31", "2024-01-02"], prices)).toEqual([null, 101]);
  });

  it("双轴 option：两个 y 轴、估值+点位两条线、P20/P50/P80 参考线", () => {
    const option = buildValuationPriceOption({
      series: [
        { trade_date: "2024-01-01", value: 11.2 },
        { trade_date: "2024-01-08", value: 11.6 },
      ],
      priceSeries: [
        { trade_date: "2024-01-01", close: 24000 },
        { trade_date: "2024-01-08", close: 24500 },
      ],
      stats: { p20: 10.2, p50: 11.7, p80: 13.1, mean: 11.8, sd: 1.1, sample_size: 260 },
      metricLabel: "PE",
      unit: "x",
      mode: "pct",
      sigma: 1,
      showBandArea: true,
      theme,
    });
    expect(option.yAxis as unknown[]).toHaveLength(2);
    const series = option.series as Array<Record<string, unknown>>;
    expect(series).toHaveLength(2);
    expect(series[0].yAxisIndex).toBe(0);
    expect(series[1].yAxisIndex).toBe(1);
    const valuationColor = (series[0].lineStyle as { color: string }).color;
    const priceColor = (series[1].lineStyle as { color: string }).color;
    expect(valuationColor).not.toBe(priceColor);
    const axes = option.yAxis as Array<{ axisLabel: { color: string } }>;
    expect(axes[0].axisLabel.color).toBe(valuationColor);
    expect(axes[1].axisLabel.color).toBe(priceColor);
    const markLine = series[0].markLine as Record<string, unknown>;
    const markLines = markLine.data as Array<{
      name?: string;
      yAxis: number;
      lineStyle?: { color?: string; type?: string };
    }>;
    expect(markLines.map((line) => line.yAxis).sort()).toEqual([10.2, 11.7, 11.8, 13.1]);
    const medianLine = markLines.find((line) => line.name === "中位数")!;
    const meanLine = markLines.find((line) => line.name === "均值")!;
    expect(medianLine.lineStyle?.type).toBe("dashed");
    expect(meanLine.lineStyle?.type).toBe("dashed");
    // 治理口径：黄色虚线均值线 + 蓝色虚线中位数线（颜色均来自 chart-theme，不再相同）。
    expect(meanLine.lineStyle?.color).toBe(theme.palette[2]);
    expect(medianLine.lineStyle?.color).toBe(theme.palette[5]);
    expect(medianLine.lineStyle?.color).not.toBe(meanLine.lineStyle?.color);
    expect(valuationColor).toBe(theme.palette[0]);
    expect(priceColor).toBe(theme.subtext);
    expect((series[0].markArea as Record<string, unknown[]>).data).toHaveLength(1);
  });

  it("分位带底色开关关闭时无 markArea；无点位数据时收盘系列保留空占位", () => {
    const base = {
      series: [{ trade_date: "2024-01-01", value: 11.2 }],
      stats: { p20: 10.2, p50: 11.7, p80: 13.1, mean: 11.8, sd: 1.1, sample_size: 260 },
      metricLabel: "PE",
      unit: "x",
      mode: "pct" as const,
      sigma: 1,
      theme,
    };
    const noBand = buildValuationPriceOption({ ...base, priceSeries: [], showBandArea: false });
    const series = noBand.series as Array<Record<string, unknown>>;
    expect(series).toHaveLength(2);
    expect(series[0].markArea).toBeUndefined();
    expect(series[1].data).toEqual([]);

    const withPrice = buildValuationPriceOption({
      ...base,
      priceSeries: [{ trade_date: "2024-01-01", close: 24000 }],
      showBandArea: false,
    });
    expect((withPrice.series as unknown[])).toHaveLength(2);
  });
});

describe("成分股权重饼图切片", () => {
  const items = Array.from({ length: 15 }, (_, index) => ({
    stock_code: String(index + 1).padStart(6, "0"),
    name: "成分" + (index + 1),
    weight: 20 - index,
  }));

  it("默认只展示前 10 大 + 其他聚合片，其他 = 其余已披露权重之和", () => {
    const slices = constituentPieSlices(items, true);
    expect(CONSTITUENT_PIE_TOP).toBe(10);
    expect(slices).toHaveLength(11);
    expect(slices.slice(0, 10).map((slice) => slice.value)).toEqual([20, 19, 18, 17, 16, 15, 14, 13, 12, 11]);
    const rest = slices[10];
    expect(rest.rest).toBe(true);
    expect(rest.code).toBeNull();
    expect(rest.name).toContain("其余 5 只");
    expect(rest.value).toBeCloseTo(10 + 9 + 8 + 7 + 6);
  });

  it("关闭隐藏时展示全部已披露成分（按权重降序）", () => {
    const slices = constituentPieSlices(items, false);
    expect(slices).toHaveLength(items.length);
    expect(slices.every((slice) => !slice.rest)).toBe(true);
    expect(slices[0].value).toBe(20);
    expect(slices.at(-1)!.value).toBe(6);
  });

  it("权重缺失/<=0 剔除，不足 10 只时不生成其他片", () => {
    const partial = [
      { stock_code: "000001", name: "A", weight: 5 },
      { stock_code: "000002", name: "B", weight: null },
      { stock_code: "000003", name: "C", weight: 0 },
      { stock_code: "000004", name: "D", weight: 3 },
    ];
    const slices = constituentPieSlices(partial, true);
    expect(slices.map((slice) => slice.name)).toEqual(["A", "D"]);
    expect(slices.every((slice) => !slice.rest)).toBe(true);
    expect(constituentPieSlices([], true)).toEqual([]);
  });
});

describe("估值对比口径", () => {
  it("行业按每个指数的三年 PE、PB 各半，再取行业均值，缺项不混入其他窗口", () => {
    const rows = [
      row({ index_code: "A", name: "A", industry: "银行", pe_percentile_3y: 0, pb_percentile_3y: 70 }),
      row({ index_code: "B", name: "B", industry: "银行", pe_percentile_3y: 20, pb_percentile_3y: 50 }),
      row({ index_code: "C", name: "C", industry: "银行", pe_percentile_3y: 91, pb_percentile_3y: null }),
      row({ index_code: "D", name: "D", industry: "食品", pe_percentile_3y: null, pb_percentile_3y: 91 }),
      row({
        index_code: "E",
        name: "E",
        industry: "食品",
        pe_percentile: 5,
        pb_percentile: 5,
        pe_percentile_3y: null,
        pb_percentile_3y: null,
      }),
    ];
    expect(industryHeatmap(rows)).toEqual([
      { industry: "银行", score: 35, pe: 10, pb: 60, n: 2 },
      { industry: "食品", score: null, pe: null, pb: null, n: 0 },
    ]);
    expect(scaleColor(32, theme)).not.toBe(scaleColor(33, theme));
    expect(scaleColor(0, theme)).not.toBe(scaleColor(100, theme));
    expect(scaleColor(0, theme)).not.toBe(scaleColor(0, getChartTheme(true)));
  });

  it("红利图切换 PE 与 PB、绝对与相对，显示实际 ROE 与零股息，剔除缺失分位", () => {
    const dividend = row({
      name: "红利低波", index_code: "A", pe_ttm: 11.2, pe_percentile: 14,
      dividend_yield_pct: 0, dividend_percentile: 0, roe_ttm: 6.8,
    });
    expect(dividendPoints([dividend], "absolute", "pe_ttm")[0]).toMatchObject({ x: 11.2, y: 0, roe: 6.8 });
    expect(dividendPoints([dividend], "relative", "pe_ttm")[0]).toMatchObject({ x: 14, y: 0 });
    expect(dividendPoints([dividend], "relative", "pb")[0]).toMatchObject({ x: 20, y: 0 });
    expect(dividendPoints([{ ...dividend, pe_percentile: null }], "relative", "pe_ttm")).toEqual([]);
  });

  it("ROE × PB 矩阵不借用 PE，低 PB 高盈利得分更高，PB 分位 × 股息率有独立样本", () => {
    const rows = [
      row({ index_code: "A", name: "A", pe_ttm: null, pb: 1.3, roe_ttm: 13, pb_percentile: 2, dividend_yield_pct: 5 }),
      row({ index_code: "B", name: "B", pb: 3, roe_ttm: -1, pb_percentile: 80, dividend_yield_pct: 0 }),
      row({ index_code: "C", name: "C", pb: null, roe_ttm: 13, pb_percentile: 2, dividend_yield_pct: 5 }),
    ];
    const profitability = matrixPoints(rows, "roe-pb");
    expect(profitability.map((item) => [item.x, item.y])).toEqual([[1.3, 13], [3, -1]]);
    expect(profitability[0].score).toBeGreaterThan(profitability[1].score);
    const income = matrixPoints(rows, "pb-dividend");
    expect(income.map((item) => [item.x, item.y])).toEqual([[2, 5], [80, 0], [2, 5]]);
    expect(income[0].score).toBeCloseTo(income[2].score);
    expect(income[0].score).toBeGreaterThan(income[1].score);
  });

  it("同日悬浮显示两条系列、均值与中位数，无同日行情时不填前值", () => {
    const option = buildValuationPriceOption({
      series: [{ trade_date: "2026-11-26", value: 2 }, { trade_date: "2026-11-27", value: 0 }],
      priceSeries: [{ trade_date: "2026-11-26", close: 3900 }],
      stats: { p20: 1, p50: 2.2, p80: 3, mean: 2, sd: 0.5, sample_size: 242, pct: 42.5 },
      metricLabel: "风险溢价", unit: "%", mode: "sd", sigma: 2, showBandArea: true, theme,
    });
    const lines = option.series as Array<{ name: string; data: unknown[]; markLine: { data: { yAxis: number }[] } }>;
    expect(lines.map((s) => s.name)).toEqual(["风险溢价", "指数收盘"]);
    expect(lines[1].data).toEqual([3900, null]);
    expect(lines[0].markLine.data.map((line) => line.yAxis).sort()).toEqual([1, 2, 2.2, 3]);
    const format = (option.tooltip as { formatter: (v: Array<{ dataIndex: number }>) => string }).formatter;
    for (const part of [
      "2026-11-26", "2.00%", "指数收盘", "3,900", "当前分位", "42.5%",
      "标准差", "0.50%", "均值", "中位数",
    ]) {
      expect(format([{ dataIndex: 0 }])).toContain(part);
    }
    const missing = format([{ dataIndex: 1 }]);
    expect(missing).toContain("0.00%");
    expect(missing).toContain("—");
    expect(missing).not.toContain("3,900");
  });

  it("描述统计使用同一箱中心重叠直方图，缺箱时不补零", () => {
    const bins = [{ bin: -0.2, count: 3 }, { bin: 0, count: 4 }];
    const bench = [{ bin: 0, count: 0 }, { bin: -0.2, count: 7 }];
    const result = histogramSeries(bins, bench, "沪深300", theme);
    expect(result[1].data).toEqual([7, 0]);
    expect(result[1].barGap).toBe("-100%");
    expect(result[1].barWidth).toBe(result[0].barWidth);
    expect(histogramSeries(bins, [bench[0]], "沪深300", theme)).toHaveLength(1);
  });
});
