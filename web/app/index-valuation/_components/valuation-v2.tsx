"use client";

/**
 * /valuation v2 图表与控制器。
 *
 * 所有色值来自 chart-theme；纯计算来自 valuation-chart-model：
 * - 红利指数吸引力：PE/PB × 绝对/相对分位，气泡颜色 = ROE、大小 = 基金规模，
 *   hover 同时展示估值、股息率、ROE 与基金规模；
 * - 估值矩阵：PB 分位 × 股息率、ROE × PB（市赚率视角），点位按「高风险→高吸引」
 *   连续着色，并用渐变底色高亮高吸引 / 高风险象限；
 * - MVI：日频新模型口径（MVI 越高代表未来一年机会越强；估值分 0 便宜 / 100 昂贵；
 *   风险分越高越危险），保留 252 日 Rank IC / ICIR 与图表。
 */
import { useMemo, useState, type ReactNode } from "react";
import { useTheme } from "next-themes";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { EChart } from "@/components/EChart";
import { getChartTheme, withAlpha, type ChartTheme } from "@/lib/chart-theme";
import {
  DIVIDEND_QUADRANTS,
  dividendPoints,
  logFit,
  matrixPoints,
  medianOf,
  positiveLogRange,
  sampleLogLine,
  scaleColor,
  type DividendPoint,
} from "@/lib/valuation-chart-model";
import type { IndexQuoteRow, PercentileWindow, ValuationMetric } from "@/lib/valuation-types";

export const V2_METRICS: ReadonlyArray<{ value: ValuationMetric; label: string }> = [
  { value: "pe_ttm", label: "PE" },
  { value: "pb", label: "PB" },
  { value: "dividend_yield_ttm", label: "股息率" },
  { value: "erp", label: "风险溢价" },
];

export const V2_WINDOWS: ReadonlyArray<{ value: PercentileWindow; label: string }> = [
  { value: "1y", label: "1 年" },
  { value: "3y", label: "3 年" },
  { value: "5y", label: "5 年" },
  { value: "10y", label: "10 年" },
  { value: "all", label: "全历史" },
];

export type DividendMode = "absolute" | "relative";
export type DividendMetric = "pe_ttm" | "pb";

export const DIVIDEND_METRICS: ReadonlyArray<{ value: DividendMetric; label: string }> = [
  { value: "pb", label: "PB" },
  { value: "pe_ttm", label: "PE" },
];

function useChartTheme(): ChartTheme {
  const { resolvedTheme } = useTheme();
  return getChartTheme(resolvedTheme === "dark");
}

function mixHex(from: string, to: string, t: number): string {
  const ratio = Math.max(0, Math.min(1, t));
  const parse = (hex: string) => {
    const value = hex.replace("#", "");
    return [
      parseInt(value.slice(0, 2), 16) || 0,
      parseInt(value.slice(2, 4), 16) || 0,
      parseInt(value.slice(4, 6), 16) || 0,
    ];
  };
  const a = parse(from);
  const b = parse(to);
  return (
    "#" +
    [0, 1, 2]
      .map((index) =>
        Math.round(a[index] + (b[index] - a[index]) * ratio)
          .toString(16)
          .padStart(2, "0"),
      )
      .join("")
  );
}

/** ROE 连续色：低 ROE 琥珀 → 高 ROE 绿色（高 ROE + 高股息更具吸引力）。 */
function roeColor(roe: number | null, min: number, max: number, theme: ChartTheme): string {
  if (roe == null || !Number.isFinite(roe)) return withAlpha(theme.subtext, 0.55);
  const span = max - min;
  return mixHex(theme.palette[2], theme.up, span > 1e-9 ? (roe - min) / span : 0.5);
}

function matrixGradient(color: string, fromCorner: "top-left" | "bottom-right") {
  const strong = withAlpha(color, 0.2);
  const light = withAlpha(color, 0.02);
  return {
    type: "linear",
    x: fromCorner === "top-left" ? 0 : 1,
    y: fromCorner === "top-left" ? 0 : 1,
    x2: fromCorner === "top-left" ? 1 : 0,
    y2: fromCorner === "top-left" ? 1 : 0,
    colorStops: [
      { offset: 0, color: strong },
      { offset: 1, color: light },
    ],
  };
}

const CHART_ANIMATION = {
  animation: true,
  animationDuration: 320,
  animationDurationUpdate: 280,
  animationEasingUpdate: "cubicOut",
} as const;

