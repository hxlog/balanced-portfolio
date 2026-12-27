"use client";

import dynamic from "next/dynamic";
import { useMemo, useState, type ReactNode } from "react";
import { useTheme } from "next-themes";
import { DashboardToc, type TocItem } from "@/components/DashboardToc";
import { getChartTheme, type ChartTheme } from "@/lib/chart-theme";
import {
  MACRO_TENORS,
  alignSeriesByDate,
  formatAxisTick,
  formatDisplayValue,
  getDisplaySpec,
  isIsoDate,
  latestDisplayValue,
  latestPointOnOrBefore,
  pickSeriesPointsForRange,
  type AxisGroup,
  type CurveCountry,
  type CurveRefKey,
  type DisplaySpec,
  type MacroDashboardModel,
  type MacroPoint,
  type MacroRange,
  type MacroSeriesHistory,
} from "@/lib/macro-analysis";

const LazyEChart = dynamic(
  () => import("@/components/EChart").then((mod) => mod.EChart),
  {
    ssr: false,
    loading: () => (
      <div
        className="h-[320px] w-full animate-pulse rounded-xl bg-muted/30"
        aria-hidden="true"
      />
    ),
  },
);

const TOC_ITEMS: TocItem[] = [
  { id: "macro-curves", label: "期限结构" },
  { id: "macro-slope", label: "期限利差" },
  { id: "macro-cross", label: "中美 10Y" },
  { id: "macro-real", label: "实际利率与通胀" },
  { id: "macro-credit", label: "信用风险" },
  { id: "macro-liquidity", label: "流动性" },
  { id: "macro-method", label: "口径与授权" },
];

const RANGE_OPTIONS: readonly { key: MacroRange; label: string }[] = [
  { key: "3m", label: "3M" },
  { key: "1y", label: "1Y" },
  { key: "3y", label: "3Y" },
];

const CURVE_REF_OPTIONS: readonly { key: CurveRefKey; label: string }[] = [
  { key: "current", label: "当前" },
  { key: "m1", label: "1个月前" },
  { key: "y1", label: "1年前" },
];

const CURVE_COUNTRIES: readonly { key: CurveCountry; label: string }[] = [
  { key: "cn", label: "中国" },
  { key: "us", label: "美国" },
];

type LineType = "solid" | "dashed" | "dotted";
type AxisSide = "left" | "right";

interface HistorySeriesDef {
  key: string;
  code: string;
  name: string;
  axis: AxisSide;
  color: string;
  lineType?: LineType;
  forceSymbol?: boolean;
}

interface PreparedHistorySeries extends HistorySeriesDef {
  spec: DisplaySpec;
  displayPoints: MacroPoint[];
}

interface TermSeriesMeta {
  key: string;
  name: string;
  date: string;
  values: number[];
  color: string;
  lineType: LineType;
  symbol: "circle" | "diamond";
}

function paletteColor(theme: ChartTheme, index: number): string {
  return theme.palette[index] ?? theme.palette[0] ?? theme.text;
}

function toggleAvailable<T extends string>(
  selected: readonly T[],
  key: T,
  available: readonly T[],
): T[] {
  const valid = selected.filter((item) => available.includes(item));
  if (valid.includes(key)) {
    if (valid.length <= 1) return valid;
    return valid.filter((item) => item !== key);
  }
  return [...valid, key];
}

function axisDateFromParams(params: unknown, dates: readonly string[]): string | null {
  const first = Array.isArray(params) ? params[0] : params;
  if (!first || typeof first !== "object") return null;
  const obj = first as { axisValue?: unknown; name?: unknown; dataIndex?: unknown };
  if (typeof obj.axisValue === "string" && isIsoDate(obj.axisValue)) {
    return obj.axisValue;
  }
  if (typeof obj.name === "string" && isIsoDate(obj.name)) return obj.name;
  if (typeof obj.dataIndex === "number") return dates[obj.dataIndex] ?? null;
  return null;
}

function termIndexFromParams(params: unknown): number {
  const first = Array.isArray(params) ? params[0] : params;
  if (!first || typeof first !== "object") return -1;
  const obj = first as { axisValue?: unknown; name?: unknown; dataIndex?: unknown };
  if (
    typeof obj.dataIndex === "number" &&
    obj.dataIndex >= 0 &&
    obj.dataIndex < MACRO_TENORS.length
  ) {
    return obj.dataIndex;
  }
  const value =
    typeof obj.axisValue === "string"
      ? obj.axisValue
      : typeof obj.name === "string"
        ? obj.name
        : null;
  if (!value) return -1;
  return MACRO_TENORS.findIndex((tenor) => tenor.label === value);
}

function formatXAxisDate(iso: string, range: MacroRange): string {
  if (!isIsoDate(iso)) return iso;
  return range === "3y" ? iso.slice(2, 7) : iso.slice(5);
}

function makeYAxis(args: {
  group: AxisGroup;
  name: string;
  showSplitLine: boolean;
  theme: ChartTheme;
  align: "left" | "right";
}): Record<string, unknown> {
  const { group, name, showSplitLine, theme, align } = args;
  return {
    type: "value",
    name,
    nameLocation: "end",
    nameGap: 12,
    nameTextStyle: {
      color: theme.subtext,
      fontSize: 11,
      align,
    },
    axisLine: {
      show: true,
      lineStyle: { color: theme.axisLine },
    },
    axisTick: { show: false },
    axisLabel: {
      color: theme.subtext,
      fontSize: 10,
      formatter: (value: number) => formatAxisTick(group, value),
    },
    splitLine: {
      show: showSplitLine,
      lineStyle: { color: theme.splitLine },
    },
  };
}

function prepareHistorySeries(
  defs: readonly HistorySeriesDef[],
  history: Record<string, MacroSeriesHistory>,
  range: MacroRange,
  asOfDate: string | null,
  today: string,
): PreparedHistorySeries[] {
  const prepared: PreparedHistorySeries[] = [];
  for (const def of defs) {
    const points = pickSeriesPointsForRange(history[def.code], range, asOfDate, today);
    if (points.length === 0) continue;
    const spec = getDisplaySpec(def.code);
    prepared.push({
      ...def,
      spec,
      displayPoints: points.map((point) => ({
        d: point.d,
        v: point.v * spec.factor,
      })),
    });
  }
  return prepared;
}

function historyTooltipFormatter(
  params: unknown,
  prepared: readonly PreparedHistorySeries[],
  dates: readonly string[],
  theme: ChartTheme,
): string {
  const date = axisDateFromParams(params, dates);
  if (!date) return "";

  const rows = prepared
    .map((series) => {
      const observation = latestPointOnOrBefore(series.displayPoints, date);
      const valueText = observation
        ? formatDisplayValue(series.spec, observation.v)
        : "—";
      const dateSuffix =
        observation && observation.d !== date
          ? ` <span style="opacity:.62;font-weight:400">· ${observation.d}</span>`
          : "";
      return `<div style="display:flex;align-items:baseline;justify-content:space-between;gap:16px;line-height:1.65"><span style="display:inline-flex;align-items:center;gap:6px;color:${theme.subtext};white-space:nowrap"><span style="display:inline-block;width:7px;height:7px;border-radius:9999px;background:${series.color};flex:0 0 auto"></span>${series.name}</span><span style="font-weight:600;color:${theme.text};white-space:nowrap">${valueText}${dateSuffix}</span></div>`;
    })
    .join("");

  return `<div style="min-width:220px;font-size:12px;font-variant-numeric:tabular-nums"><div style="margin-bottom:5px;font-weight:600;color:${theme.text}">${date}<span style="font-weight:400;opacity:.62"> · 截至该日最近观测</span></div>${rows}</div>`;
}

function termTooltipFormatter(
  params: unknown,
  defs: readonly TermSeriesMeta[],
  theme: ChartTheme,
): string {
  const index = termIndexFromParams(params);
  if (index < 0 || index >= MACRO_TENORS.length) return "";
  const tenor = MACRO_TENORS[index];
  if (!tenor) return "";

  const rows = defs
    .map((series) => {
      const value = series.values[index];
      const valueText =
        typeof value === "number" && Number.isFinite(value)
          ? `${value.toFixed(3)}%`
          : "—";
      return `<div style="display:flex;align-items:baseline;justify-content:space-between;gap:16px;line-height:1.65"><span style="display:inline-flex;align-items:center;gap:6px;color:${theme.subtext};white-space:nowrap"><span style="display:inline-block;width:7px;height:7px;border-radius:9999px;background:${series.color};flex:0 0 auto"></span>${series.name}</span><span style="font-weight:600;color:${theme.text};white-space:nowrap">${valueText}<span style="opacity:.62;font-weight:400"> · ${series.date}</span></span></div>`;
    })
    .join("");

  return `<div style="min-width:230px;font-size:12px;font-variant-numeric:tabular-nums"><div style="margin-bottom:5px;font-weight:600;color:${theme.text}">${tenor.label}<span style="font-weight:400;opacity:.62"> · ${tenor.years} 年</span></div>${rows}</div>`;
}