/** 红利指数吸引力：PE/PB × 绝对/相对分位，颜色编码 ROE。 */
export function DividendValueChart({
  rows,
  mode,
  metric = "pb",
  windowLabel,
}: {
  rows: IndexQuoteRow[];
  mode: DividendMode;
  metric?: DividendMetric;
  windowLabel?: string;
}) {
  const theme = useChartTheme();
  const points = useMemo(() => dividendPoints(rows, mode, metric), [rows, mode, metric]);
  const metricLabel = metric === "pb" ? "PB" : "PE";
  const rankLabel = windowLabel ? windowLabel + "分位" : "分位";

  const roeValues = points.flatMap((point) => (point.roe == null ? [] : [point.roe]));
  const roeMin = roeValues.length ? Math.min(...roeValues) : null;
  const roeMax = roeValues.length ? Math.max(...roeValues) : null;

  if (points.length === 0) {
    return (
      <div className="flex h-[320px] items-center justify-center rounded-lg border border-dashed border-border text-xs text-muted-foreground">
        {mode === "relative"
          ? "暂无同时具备 " + metricLabel + " 与股息率 " + rankLabel + " 的红利指数"
          : "暂无同时具备 " + metricLabel + " 与股息率的红利指数"}
      </div>
    );
  }

  const maxSize = Math.max(1, ...points.map((point) => point.size));
  const scatter = {
    type: "scatter",
    symbolSize: (value: number[]) => 8 + 20 * Math.sqrt(Math.min(1, (value[2] ?? 0) / maxSize)),
    data: points.map((point) => ({
      value: [point.x, point.y, point.size],
      raw: point,
      itemStyle: {
        color: roeColor(
          point.roe,
          roeMin ?? 0,
          roeMax ?? (roeMin ?? 0) + 1,
          theme,
        ),
        opacity: 0.82,
        borderColor: theme.tooltipBg,
        borderWidth: 1.2,
      },
    })),
  };

  const tooltip = {
    confine: true,
    backgroundColor: theme.tooltipBg,
    borderColor: theme.tooltipBorder,
    textStyle: { color: theme.text, fontSize: 12 },
    formatter: (params: { data?: { raw?: DividendPoint } }) => {
      const raw = params.data?.raw;
      if (!raw) return "";
      const firstLine =
        mode === "relative"
          ? metricLabel + " " + rankLabel + " " + raw.x.toFixed(1) + "% · 股息率 " + rankLabel + " " + raw.y.toFixed(1) + "%"
          : metricLabel + " " + raw.x.toFixed(2) + " 倍 · 股息率 " + raw.y.toFixed(2) + "%";
      const roe = raw.roe == null ? "—" : raw.roe.toFixed(2) + "%";
      const dividend = raw.dividend == null ? "—" : raw.dividend.toFixed(2) + "%";
      const pe = raw.pe == null ? "—" : raw.pe.toFixed(2);
      const pb = raw.pb == null ? "—" : raw.pb.toFixed(2);
      return (
        "<b>" + raw.name + "</b> " + raw.code +
        "<br/>" + firstLine +
        "<br/>ROE " + roe + " · 股息率 " + dividend +
        "<br/>PE " + pe + " · PB " + pb +
        "<br/>基金规模 " + (raw.size / 1e8).toFixed(1) + " 亿"
      );
    },
  };

  let option: Record<string, unknown>;
  if (mode === "relative") {
    option = {
      ...CHART_ANIMATION,
      title: { show: false, text: "" },
      grid: { left: 52, right: 22, top: 40, bottom: 58, containLabel: true },
      tooltip,
      xAxis: {
        type: "value",
        min: 0,
        max: 100,
        name: metricLabel + " " + rankLabel + "（%，越低越便宜）",
        nameLocation: "middle",
        nameGap: 32,
        nameTextStyle: { color: theme.subtext, fontSize: 12 },
        axisLabel: { color: theme.subtext, fontSize: 11, formatter: "{value}%" },
        splitLine: { lineStyle: { color: theme.splitLine } },
      },
      yAxis: {
        type: "value",
        min: 0,
        max: 100,
        name: "股息率 " + rankLabel + "（%）",
        nameLocation: "middle",
        nameGap: 38,
        nameTextStyle: { color: theme.subtext, fontSize: 12 },
        axisLabel: { color: theme.subtext, fontSize: 11, formatter: "{value}%" },
        splitLine: { lineStyle: { color: theme.splitLine } },
      },
      series: [
        {
          ...scatter,
          markArea: {
            silent: true,
            data: DIVIDEND_QUADRANTS.map((quadrant) => {
              const color =
                quadrant.tone === "success"
                  ? theme.up
                  : quadrant.tone === "destructive"
                    ? theme.down
                    : quadrant.tone === "warning"
                      ? theme.palette[2]
                      : theme.palette[0];
              return [
                {
                  xAxis: quadrant.xMin,
                  yAxis: quadrant.yMin,
                  itemStyle: { color: withAlpha(color, quadrant.tone === "primary" ? 0.03 : 0.055) },
                },
                { xAxis: quadrant.xMax, yAxis: quadrant.yMax },
              ];
            }),
          },
          markLine: {
            silent: true,
            symbol: "none",
            label: { show: false },
            lineStyle: { color: theme.axisLine, type: "dashed", width: 1 },
            data: [{ xAxis: 50 }, { yAxis: 50 }],
          },
        },
        // 固定第二个 series 占位：从绝对模式切回时清空回归线，避免 ECharts merge 残留。
        { type: "line", data: [], showSymbol: false, silent: true, tooltip: { show: false } },
      ],
    };
  } else {
    const [xMin, xMax] = positiveLogRange(points.map((point) => point.x));
    const yields = points.map((point) => point.y);
    const rawMin = Math.min(...yields);
    const rawMax = Math.max(...yields);
    const span = rawMax - rawMin;
    const pad = span > 0 ? span * 0.14 : Math.max(Math.abs(rawMax) * 0.18, 0.25);
    const yMin = Math.max(0, rawMin - pad);
    const yMax = rawMax + pad > yMin ? rawMax + pad : yMin + 0.5;
    const medianX = medianOf(points.map((point) => point.x));
    const medianY = medianOf(yields);
    const reg = logFit(
      points.map((point) => ({ x: point.x, y: point.y })),
      { xName: metricLabel, yName: "股息率" },
    );
    option = {
      ...CHART_ANIMATION,
      title: {
        show: Boolean(reg),
        text: reg ? reg.equation + "   R² = " + reg.r2.toFixed(3) : "",
        left: 4,
        top: 0,
        textStyle: { color: theme.subtext, fontSize: 12, fontWeight: 400 },
      },
      grid: { left: 52, right: 22, top: 44, bottom: 58, containLabel: true },
      tooltip,
      xAxis: {
        type: "log",
        min: xMin,
        max: xMax,
        name: metricLabel + "（倍，对数轴）",
        nameLocation: "middle",
        nameGap: 32,
        nameTextStyle: { color: theme.subtext, fontSize: 12 },
        axisLabel: { color: theme.subtext, fontSize: 11, formatter: (value: number) => value.toFixed(2) },
        splitLine: { lineStyle: { color: theme.splitLine } },
      },
      yAxis: {
        type: "value",
        min: yMin,
        max: yMax,
        name: "股息率（%）",
        nameLocation: "middle",
        nameGap: 38,
        nameTextStyle: { color: theme.subtext, fontSize: 12 },
        axisLabel: { color: theme.subtext, fontSize: 11, formatter: (value: number) => value.toFixed(1) },
        splitLine: { lineStyle: { color: theme.splitLine } },
      },
      series: [
        {
          ...scatter,
          markArea: {
            silent: true,
            data: [
              [
                {
                  xAxis: xMin,
                  yAxis: medianY ?? yMin,
                  itemStyle: { color: withAlpha(theme.up, 0.07) },
                },
                { xAxis: medianX ?? xMax, yAxis: yMax },
              ],
              [
                {
                  xAxis: medianX ?? xMin,
                  yAxis: yMin,
                  itemStyle: { color: withAlpha(theme.down, 0.06) },
                },
                { xAxis: xMax, yAxis: medianY ?? yMax },
              ],
            ].filter((_, index) => (index === 0 ? medianX != null && medianY != null : medianX != null && medianY != null)),
          },
          markLine: {
            silent: true,
            symbol: "none",
            label: { show: false },
            lineStyle: { color: theme.axisLine, type: "dashed", width: 1 },
            data: [
              ...(medianX != null ? [{ xAxis: medianX }] : []),
              ...(medianY != null ? [{ yAxis: medianY }] : []),
            ],
          },
        },
        {
          type: "line",
          showSymbol: false,
          silent: true,
          data: reg ? sampleLogLine(points.map((point) => ({ x: point.x })), reg) : [],
          lineStyle: { color: theme.down, width: 1.5, type: "dashed" },
          tooltip: { show: false },
          z: 3,
        },
      ],
    };
  }

  const roeGradient = `linear-gradient(90deg, ${theme.palette[2]}, ${theme.up})`;
  return (
    <div>
      <EChart option={option} style={{ height: 320, width: "100%" }} />
      <div className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
        <span className="inline-flex items-center gap-1.5">
          气泡颜色 ROE
          <span
            className="h-1.5 w-14 rounded-full"
            style={{ background: roeGradient }}
            aria-hidden="true"
          />
          <span className="font-mono tabular-nums">
            {roeMin == null || roeMax == null
              ? "—"
              : roeMin.toFixed(1) + "% → " + roeMax.toFixed(1) + "%"}
          </span>
        </span>
        <span>气泡大小：基金规模</span>
        {mode === "absolute" ? <span>虚线：中位数</span> : null}
      </div>
    </div>
  );
}

function EmptyChart({ text }: { text: string }) {
  return (
    <div className="flex h-[300px] items-center justify-center rounded-lg border border-dashed border-border text-xs text-muted-foreground">
      {text}
    </div>
  );
}

type MatrixDatum = ReturnType<typeof matrixPoints>[number];

function buildMatrixOption(
  points: MatrixDatum[],
  kind: "roe-pb" | "pb-dividend",
  theme: ChartTheme,
): Record<string, unknown> {
  const xs = points.map((point) => point.x);
  const ys = points.map((point) => point.y);
  const xDataMin = Math.min(...xs);
  const xDataMax = Math.max(...xs);
  const yDataMin = Math.min(...ys);
  const yDataMax = Math.max(...ys);
  const xSpan = xDataMax - xDataMin;
  const ySpan = yDataMax - yDataMin;
  const xPad = xSpan > 0 ? xSpan * 0.12 : Math.max(Math.abs(xDataMax) * 0.12, 0.5);
  const yPad = ySpan > 0 ? ySpan * 0.12 : Math.max(Math.abs(yDataMax) * 0.12, 0.5);
  const xMin = kind === "pb-dividend" ? 0 : Math.max(0.01, xDataMin - xPad);
  const xMax = kind === "pb-dividend" ? 100 : Math.max(xDataMax + xPad, xMin + 0.01);
  const yMin = kind === "pb-dividend" ? Math.max(0, yDataMin - yPad) : yDataMin - yPad;
  const yMax = yDataMax + yPad > yMin ? yDataMax + yPad : yMin + 1;
  const splitX = kind === "pb-dividend" ? 50 : (medianOf(xs) ?? (xMin + xMax) / 2);
  const splitY = medianOf(ys) ?? (yMin + yMax) / 2;
  const xName = kind === "roe-pb" ? "PB（倍）" : "PB 分位（%）";
  const yName = kind === "roe-pb" ? "ROE（%）" : "股息率（%）";

  const maxSize = Math.max(1, ...points.map((point) => point.size));
  const xAxisLabel = (value: number) =>
    kind === "pb-dividend" ? value.toFixed(0) + "%" : value.toFixed(1);
  const yAxisLabel = (value: number) =>
    kind === "roe-pb" ? value.toFixed(1) + "%" : value.toFixed(1) + "%";

  return {
    ...CHART_ANIMATION,
    grid: { left: 52, right: 24, top: 28, bottom: 56, containLabel: true },
    tooltip: {
      confine: true,
      backgroundColor: theme.tooltipBg,
      borderColor: theme.tooltipBorder,
      textStyle: { color: theme.text, fontSize: 12 },
      formatter: (params: { data?: { raw?: MatrixDatum } }) => {
        const raw = params.data?.raw;
        if (!raw) return "";
        return kind === "roe-pb"
          ? "<b>" + raw.name + "</b> " + raw.code +
              "<br/>ROE " + raw.y.toFixed(2) + "% · PB " + raw.x.toFixed(2) + " 倍" +
              "<br/>性价比得分 " + raw.score.toFixed(0) + " / 100"
          : "<b>" + raw.name + "</b> " + raw.code +
              "<br/>PB 分位 " + raw.x.toFixed(1) + "% · 股息率 " + raw.y.toFixed(2) + "%" +
              "<br/>吸引力得分 " + raw.score.toFixed(0) + " / 100";
      },
    },
    xAxis: {
      type: "value",
      min: xMin,
      max: xMax,
      name: xName,
      nameLocation: "middle",
      nameGap: 32,
      nameTextStyle: { color: theme.subtext, fontSize: 12 },
      axisLabel: {
        color: theme.subtext,
        fontSize: 11,
        formatter: xAxisLabel,
      },
      splitLine: { lineStyle: { color: theme.splitLine } },
    },
    yAxis: {
      type: "value",
      min: yMin,
      max: yMax,
      name: yName,
      nameLocation: "middle",
      nameGap: 40,
      nameTextStyle: { color: theme.subtext, fontSize: 12 },
      axisLabel: {
        color: theme.subtext,
        fontSize: 11,
        formatter: yAxisLabel,
      },
      splitLine: { lineStyle: { color: theme.splitLine } },
    },
    series: [
      {
        type: "scatter",
        symbolSize: (value: number[]) => 7 + 16 * Math.sqrt(Math.min(1, (value[2] ?? 0) / maxSize)),
        data: points.map((point) => ({
          value: [point.x, point.y, point.size],
          raw: point,
          itemStyle: {
            color: scaleColor(100 - point.score, theme),
            opacity: 0.88,
            borderColor: theme.tooltipBg,
            borderWidth: 1.2,
          },
        })),
        markArea: {
          silent: true,
          data: [
            [
              {
                xAxis: xMin,
                yAxis: splitY,
                itemStyle: { color: matrixGradient(theme.up, "top-left") },
              },
              { xAxis: splitX, yAxis: yMax },
            ],
            [
              {
                xAxis: splitX,
                yAxis: yMin,
                itemStyle: { color: matrixGradient(theme.down, "bottom-right") },
              },
              { xAxis: xMax, yAxis: splitY },
            ],
          ],
        },
        markLine: {
          silent: true,
          symbol: "none",
          label: { show: false },
          lineStyle: { color: theme.axisLine, type: "dashed", width: 1 },
          data: [{ xAxis: splitX }, { yAxis: splitY }],
        },
      },
    ],
  };
}