function buildHistoryChartOption(args: {
  prepared: readonly PreparedHistorySeries[];
  today: string;
  range: MacroRange;
  theme: ChartTheme;
  leftAxisName: string;
  rightAxisName: string;
}): Record<string, unknown> | null {
  const { prepared, today, range, theme, leftAxisName, rightAxisName } = args;
  if (prepared.length === 0) return null;

  const aligned = alignSeriesByDate(
    prepared.map((series) => ({ key: series.key, points: series.displayPoints })),
    today,
  );
  if (aligned.dates.length === 0) return null;

  const leftDefs = prepared.filter((series) => series.axis === "left");
  const rightDefs = prepared.filter((series) => series.axis === "right");
  const dual = leftDefs.length > 0 && rightDefs.length > 0;
  const leftGroup: AxisGroup =
    leftDefs[0]?.spec.axisGroup ?? rightDefs[0]?.spec.axisGroup ?? "percent";
  const rightGroup: AxisGroup = rightDefs[0]?.spec.axisGroup ?? leftGroup;

  const leftAxis = makeYAxis({
    group: leftGroup,
    name: leftDefs.length > 0 ? leftAxisName : rightAxisName,
    showSplitLine: true,
    theme,
    align: "left",
  });
  const rightAxis = makeYAxis({
    group: rightGroup,
    name: rightAxisName,
    showSplitLine: false,
    theme,
    align: "right",
  });

  const series = prepared.map((series) => {
    const yAxisIndex = dual && series.axis === "right" ? 1 : 0;
    const showSymbol =
      series.forceSymbol ?? series.displayPoints.length <= 24;
    return {
      name: series.name,
      type: "line",
      yAxisIndex,
      data: aligned.dates.map(
        (date) => aligned.valuesByKey[series.key]?.[date] ?? null,
      ),
      smooth: false,
      connectNulls: true,
      showSymbol,
      symbol: "circle",
      symbolSize: series.forceSymbol ? 5 : 4,
      lineStyle: {
        width: yAxisIndex === 0 ? 2.2 : 1.9,
        color: series.color,
        type: series.lineType ?? "solid",
      },
      itemStyle: { color: series.color },
      emphasis: { focus: "series" },
      z: yAxisIndex === 0 ? 3 : 2,
    };
  });

  return {
    animation: false,
    color: prepared.map((series) => series.color),
    grid: { left: 6, right: 6, top: 74, bottom: 4, containLabel: true },
    legend: {
      top: 0,
      left: 0,
      right: 0,
      type: "scroll",
      icon: "roundRect",
      itemWidth: 12,
      itemHeight: 6,
      itemGap: 10,
      textStyle: { color: theme.subtext, fontSize: 11 },
      pageTextStyle: { color: theme.subtext },
      pageIconColor: theme.subtext,
      pageIconInactiveColor: theme.axisLine,
    },
    tooltip: {
      trigger: "axis",
      confine: true,
      backgroundColor: theme.tooltipBg,
      borderColor: theme.tooltipBorder,
      borderWidth: 1,
      padding: [10, 12],
      textStyle: { color: theme.text, fontSize: 12 },
      extraCssText:
        "box-shadow:0 10px 30px rgba(15,10,35,0.14);border-radius:12px;font-variant-numeric:tabular-nums;",
      formatter: (params: unknown) =>
        historyTooltipFormatter(params, prepared, aligned.dates, theme),
    },
    axisPointer: {
      lineStyle: { color: theme.axisLine, width: 1 },
    },
    xAxis: {
      type: "category",
      data: aligned.dates,
      boundaryGap: false,
      axisLine: { lineStyle: { color: theme.axisLine } },
      axisTick: { show: false },
      axisLabel: {
        color: theme.subtext,
        fontSize: 10,
        hideOverlap: true,
        margin: 10,
        formatter: (value: string) => formatXAxisDate(value, range),
      },
      splitLine: { show: false },
      axisPointer: { label: { show: false } },
    },
    yAxis: dual ? [leftAxis, rightAxis] : leftAxis,
    series,
  };
}