function MatrixLegend({ theme }: { theme: ChartTheme }) {
  const gradient = `linear-gradient(90deg, ${scaleColor(100, theme)}, ${scaleColor(50, theme)}, ${scaleColor(0, theme)})`;
  return (
    <div className="mt-1 flex flex-wrap items-center justify-between gap-x-4 gap-y-1 text-xs text-muted-foreground">
      <span className="inline-flex items-center gap-1.5">
        危险
        <span
          className="h-1.5 w-24 rounded-full"
          style={{ background: gradient }}
          aria-hidden="true"
        />
        吸引
      </span>
      <span>气泡大小：基金规模 · 虚线：中位数</span>
    </div>
  );
}

/** 估值矩阵 1：PB 分位 × 股息率。 */
export function PbDividendMatrix({ rows }: { rows: IndexQuoteRow[] }) {
  const theme = useChartTheme();
  const points = useMemo(() => matrixPoints(rows, "pb-dividend"), [rows]);
  if (points.length < 3) return <EmptyChart text="PB 分位或股息率数据不足，暂无法绘制矩阵" />;
  return (
    <div>
      <EChart option={buildMatrixOption(points, "pb-dividend", theme)} style={{ height: 300, width: "100%" }} />
      <MatrixLegend theme={theme} />
    </div>
  );
}