function buildTermChartOption(
  defs: readonly TermSeriesMeta[],
  theme: ChartTheme,
): Record<string, unknown> | null {
  if (defs.length === 0) return null;

  return {
    animation: false,
    grid: { left: 6, right: 12, top: 44, bottom: 4, containLabel: true },
    tooltip: {
      trigger: "axis",
      confine: true,
      backgroundColor: theme.tooltipBg,
      borderColor: theme.tooltipBorder,
      borderWidth: 1,
      padding: [10, 12],
      textStyle: { color: theme.text, fontSize: 12 },
      extraCssText:
        "box-shadow:0 10px 30px rgba(15,10,35,0.14);border-radius:12px;font-variant-numeric:tabular-nums;",
      formatter: (params: unknown) => termTooltipFormatter(params, defs, theme),
    },
    axisPointer: {
      lineStyle: { color: theme.axisLine, width: 1 },
    },
    xAxis: {
      type: "category",
      data: MACRO_TENORS.map((tenor) => tenor.label),
      boundaryGap: false,
      axisLine: { lineStyle: { color: theme.axisLine } },
      axisTick: { show: false },
      axisLabel: { color: theme.subtext, fontSize: 11 },
      axisPointer: { label: { show: false } },
    },
    yAxis: makeYAxis({
      group: "percent",
      name: "收益率 (%)",
      showSplitLine: true,
      theme,
      align: "left",
    }),
    series: defs.map((series) => ({
      name: series.name,
      type: "line",
      data: series.values,
      smooth: false,
      showSymbol: true,
      symbol: series.symbol,
      symbolSize: 5,
      connectNulls: false,
      lineStyle: {
        width: series.lineType === "solid" ? 2.6 : 1.9,
        color: series.color,
        type: series.lineType,
        opacity:
          series.lineType === "dotted"
            ? 0.78
            : series.lineType === "dashed"
              ? 0.9
              : 1,
      },
      itemStyle: { color: series.color },
      emphasis: { focus: "series" },
    })),
  };
}

function KpiCard({
  data,
  code,
  label,
}: {
  data: MacroDashboardModel;
  code: string;
  label: string;
}) {
  const item = latestDisplayValue(data.latest, code, data.today);
  return (
    <div className="rounded-xl border border-border bg-card/70 p-3.5">
      <div className="text-[11px] font-medium tracking-wide text-muted-foreground">
        {label}
      </div>
      <div className="mt-1 text-lg font-semibold tabular-nums text-foreground">
        {item ? item.text : "不可用"}
      </div>
      <div className="mt-0.5 text-[11px] tabular-nums text-muted-foreground">
        {item ? `统计日 ${item.date}` : "未授权或暂无观测"}
      </div>
    </div>
  );
}

function LatestInline({
  data,
  code,
  label,
}: {
  data: MacroDashboardModel;
  code: string;
  label: string;
}) {
  const item = latestDisplayValue(data.latest, code, data.today);
  return (
    <span className="inline-flex items-center gap-1.5 rounded-full border border-border/80 bg-background/60 px-2.5 py-1 text-[11px]">
      <span className="text-muted-foreground">{label}</span>
      <span className="font-medium tabular-nums text-foreground">
        {item ? item.text : "不可用"}
      </span>
      {item ? (
        <span className="text-[10px] tabular-nums text-muted-foreground">
          {item.date}
        </span>
      ) : null}
    </span>
  );
}

function SectionCard({
  id,
  title,
  description,
  stats,
  footer,
  children,
}: {
  id: string;
  title: string;
  description?: ReactNode;
  stats?: ReactNode;
  footer?: ReactNode;
  children: ReactNode;
}) {
  const headingId = `${id}-title`;
  return (
    <section
      id={id}
      aria-labelledby={headingId}
      className="scroll-mt-24 rounded-2xl border border-border bg-card/70 p-4 shadow-sm sm:p-5"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2
            id={headingId}
            className="text-base font-semibold tracking-tight sm:text-lg"
          >
            {title}
          </h2>
          {description ? (
            <p className="mt-1 max-w-3xl text-xs leading-relaxed text-muted-foreground sm:text-sm">
              {description}
            </p>
          ) : null}
        </div>
        {stats ? <div className="flex flex-wrap gap-1.5">{stats}</div> : null}
      </div>
      <div className="mt-4">{children}</div>
      {footer ? (
        <div className="mt-3 border-t border-border/70 pt-2.5 text-[11px] leading-relaxed text-muted-foreground">
          {footer}
        </div>
      ) : null}
    </section>
  );
}

function ChartFrame({
  option,
  label,
  height = "clamp(300px, 46vw, 380px)",
}: {
  option: Record<string, unknown>;
  label: string;
  height?: string;
}) {
  return (
    <figure className="min-w-0" role="img" aria-label={label}>
      <LazyEChart option={option} style={{ height, width: "100%" }} />
    </figure>
  );
}

function EmptyChart({ message }: { message: string }) {
  return (
    <div
      className="flex min-h-[220px] items-center justify-center rounded-xl border border-dashed border-border bg-muted/20 px-4 text-center text-xs text-muted-foreground"
      role="status"
    >
      {message}
    </div>
  );
}