/** 估值矩阵 2：ROE × PB（市赚率视角）。 */
export function RoePbMatrix({ rows }: { rows: IndexQuoteRow[] }) {
  const theme = useChartTheme();
  const points = useMemo(() => matrixPoints(rows, "roe-pb"), [rows]);
  if (points.length < 3) return <EmptyChart text="ROE 或 PB 数据不足，暂无法绘制矩阵" />;
  return (
    <div>
      <EChart option={buildMatrixOption(points, "roe-pb", theme)} style={{ height: 300, width: "100%" }} />
      <MatrixLegend theme={theme} />
    </div>
  );
}

/** 图表卡：标题 + 一行说明 + 图表本体（可选标题旁说明 / 右上角操作）。 */
export function ChartCard({
  title,
  desc,
  titleExtra,
  aside,
  children,
  className,
  bodyClassName,
}: {
  title: string;
  desc?: string;
  titleExtra?: ReactNode;
  aside?: ReactNode;
  children: ReactNode;
  className?: string;
  /** 图表本体容器的附加 class（如 flex 居中 + 上下 padding，避免 ECharts 贴边）。 */
  bodyClassName?: string;
}) {
  return (
    <section className={cn("flex flex-col rounded-xl border border-border bg-card p-4 sm:p-5", className)}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="flex items-center gap-1 text-base font-medium tracking-tight">
            {title}
            {titleExtra}
          </h3>
          {desc ? <p className="mt-1 text-xs text-muted-foreground">{desc}</p> : null}
        </div>
        {aside}
      </div>
      <div className={cn("mt-3", bodyClassName)}>{children}</div>
    </section>
  );
}