function RangeToggle({
  value,
  onChange,
}: {
  value: MacroRange;
  onChange: (next: MacroRange) => void;
}) {
  return (
    <div
      role="group"
      aria-label="历史图表区间"
      className="inline-flex rounded-full border border-border bg-background/70 p-0.5"
    >
      {RANGE_OPTIONS.map((option) => {
        const active = option.key === value;
        return (
          <button
            key={option.key}
            type="button"
            aria-pressed={active}
            onClick={() => onChange(option.key)}
            className={`rounded-full px-2.5 py-1 text-[11px] font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/50 focus-visible:ring-offset-2 focus-visible:ring-offset-background ${
              active
                ? "bg-primary/15 text-primary"
                : "text-muted-foreground hover:text-foreground"
            }`}
          >
            {option.label}
          </button>
        );
      })}
    </div>
  );
}

function MultiToggle<T extends string>({
  label,
  options,
  selected,
  onToggle,
}: {
  label: string;
  options: readonly {
    key: T;
    label: string;
    disabled?: boolean;
    title?: string;
    dotColor?: string;
  }[];
  selected: readonly T[];
  onToggle: (key: T) => void;
}) {
  return (
    <div role="group" aria-label={label} className="flex flex-wrap items-center gap-1.5">
      <span className="mr-0.5 text-[11px] text-muted-foreground">{label}</span>
      {options.map((option) => {
        const active = !option.disabled && selected.includes(option.key);
        return (
          <button
            key={option.key}
            type="button"
            aria-pressed={active}
            disabled={option.disabled}
            title={option.title}
            onClick={() => onToggle(option.key)}
            className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/50 focus-visible:ring-offset-2 focus-visible:ring-offset-background disabled:cursor-not-allowed disabled:opacity-35 ${
              active
                ? "border-primary/35 bg-primary/10 text-primary"
                : "border-border bg-background/50 text-muted-foreground hover:bg-accent/60 hover:text-foreground"
            }`}
          >
            {option.dotColor ? (
              <span
                aria-hidden="true"
                className="inline-block h-1.5 w-1.5 rounded-full"
                style={{ backgroundColor: option.dotColor }}
              />
            ) : null}
            {option.label}
          </button>
        );
      })}
    </div>
  );
}

export function MacroClient({ data }: { data: MacroDashboardModel }) {
  const { resolvedTheme } = useTheme();
  const isDark = resolvedTheme === "dark";
  const theme = getChartTheme(isDark);

  const [range, setRange] = useState<MacroRange>("1y");
  const [selectedRefs, setSelectedRefs] = useState<CurveRefKey[]>(() =>
    data.curves.snapshots.map((snapshot) => snapshot.key),
  );
  const [selectedCountries, setSelectedCountries] = useState<CurveCountry[]>([
    "cn",
    "us",
  ]);

  const availableRefKeys = data.curves.snapshots.map((snapshot) => snapshot.key);
  const snapshotByKey = useMemo(
    () =>
      new Map(data.curves.snapshots.map((snapshot) => [snapshot.key, snapshot] as const)),
    [data.curves.snapshots],
  );

  const termOption = useMemo(() => {
    const chartTheme = getChartTheme(isDark);
    const snapshotMap = new Map(
      data.curves.snapshots.map((snapshot) => [snapshot.key, snapshot] as const),
    );
    const defs: TermSeriesMeta[] = [];

    for (const country of CURVE_COUNTRIES) {
      if (!selectedCountries.includes(country.key)) continue;
      for (const ref of CURVE_REF_OPTIONS) {
        if (!selectedRefs.includes(ref.key)) continue;
        const snapshot = snapshotMap.get(ref.key);
        if (!snapshot) continue;
        const points = country.key === "cn" ? snapshot.cn : snapshot.us;
        defs.push({
          key: `${country.key}-${ref.key}`,
          name: `${country.label}·${ref.label}`,
          date: snapshot.date,
          values: points.map((point) => point.value),
          color:
            country.key === "cn"
              ? paletteColor(chartTheme, 0)
              : paletteColor(chartTheme, 1),
          lineType:
            ref.key === "current"
              ? "solid"
              : ref.key === "m1"
                ? "dashed"
                : "dotted",
          symbol: country.key === "cn" ? "circle" : "diamond",
        });
      }
    }

    return buildTermChartOption(defs, chartTheme);
  }, [data.curves.snapshots, selectedRefs, selectedCountries, isDark]);

  const historyOptions = useMemo(() => {
    const chartTheme = getChartTheme(isDark);
    const p0 = paletteColor(chartTheme, 0);
    const p1 = paletteColor(chartTheme, 1);
    const p2 = paletteColor(chartTheme, 2);
    const p3 = paletteColor(chartTheme, 3);
    const p4 = paletteColor(chartTheme, 4);

    const build = (
      defs: HistorySeriesDef[],
      leftAxisName: string,
      rightAxisName: string,
    ) =>
      buildHistoryChartOption({
        prepared: prepareHistorySeries(
          defs,
          data.history,
          range,
          data.asOfDate,
          data.today,
        ),
        today: data.today,
        range,
        theme: chartTheme,
        leftAxisName,
        rightAxisName,
      });

    return {
      slope: build(
        [
          {
            key: "cnSlope",
            code: "cn_10y_2y_spread",
            name: "中国 10Y−2Y",
            axis: "left",
            color: p0,
          },
          {
            key: "usSlope",
            code: "us_10y_2y_spread",
            name: "美国 10Y−2Y",
            axis: "left",
            color: p1,
          },
        ],
        "利差 (bp)",
        "利差 (bp)",
      ),
      cross: build(
        [
          {
            key: "cn10",
            code: "cn_10y_yield",
            name: "中国 10Y",
            axis: "left",
            color: p0,
          },
          {
            key: "us10",
            code: "us_10y_yield",
            name: "美国 10Y",
            axis: "left",
            color: p1,
          },
          {
            key: "crossSpread",
            code: "cn_us_10y_spread",
            name: "中美 10Y 利差",
            axis: "right",
            color: p4,
            lineType: "dashed",
          },
        ],
        "收益率 (%)",
        "利差 (bp)",
      ),
      real: build(
        [
          {
            key: "usNominal",
            code: "us_10y_yield",
            name: "美国 10Y 名义",
            axis: "left",
            color: p0,
          },
          {
            key: "usReal",
            code: "us_10y_real_yield",
            name: "美国 10Y 实际",
            axis: "left",
            color: p1,
          },
          {
            key: "usBreakeven",
            code: "us_10y_breakeven",
            name: "盈亏平衡通胀",
            axis: "right",
            color: p4,
            lineType: "dashed",
          },
        ],
        "收益率 (%)",
        "盈亏平衡 (bp)",
      ),
      credit: build(
        [
          {
            key: "cnAaa",
            code: "cn_aaa_3y_spread_bp",
            name: "中国 AAA 3Y",
            axis: "left",
            color: p0,
          },
          {
            key: "gz",
            code: "gz_spread",
            name: "GZ 利差",
            axis: "right",
            color: p1,
            forceSymbol: true,
          },
          {
            key: "ebp",
            code: "ebp",
            name: "EBP",
            axis: "right",
            color: p4,
            lineType: "dashed",
            forceSymbol: true,
          },
        ],
        "信用利差 (bp)",
        "GZ / EBP (%)",
      ),
      liquidity: build(
        [
          {
            key: "walcl",
            code: "walcl",
            name: "WALCL",
            axis: "left",
            color: p0,
          },
          {
            key: "wdtgal",
            code: "wdtgal",
            name: "WDTGAL",
            axis: "left",
            color: p1,
          },
          {
            key: "wrbwfrbl",
            code: "wrbwfrbl",
            name: "WRBWFRBL",
            axis: "left",
            color: p3,
          },
          {
            key: "sofr",
            code: "sofr",
            name: "SOFR",
            axis: "right",
            color: p2,
          },
        ],
        "规模 (百万美元)",
        "SOFR (%)",
      ),
    };
  }, [data.history, data.asOfDate, data.today, range, isDark]);

  const handleToggleRef = (key: CurveRefKey) => {
    setSelectedRefs((prev) => toggleAvailable<CurveRefKey>(prev, key, availableRefKeys));
  };

  const handleToggleCountry = (key: CurveCountry) => {
    setSelectedCountries((prev) =>
      toggleAvailable<CurveCountry>(prev, key, ["cn", "us"]),
    );
  };

  const curveDates = data.curves.snapshots
    .map((snapshot) => `${snapshot.label} ${snapshot.date}`)
    .join(" · ");

  return (
    <div className="mx-auto w-full max-w-[1520px] px-4 pb-16 pt-5 sm:px-6 lg:px-8">
      <div className="flex gap-6">
        <DashboardToc items={TOC_ITEMS} />

        <div className="min-w-0 flex-1 space-y-4">
          {data.notice ? (
            <div
              role="status"
              className="rounded-2xl border border-border bg-muted/30 px-4 py-3 text-xs leading-relaxed text-foreground"
            >
              {data.notice}
            </div>
          ) : null}

          <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-border bg-card/60 px-4 py-3">
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
              <span>
                观测截至{" "}
                <span className="font-medium tabular-nums text-foreground">
                  {data.asOfDate ?? "—"}
                </span>
              </span>
              <span>
                共同完整交易日{" "}
                <span className="font-medium tabular-nums text-foreground">
                  {data.curves.latestCommonDate ?? "—"}
                </span>
              </span>
              <span className="hidden sm:inline">混合频率原始观测 · 曲线不做前向填充</span>
            </div>
            <div className="flex items-center gap-2">
              <span className="text-xs text-muted-foreground">历史区间</span>
              <RangeToggle value={range} onChange={setRange} />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-5">
            <KpiCard data={data} code="cn_10y_2y_spread" label="中国 10Y−2Y" />
            <KpiCard data={data} code="us_10y_2y_spread" label="美国 10Y−2Y" />
            <KpiCard data={data} code="cn_us_10y_spread" label="中美 10Y 利差" />
            <KpiCard data={data} code="us_10y_real_yield" label="美国 10Y 实际收益率" />
            <KpiCard data={data} code="us_10y_breakeven" label="美国 10Y 盈亏平衡" />
          </div>

          <SectionCard
            id="macro-curves"
            title="期限结构曲线"
            description="中美 8 个期限，当前 / 1个月前 / 1年前，各自取最近的中美完整共同交易日；缺少完整共同交易日则不生成该曲线。"
            stats={
              <span className="rounded-full border border-border/80 bg-background/60 px-2.5 py-1 text-[11px] text-muted-foreground">
                共同完整交易日{" "}
                <span className="font-medium tabular-nums text-foreground">
                  {data.curves.latestCommonDate ?? "—"}
                </span>
              </span>
            }
            footer={
              <span>
                {curveDates
                  ? `参考期实际交易日：${curveDates}。`
                  : "暂无共同完整交易日曲线。"}
                单位 %；仅连接实际收益率点，不补值。
              </span>
            }
          >
            <div className="mb-3 flex flex-wrap items-center gap-x-4 gap-y-2">
              <MultiToggle<CurveRefKey>
                label="对比基准"
                options={CURVE_REF_OPTIONS.map((option) => {
                  const snapshot = snapshotByKey.get(option.key);
                  return {
                    key: option.key,
                    label: option.label,
                    disabled: !snapshot,
                    title: snapshot
                      ? `实际交易日 ${snapshot.date}`
                      : "历史窗口内无中美完整共同交易日",
                  };
                })}
                selected={selectedRefs}
                onToggle={handleToggleRef}
              />
              <MultiToggle<CurveCountry>
                label="国家"
                options={CURVE_COUNTRIES.map((country) => ({
                  key: country.key,
                  label: country.label,
                  dotColor:
                    country.key === "cn"
                      ? paletteColor(theme, 0)
                      : paletteColor(theme, 1),
                }))}
                selected={selectedCountries}
                onToggle={handleToggleCountry}
              />
            </div>

            {termOption ? (
              <ChartFrame
                option={termOption}
                label="中美国债期限结构曲线，可对比当前、1个月前与1年前"
              />
            ) : (
              <EmptyChart
                message={
                  data.curves.note ??
                  "当前无中美 8 个期限齐全的共同交易日曲线（需双侧来源已授权且当日数据完整）。"
                }
              />
            )}
          </SectionCard>

          <SectionCard
            id="macro-slope"
            title="期限利差曲线"
            description="10Y−2Y 利差（bp）：中国与美国。原始利差为百分点，乘以 100 换算为 bp。"
            stats={
              <>
                <LatestInline data={data} code="cn_10y_2y_spread" label="中国 10Y−2Y" />
                <LatestInline data={data} code="us_10y_2y_spread" label="美国 10Y−2Y" />
              </>
            }
            footer="利差仅描述曲线形态；3M / 1Y 使用日频，3Y 使用每周最后一个实际观测点，不做填补。"
          >
            {historyOptions.slope ? (
              <ChartFrame
                option={historyOptions.slope}
                label="中国与美国 10Y−2Y 期限利差历史曲线，单位 bp"
              />
            ) : (
              <EmptyChart message="当前授权范围或所选区间内暂无期限利差观测。" />
            )}
          </SectionCard>

          <SectionCard
            id="macro-cross"
            title="中美 10Y 收益率与利差"
            description="10Y 国债收益率（左，%）与中美 10Y 利差（右，bp）。主权指标仅作描述性比较。"
            stats={
              <>
                <LatestInline data={data} code="cn_10y_yield" label="中国 10Y" />
                <LatestInline data={data} code="us_10y_yield" label="美国 10Y" />
                <LatestInline data={data} code="cn_us_10y_spread" label="中美利差" />
              </>
            }
            footer="利差 = 中国 10Y − 美国 10Y，原始 pp ×100 = bp。提示标注各序列截至光标日的实际观测日期；不构成预测。"
          >
            {historyOptions.cross ? (
              <ChartFrame
                option={historyOptions.cross}
                label="中国与美国 10Y 国债收益率及中美利差历史曲线"
              />
            ) : (
              <EmptyChart message="当前授权范围或所选区间内暂无中美 10Y 观测。" />
            )}
          </SectionCard>

          <SectionCard
            id="macro-real"
            title="美国实际利率与盈亏平衡通胀"
            description="10Y 名义收益率、10Y TIPS 实际收益率（左，%）与 10Y 盈亏平衡通胀（右，bp）。"
            stats={
              <>
                <LatestInline data={data} code="us_10y_real_yield" label="美国 10Y 实际" />
                <LatestInline data={data} code="us_10y_breakeven" label="盈亏平衡" />
              </>
            }
            footer="盈亏平衡通胀 = 同日 10Y 名义 − 10Y 实际，原始 pp ×100 = bp；为描述性推导，不代表通胀预测。"
          >
            {historyOptions.real ? (
              <ChartFrame
                option={historyOptions.real}
                label="美国 10Y 名义、实际收益率与盈亏平衡通胀历史曲线"
              />
            ) : (
              <EmptyChart message="当前授权范围或所选区间内暂无美国实际利率/盈亏平衡观测。" />
            )}
          </SectionCard>

          <SectionCard
            id="macro-credit"
            title="信用风险溢价"
            description="中国 AAA 3Y 信用利差（左，bp，日频）与 GZ 利差、EBP（右，%，月频）。"
            stats={
              <>
                <LatestInline data={data} code="cn_aaa_3y_spread_bp" label="AAA 3Y" />
                <LatestInline data={data} code="gz_spread" label="GZ" />
                <LatestInline data={data} code="ebp" label="EBP" />
              </>
            }
            footer="中国 AAA 3Y 已为 bp，不再乘 100；GZ/EBP 为月频 %，统计期日期不代表发布日。混合频率曲线不做前向填充，提示显示各序列最近实际观测日期。"
          >
            {historyOptions.credit ? (
              <ChartFrame
                option={historyOptions.credit}
                label="中国 AAA 3Y 信用利差与 GZ、EBP 月频信用风险指标历史曲线"
              />
            ) : (
              <EmptyChart message="当前授权范围或所选区间内暂无信用风险观测。" />
            )}
          </SectionCard>

          <SectionCard
            id="macro-liquidity"
            title="美元流动性与 SOFR"
            description="WALCL、WDTGAL、WRBWFRBL（左，百万美元，周频）与 SOFR（右，%，日频）。"
            stats={
              <>
                <LatestInline data={data} code="walcl" label="WALCL" />
                <LatestInline data={data} code="sofr" label="SOFR" />
              </>
            }
            footer="WALCL/WDTGAL/WRBWFRBL 为周频（周三统计期，单位百万美元），统计期日期不代表发布日；SOFR 为日频 %。提示标注各自最近实际观测日期，不做前向填充。"
          >
            {historyOptions.liquidity ? (
              <ChartFrame
                option={historyOptions.liquidity}
                label="美联储资产负债表、准备金与 SOFR 历史曲线，双轴显示"
              />
            ) : (
              <EmptyChart message="当前授权范围或所选区间内暂无流动性观测。" />
            )}
          </SectionCard>

          <SectionCard
            id="macro-method"
            title="口径、授权与日期说明"
            description="公开只读模型；所有序列均经来源授权与单位校验。"
          >
            <ul className="list-disc space-y-1.5 pl-5 text-xs leading-relaxed text-muted-foreground sm:text-sm">
              <li>
                权限：仅展示 bp_source_policy(dataset=&apos;macro_rates&apos;) 中
                allow_web = true 且 reviewed_at 非空的来源；派生利差同时校验 derived
                及其全部原始依赖来源（如中美 10Y 利差需 cn 与 treasury）。
                未授权、单位不符或缺失序列不展示、不补值。
              </li>
              <li>
                日期：trade_date 是交易日或统计期日期；周频为周三、月频为月末统计期，
                不代表发布日。published_at 仅在源明确提供时存在；obs 采集时间不冒充发布时间。
              </li>
              <li>
                单位：收益率与 SOFR 为 %；期限利差、中美利差、盈亏平衡通胀为 pp ×100 = bp；
                中国 AAA 3Y 信用利差已是 bp；GZ/EBP 为 %；流动性为百万美元。
              </li>
              <li>
                同步：混合频率图不做前向填充，曲线只连接原始观测点；提示展示各序列截至光标日的最近一次原始观测并标注实际日期。
              </li>
              <li>
                性质：仅描述性统计，不构成预测或投资建议。历史区间切换只改变展示窗口，不改变原始频率。
              </li>
            </ul>
          </SectionCard>
        </div>
      </div>
    </div>
  );
}
