"use client";

import { useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { Activity, TrendingUp } from "lucide-react";
import { useTheme } from "next-themes";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { EmptyState } from "@/components/ui/empty-state";
import { InlineErrorState } from "@/components/ui/error-state";
import { EChart } from "@/components/EChart";
import { DashboardToc, type TocItem } from "@/components/DashboardToc";
import { getChartTheme, withAlpha } from "@/lib/chart-theme";
import { correlationBtcLineColor } from "@/lib/crypto-series-colors";
import { fmtCryptoAsOf } from "@/lib/crypto-format";
import { cn } from "@/lib/utils";

import type {
  CryptoCorrelationResponse as CorrelationResponse,
  CryptoPairData as PairData,
} from "@/lib/api";

// ---------------------------------------------------------------------------
// Constants & types
// ---------------------------------------------------------------------------

const WINDOWS = [
  { value: "3M", label: "3 个月" },
  { value: "6M", label: "6 个月" },
  { value: "9M", label: "9 个月" },
  { value: "12M", label: "12 个月" },
] as const;

const METHODS = [
  { value: "pearson", label: "Pearson" },
  { value: "spearman", label: "Spearman" },
  { value: "kendall", label: "Kendall τ" },
  { value: "hoeffding", label: "Hoeffding D" },
] as const;

const LAG_OPTIONS = WINDOWS;

const METHOD_META: Record<
  string,
  { label: string; symbol: string; axisName: string; fixedRange: boolean }
> = {
  pearson: {
    label: "Pearson",
    symbol: "R",
    axisName: "Pearson R",
    fixedRange: true,
  },
  spearman: {
    label: "Spearman",
    symbol: "ρ",
    axisName: "Spearman ρ",
    fixedRange: true,
  },
  kendall: {
    label: "Kendall τ",
    symbol: "τ",
    axisName: "Kendall τ",
    fixedRange: true,
  },
  hoeffding: {
    label: "Hoeffding D",
    symbol: "D",
    axisName: "Hoeffding D",
    fixedRange: false,
  },
};

const DEFAULT_VISIBLE_PAIRS = new Set(["comex_gold", "nasdaq"]);
const BTC_SERIES_NAME = "BTC (USD)";

type TooltipParam = {
  axisValue?: unknown;
  seriesName?: unknown;
  value?: unknown;
  color?: unknown;
};

type RollingPair = {
  key: string;
  label: string;
  data: Array<number | null>;
};

type ChartWindow = {
  dates: string[];
  pairs: RollingPair[];
  btcPrices: Array<number | null> | null;
  startDate: string;
  endDate: string;
  days: number;
};

type LagSample = {
  dates: string[];
  btc: Array<number | null>;
  dxy: Array<number | null>;
  startDate: string;
  endDate: string;
  count: number;
};

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function sanitizeSeries(
  values: readonly (number | null | undefined)[],
): Array<number | null> {
  return values.map((value) => (isFiniteNumber(value) ? value : null));
}

function alignCorrelation(
  pair: PairData,
  dateCount: number,
): Array<number | null> | null {
  const raw = pair.correlation;
  if (!Array.isArray(raw) || raw.length !== dateCount) return null;
  return raw.map((value) => (isFiniteNumber(value) ? value : null));
}

function formatLevel(
  value: number | null | undefined,
  digits: number,
): string {
  if (!isFiniteNumber(value)) return "—";
  return value.toLocaleString("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function formatStat(value: number | null | undefined): string {
  if (!isFiniteNumber(value)) return "—";
  const safe = Math.abs(value) < 0.0005 ? 0 : value;
  return safe.toLocaleString("en-US", {
    minimumFractionDigits: 3,
    maximumFractionDigits: 3,
  });
}

function formatBtc(value: number | null | undefined): string {
  if (!isFiniteNumber(value)) return "—";
  return value.toLocaleString("en-US", {
    maximumFractionDigits: value >= 1000 ? 0 : 2,
  });
}

function formatBtcAxis(value: number): string {
  if (!Number.isFinite(value)) return "";
  if (Math.abs(value) >= 1000) {
    return `${(value / 1000).toFixed(value >= 10000 ? 0 : 1)}k`;
  }
  return value.toFixed(0);
}

function toTooltipParams(params: unknown): TooltipParam[] {
  return Array.isArray(params) ? (params as TooltipParam[]) : [];
}

function tooltipNumericValue(value: unknown): number | null {
  if (isFiniteNumber(value)) return value;
  if (typeof value === "string" && value.trim() !== "") {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  }
  if (Array.isArray(value) && value.length > 0) {
    return tooltipNumericValue(value[value.length - 1]);
  }
  if (value && typeof value === "object" && "value" in value) {
    return tooltipNumericValue((value as { value?: unknown }).value);
  }
  return null;
}

function tooltipMarker(color: unknown): string {
  const safeColor = typeof color === "string" ? color : "currentColor";
  return `<span style="display:inline-block;width:8px;height:8px;border-radius:9999px;background:${safeColor};margin-right:6px"></span>`;
}

function usePrefersReducedMotion(): boolean {
  const [reduced, setReduced] = useState(false);

  useEffect(() => {
    const query = window.matchMedia("(prefers-reduced-motion: reduce)");
    const update = () => setReduced(query.matches);
    update();
    query.addEventListener("change", update);
    return () => query.removeEventListener("change", update);
  }, []);

  return reduced;
}

// ---------------------------------------------------------------------------
// TOC wrapper: DashboardToc 在异步区块流式挂载后需要重新观察 DOM
// ---------------------------------------------------------------------------

export function CryptoToc({ items }: { items: TocItem[] }) {
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let frame = 0;
    let signature = items
      .map((item) => (document.getElementById(item.id) ? "1" : "0"))
      .join("");

    const check = () => {
      frame = 0;
      const next = items
        .map((item) => (document.getElementById(item.id) ? "1" : "0"))
        .join("");
      if (next !== signature) {
        signature = next;
        setVersion((current) => current + 1);
      }
    };

    const observer = new MutationObserver(() => {
      if (frame !== 0) return;
      frame = window.requestAnimationFrame(check);
    });

    observer.observe(document.body, { childList: true, subtree: true });
    return () => {
      observer.disconnect();
      if (frame !== 0) window.cancelAnimationFrame(frame);
    };
  }, [items]);

  return <DashboardToc key={version} items={items} />;
}

// ---------------------------------------------------------------------------
// Unavailable state
// ---------------------------------------------------------------------------

function CorrelationBoardUnavailable() {
  const router = useRouter();

  return (
    <div className="space-y-6">
      <Card
        id="corr-rolling"
        className="scroll-mt-24 border-border/50 bg-card/40"
      >
        <CardContent className="p-5 sm:p-6">
          <InlineErrorState
            title="相关性数据暂不可用"
            message="预计算相关性数据读取失败。可以重试；若持续失败，说明预计算表正在重算。"
            onRetry={() => router.refresh()}
          />
        </CardContent>
      </Card>
      <Card
        id="dxy-leadlag"
        className="scroll-mt-24 border-border/50 bg-card/40"
      >
        <CardContent className="p-5 text-xs leading-5 text-muted-foreground sm:p-6">
          DXY 事后位移对照图暂不可用：等待预计算相关性数据恢复后刷新页面。
        </CardContent>
      </Card>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Content
// ---------------------------------------------------------------------------

export function CorrelationBoard({ data }: { data: CorrelationResponse | null }) {
  if (!data) return <CorrelationBoardUnavailable />;
  return <CorrelationBoardContent data={data} />;
}

function CorrelationBoardContent({ data }: { data: CorrelationResponse }) {
  const { resolvedTheme } = useTheme();
  const isDark = resolvedTheme === "dark";
  const theme = useMemo(() => getChartTheme(isDark), [isDark]);
  const reducedMotion = usePrefersReducedMotion();

  const [windowMonths, setWindowMonths] = useState("3M");
  const [corrMethod, setCorrMethod] = useState("pearson");
  const [lagHorizon, setLagHorizon] = useState("3M");
  const [visiblePairs, setVisiblePairs] = useState<Set<string>>(
    () => new Set(DEFAULT_VISIBLE_PAIRS),
  );

  // SSR 注入: page.tsx 经 getCachedCryptoCorrelation() 预取后传入;
  // 请求路径只读预计算表, 无客户端全量 fetch。
  const meta = data.meta;
  const snap = data.snapshot;
  const dates = useMemo(() => data.dates ?? [], [data.dates]);
  const dateCount = dates.length;
  const lastDateIndex = dateCount - 1;
  const lastDate = lastDateIndex >= 0 ? dates[lastDateIndex] ?? null : null;

  const { et: asOfEt, cn: asOfCn } = fmtCryptoAsOf(meta);
  const methodMeta = METHOD_META[corrMethod] ?? METHOD_META.pearson;
  const windowLabel =
    WINDOWS.find((item) => item.value === windowMonths)?.label ?? windowMonths;
  const lagLabel =
    LAG_OPTIONS.find((item) => item.value === lagHorizon)?.label ?? lagHorizon;
  const windowDays = meta?.window_sizes?.[windowMonths];
  const lagDays = meta?.window_sizes?.[lagHorizon];

  const corrColors = useMemo<Record<string, string>>(
    () => ({
      comex_gold: theme.crypto.gold,
      au0_gold: theme.crypto.btc,
      sp500: theme.crypto.sp500,
      nasdaq: theme.crypto.nasdaq,
    }),
    [theme],
  );

  const currentRolling =
    data.rolling?.[windowMonths]?.[corrMethod] ?? null;
  const shiftedPrices = data.lagged_shifted?.[lagHorizon] ?? null;

  const rollingEntries = useMemo(
    () => (currentRolling ? Object.entries(currentRolling) : []),
    [currentRolling],
  );

  const btcPrices = useMemo<Array<number | null> | null>(() => {
    const raw = data.btc_prices;
    if (!Array.isArray(raw) || raw.length !== dates.length) return null;
    return sanitizeSeries(raw);
  }, [data.btc_prices, dates.length]);

  const latestValues = useMemo<Record<string, number | null>>(() => {
    const out: Record<string, number | null> = {};
    if (!currentRolling || lastDateIndex < 0) return out;
    for (const [key, pair] of Object.entries(currentRolling)) {
      const aligned = alignCorrelation(pair, dateCount);
      out[key] = aligned ? aligned[lastDateIndex] ?? null : null;
    }
    return out;
  }, [currentRolling, dateCount, lastDateIndex]);

  const corrTable = useMemo(() => {
    const rows = new Map<
      string,
      { label: string; values: Array<number | null> }
    >();

    for (const win of WINDOWS) {
      const byMethod = data.rolling?.[win.value]?.[corrMethod] ?? {};
      const windowIndex = WINDOWS.findIndex((item) => item.value === win.value);
      for (const [key, pair] of Object.entries(byMethod)) {
        const entry =
          rows.get(key) ??
          {
            label: pair.label,
            values: WINDOWS.map<number | null>(() => null),
          };
        const aligned = alignCorrelation(pair, dateCount);
        if (windowIndex >= 0) {
          entry.values[windowIndex] =
            aligned && lastDateIndex >= 0 ? aligned[lastDateIndex] ?? null : null;
        }
        rows.set(key, entry);
      }
    }

    return [...rows.entries()]
      .map(([key, entry]) => ({ key, ...entry }))
      .sort((a, b) => a.label.localeCompare(b.label, "zh-CN"));
  }, [data.rolling, corrMethod, dateCount, lastDateIndex]);

  const chartWindow = useMemo<ChartWindow | null>(() => {
    if (!currentRolling || dateCount === 0) return null;

    const pairs: RollingPair[] = [];
    for (const [key, pair] of Object.entries(currentRolling)) {
      if (!visiblePairs.has(key)) continue;
      const aligned = alignCorrelation(pair, dateCount);
      if (!aligned || !aligned.some((value) => value != null)) continue;
      pairs.push({ key, label: pair.label, data: aligned });
    }
    if (pairs.length === 0) return null;

    const hasAny = new Array<boolean>(dateCount).fill(false);
    for (const item of pairs) {
      for (let index = 0; index < dateCount; index += 1) {
        if (item.data[index] != null) hasAny[index] = true;
      }
    }

    let start = -1;
    let end = -1;
    let days = 0;
    for (let index = 0; index < dateCount; index += 1) {
      if (!hasAny[index]) continue;
      if (start < 0) start = index;
      end = index;
      days += 1;
    }
    if (start < 0 || end < start) return null;

    return {
      dates: dates.slice(start, end + 1),
      pairs: pairs.map((item) => ({
        ...item,
        data: item.data.slice(start, end + 1),
      })),
      btcPrices: btcPrices ? btcPrices.slice(start, end + 1) : null,
      startDate: dates[start] ?? "",
      endDate: dates[end] ?? "",
      days,
    };
  }, [currentRolling, visiblePairs, dateCount, dates, btcPrices]);

  const lagSample = useMemo<LagSample | null>(() => {
    if (!shiftedPrices) return null;
    const rawDates = shiftedPrices.dates ?? [];
    const rawBtc = shiftedPrices.btc ?? [];
    const rawDxy = shiftedPrices.dxy ?? [];
    const length = Math.min(rawDates.length, rawBtc.length, rawDxy.length);
    if (length <= 0) return null;

    const alignedDates = rawDates.slice(0, length);
    const alignedBtc = sanitizeSeries(rawBtc.slice(0, length));
    const alignedDxy = sanitizeSeries(rawDxy.slice(0, length));

    let start = -1;
    let end = -1;
    let count = 0;
    for (let index = 0; index < length; index += 1) {
      if (alignedBtc[index] == null || alignedDxy[index] == null) continue;
      if (start < 0) start = index;
      end = index;
      count += 1;
    }
    if (start < 0 || end < start) return null;

    return {
      dates: alignedDates.slice(start, end + 1),
      btc: alignedBtc.slice(start, end + 1),
      dxy: alignedDxy.slice(start, end + 1),
      startDate: alignedDates[start] ?? "",
      endDate: alignedDates[end] ?? "",
      count,
    };
  }, [shiftedPrices]);

  const visibleSignature = useMemo(
    () => Array.from(visiblePairs).sort().join(","),
    [visiblePairs],
  );

  const hasRollingBtc =
    chartWindow?.btcPrices?.some((value) => value != null) ?? false;
  const hasProfileBtc =
    chartWindow?.btcPrices?.some((value) => value != null) ?? false;

  const snapshotItems = useMemo(() => {
    return [
      {
        label: "BTC / USD",
        unit: "USD",
        value: snap?.btc ?? null,
        formatted: formatBtc(snap?.btc),
        note: "现货",
      },
      {
        label: "美元指数",
        unit: "点",
        value: snap?.dxy ?? null,
        formatted: formatLevel(snap?.dxy, 2),
        note: "DXY",
      },
      {
        label: "COMEX 黄金",
        unit: "USD/盎司",
        value: snap?.comex_gold ?? null,
        formatted: formatLevel(snap?.comex_gold, 2),
        note: "期货",
      },
      {
        label: "沪金 AU0",
        unit: "CNY/克",
        value: snap?.au0_gold ?? null,
        formatted: formatLevel(snap?.au0_gold, 2),
        note: "连续合约",
      },
    ];
  }, [snap]);

  const togglePair = (key: string) => {
    setVisiblePairs((prev) => {
      const next = new Set(prev);
      if (next.has(key)) {
        if (next.size <= 1) return prev;
        next.delete(key);
      } else {
        next.add(key);
      }
      return next;
    });
  };

  // --- Theme colors for charts ---
  const cardBg = theme.tooltipBg;
  const fg = theme.text;
  const textCol = theme.subtext;
  const axisLineCol = theme.axisLine;
  const splitLineCol = theme.splitLine;
  // BTC 价格线专用色（palette[6] 玫红）：与 sp500 的 crypto.sp500（浅蓝）及 nasdaq/黄金/比特币金等资产色均不同。
  const btcLineColor = correlationBtcLineColor(theme);

  // --- Chart 1: 滚动相关性 + BTC 价格 (双 Y 轴) ---
  const chart1Option = useMemo<Record<string, unknown>>(() => {
    if (!chartWindow) return {};

    const series: Array<Record<string, unknown>> = [];
    for (const item of chartWindow.pairs) {
      const color = corrColors[item.key] ?? theme.subtext;
      series.push({
        name: item.label,
        type: "line",
        yAxisIndex: 0,
        symbol: "none",
        smooth: false,
        connectNulls: false,
        lineStyle: { width: 1.8, color },
        itemStyle: { color },
        emphasis: { focus: "series" },
        data: item.data,
      });
    }

    const hasBtc =
      chartWindow.btcPrices?.some((value) => value != null) ?? false;
    if (hasBtc && chartWindow.btcPrices) {
      series.push({
        name: BTC_SERIES_NAME,
        type: "line",
        yAxisIndex: 1,
        symbol: "none",
        smooth: false,
        connectNulls: false,
        lineStyle: { width: 1.5, color: btcLineColor },
        itemStyle: { color: btcLineColor },
        areaStyle: {
          color: {
            type: "linear",
            x: 0,
            y: 0,
            x2: 0,
            y2: 1,
            colorStops: [
              { offset: 0, color: withAlpha(btcLineColor, 0.1) },
              { offset: 1, color: withAlpha(btcLineColor, 0) },
            ],
          },
        },
        data: chartWindow.btcPrices,
      });
    }

    const yAxis: Array<Record<string, unknown>> = [
      {
        type: "value",
        name: methodMeta.axisName,
        nameGap: 12,
        nameTextStyle: {
          color: textCol,
          fontSize: 10,
          align: "left",
          padding: [0, 0, 0, 0],
        },
        ...(methodMeta.fixedRange ? { min: -1, max: 1 } : { scale: true }),
        axisLine: { show: true, lineStyle: { color: axisLineCol } },
        axisLabel: {
          color: textCol,
          fontSize: 10,
          formatter: (value: number) => value.toFixed(1),
        },
        splitLine: { lineStyle: { color: splitLineCol, type: "dashed" } },
      },
    ];
    if (hasBtc) {
      yAxis.push({
        type: "value",
        name: "BTC (USD)",
        nameGap: 12,
        nameTextStyle: {
          color: textCol,
          fontSize: 10,
          align: "right",
          padding: [0, 0, 0, 0],
        },
        scale: true,
        axisLine: { show: true, lineStyle: { color: axisLineCol } },
        axisLabel: {
          color: textCol,
          fontSize: 10,
          formatter: (value: number) => formatBtcAxis(value),
        },
        splitLine: { show: false },
      });
    }

    return {
      animation: !reducedMotion,
      backgroundColor: "transparent",
      tooltip: {
        trigger: "axis",
        confine: true,
        backgroundColor: cardBg,
        borderColor: theme.tooltipBorder,
        textStyle: { color: fg, fontSize: 12 },
        axisPointer: {
          type: "line",
          lineStyle: { color: axisLineCol, width: 1, type: "dashed" },
        },
        formatter: (params: unknown) => {
          const items = toTooltipParams(params);
          const date =
            typeof items[0]?.axisValue === "string" ? items[0].axisValue : "";
          let html = `<div style="font-size:11px;color:${textCol};margin-bottom:4px">${date}</div>`;
          for (const item of items) {
            const value = tooltipNumericValue(item.value);
            if (value == null) continue;
            const name =
              typeof item.seriesName === "string" ? item.seriesName : "";
            const isBtc = name.startsWith("BTC");
            const formatted = isBtc
              ? `${formatBtc(value)} USD`
              : `${methodMeta.symbol} = ${formatStat(value)}`;
            html += `<div style="margin:2px 0;color:${fg}">${tooltipMarker(item.color)}${name}: <b>${formatted}</b></div>`;
          }
          return html;
        },
      },
      grid: {
        left: 16,
        right: 16,
        top: 44,
        bottom: 60,
        containLabel: true,
      },
      xAxis: {
        type: "category",
        boundaryGap: false,
        data: chartWindow.dates,
        axisLine: { lineStyle: { color: axisLineCol } },
        axisTick: { show: false },
        axisLabel: {
          color: textCol,
          fontSize: 10,
          hideOverlap: true,
          formatter: (value: string) =>
            typeof value === "string" ? value.slice(5) : value,
        },
        splitLine: { show: false },
      },
      yAxis,
      series,
      dataZoom: [
        {
          type: "slider",
          bottom: 4,
          height: 22,
          start: 0,
          end: 100,
          borderColor: axisLineCol,
          backgroundColor: "transparent",
          fillerColor: withAlpha(theme.palette[0], 0.08),
          handleStyle: {
            color: theme.palette[0],
            borderColor: theme.palette[0],
          },
          textStyle: { color: textCol, fontSize: 10 },
        },
      ],
    };
  }, [
    chartWindow,
    corrColors,
    methodMeta,
    reducedMotion,
    theme,
    cardBg,
    fg,
    textCol,
    axisLineCol,
    splitLineCol,
    btcLineColor,
  ]);

  // --- Chart 2: BTC(t) vs DXY(t+lag) 事后位移对照 (双 Y 轴, 自适应刻度) ---
  const chart2Option = useMemo<Record<string, unknown>>(() => {
    if (!lagSample || lagSample.count < 2) return {};

    const btcColor = btcLineColor;
    const dxyColor = theme.crypto.dxy;
    const dxyName = `DXY (t+${lagHorizon})`;

    return {
      animation: !reducedMotion,
      backgroundColor: "transparent",
      tooltip: {
        trigger: "axis",
        confine: true,
        backgroundColor: cardBg,
        borderColor: theme.tooltipBorder,
        textStyle: { color: fg, fontSize: 12 },
        axisPointer: {
          type: "line",
          lineStyle: { color: axisLineCol, width: 1, type: "dashed" },
        },
        formatter: (params: unknown) => {
          const items = toTooltipParams(params);
          const date =
            typeof items[0]?.axisValue === "string" ? items[0].axisValue : "";
          let html = `<div style="font-size:11px;color:${textCol};margin-bottom:4px">${date}</div>`;
          for (const item of items) {
            const value = tooltipNumericValue(item.value);
            if (value == null) continue;
            const name =
              typeof item.seriesName === "string" ? item.seriesName : "";
            const isBtc = name.startsWith("BTC");
            const formatted = isBtc
              ? `${formatBtc(value)} USD`
              : `${formatLevel(value, 2)} 点`;
            html += `<div style="margin:2px 0;color:${fg}">${tooltipMarker(item.color)}${name}: <b>${formatted}</b></div>`;
          }
          return html;
        },
      },
      grid: {
        left: 16,
        right: 16,
        top: 44,
        bottom: 54,
        containLabel: true,
      },
      xAxis: {
        type: "category",
        boundaryGap: false,
        data: lagSample.dates,
        axisLine: { lineStyle: { color: axisLineCol } },
        axisTick: { show: false },
        axisLabel: {
          color: textCol,
          fontSize: 10,
          hideOverlap: true,
          formatter: (value: string) =>
            typeof value === "string" ? value.slice(5) : value,
        },
        splitLine: { show: false },
      },
      yAxis: [
        {
          type: "value",
          name: "BTC (USD)",
          nameGap: 12,
          nameTextStyle: {
            color: textCol,
            fontSize: 10,
            align: "left",
          },
          scale: true,
          axisLine: { show: true, lineStyle: { color: axisLineCol } },
          axisLabel: {
            color: textCol,
            fontSize: 10,
            formatter: (value: number) => formatBtcAxis(value),
          },
          splitLine: { lineStyle: { color: splitLineCol, type: "dashed" } },
        },
        {
          type: "value",
          name: "DXY (点)",
          nameGap: 12,
          nameTextStyle: {
            color: textCol,
            fontSize: 10,
            align: "right",
          },
          scale: true,
          axisLine: { show: true, lineStyle: { color: axisLineCol } },
          axisLabel: {
            color: textCol,
            fontSize: 10,
            formatter: (value: number) => value.toFixed(1),
          },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: BTC_SERIES_NAME,
          type: "line",
          yAxisIndex: 0,
          symbol: "none",
          smooth: false,
          connectNulls: false,
          lineStyle: { width: 2, color: btcColor },
          itemStyle: { color: btcColor },
          areaStyle: {
            color: {
              type: "linear",
              x: 0,
              y: 0,
              x2: 0,
              y2: 1,
              colorStops: [
                { offset: 0, color: withAlpha(btcColor, 0.1) },
                { offset: 1, color: withAlpha(btcColor, 0) },
              ],
            },
          },
          data: lagSample.btc,
        },
        {
          name: dxyName,
          type: "line",
          yAxisIndex: 1,
          symbol: "none",
          smooth: false,
          connectNulls: false,
          lineStyle: { width: 2, color: dxyColor },
          itemStyle: { color: dxyColor },
          data: lagSample.dxy,
        },
      ],
      dataZoom: [
        {
          type: "slider",
          bottom: 4,
          height: 22,
          start: 0,
          end: 100,
          borderColor: axisLineCol,
          backgroundColor: "transparent",
          fillerColor: withAlpha(btcColor, 0.08),
          handleStyle: { color: btcColor, borderColor: btcColor },
          textStyle: { color: textCol, fontSize: 10 },
        },
      ],
    };
  }, [
    lagSample,
    lagHorizon,
    reducedMotion,
    theme,
    cardBg,
    fg,
    textCol,
    axisLineCol,
    splitLineCol,
    btcLineColor,
  ]);

  return (
    <div className="space-y-6">
      {/* 工具条：数据截至 + 滚动窗口 / 方法切换 */}
      <div className="flex flex-col gap-4 rounded-xl border border-border/60 bg-card/40 px-4 py-3 lg:flex-row lg:items-center lg:justify-between">
        <div className="flex flex-wrap items-center gap-2">
          {asOfEt && asOfCn && (
            <Badge
              variant="outline"
              className="whitespace-normal text-xs font-normal text-muted-foreground"
            >
              数据截至：{asOfEt} / {asOfCn}
            </Badge>
          )}
          {meta?.is_synced === false && meta?.effective_td && (
            <Badge
              variant="outline"
              className="border-warning/40 bg-warning/10 text-xs font-normal text-warning"
            >
              数据待齐 · 展示至 {meta.effective_td}
            </Badge>
          )}
        </div>

        <div className="flex flex-col gap-4 xl:flex-row xl:flex-wrap xl:items-center xl:gap-5">
          <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
            <span className="whitespace-nowrap text-xs text-muted-foreground">
              滚动窗口
            </span>
            <Tabs value={windowMonths} onValueChange={setWindowMonths}>
              <TabsList className="h-auto min-h-12 w-full flex-wrap justify-start gap-1 p-1 sm:min-h-9 sm:w-auto">
                {WINDOWS.map((item) => (
                  <TabsTrigger
                    key={item.value}
                    value={item.value}
                    className="min-h-11 flex-1 whitespace-nowrap px-2.5 text-xs sm:min-h-7 sm:flex-none sm:px-3"
                  >
                    {item.label}
                  </TabsTrigger>
                ))}
              </TabsList>
            </Tabs>
          </div>

          <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
            <span className="whitespace-nowrap text-xs text-muted-foreground">
              相关方法
            </span>
            <Tabs value={corrMethod} onValueChange={setCorrMethod}>
              <TabsList className="h-auto min-h-12 w-full flex-wrap justify-start gap-1 p-1 sm:min-h-9 sm:w-auto">
                {METHODS.map((item) => (
                  <TabsTrigger
                    key={item.value}
                    value={item.value}
                    className="min-h-11 flex-1 whitespace-nowrap px-2.5 text-xs sm:min-h-7 sm:flex-none sm:px-3"
                  >
                    {item.label}
                  </TabsTrigger>
                ))}
              </TabsList>
            </Tabs>
          </div>
        </div>
      </div>

      {/* 市场快照：4 项，单位明确；缺失显示 —，不伪造 0 */}
      <section
        aria-label="市场快照"
        className="grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-4"
      >
        {snapshotItems.map((item) => (
          <Card
            key={item.label}
            className={cn(
              "border-border/50 bg-card/50",
              item.value == null && "opacity-70",
            )}
          >
            <CardContent className="p-4">
              <div className="flex items-start justify-between gap-2">
                <div className="text-xs font-medium text-muted-foreground">
                  {item.label}
                </div>
                <span className="text-[10px] uppercase tracking-wide text-muted-foreground/80">
                  {item.unit}
                </span>
              </div>
              <div className="mt-2 text-xl font-semibold tracking-tight tabular-nums sm:text-2xl">
                {item.value == null ? (
                  <span className="text-muted-foreground">—</span>
                ) : (
                  item.formatted
                )}
              </div>
              <div className="mt-1 text-[11px] text-muted-foreground">
                {item.note}
              </div>
            </CardContent>
          </Card>
        ))}
      </section>

      {/* 最新滚动相关快照 */}
      {currentRolling && rollingEntries.length > 0 ? (
        <section
          aria-label="最新滚动相关系数"
          className="grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-4"
        >
          {rollingEntries.map(([key, pair]) => {
            const value = latestValues[key] ?? null;
            const color = corrColors[key] ?? theme.subtext;
            return (
              <Card
                key={key}
                className="border-border/50 bg-card/50 transition-colors hover:bg-card/70 motion-reduce:transition-none"
              >
                <CardContent className="p-4">
                  <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
                    <span
                      className="h-2 w-2 shrink-0 rounded-full"
                      style={{ backgroundColor: color }}
                      aria-hidden="true"
                    />
                    <span className="truncate">BTC vs {pair.label}</span>
                  </div>
                  <div className="mt-2 flex items-baseline gap-1.5">
                    <span className="text-sm font-medium text-muted-foreground">
                      {methodMeta.symbol}
                    </span>
                    <span
                      className={cn(
                        "text-2xl font-semibold tracking-tight tabular-nums",
                        value == null && "text-muted-foreground",
                      )}
                    >
                      {formatStat(value)}
                    </span>
                  </div>
                  <div className="mt-1 text-[11px] text-muted-foreground">
                    {windowLabel} · {methodMeta.label}
                    {value == null ? " · 最新交易日无有效值" : ""}
                  </div>
                </CardContent>
              </Card>
            );
          })}
        </section>
      ) : (
        <EmptyState
          compact
          title="暂无滚动相关系数"
          description="当前滚动窗口或方法下没有可用数据。"
        />
      )}

      {/* Chart 1: 滚动相关性 */}
      <Card
        id="corr-rolling"
        className="scroll-mt-24 overflow-hidden border-border/50 bg-card/30 backdrop-blur-sm"
      >
        <CardHeader className="border-b border-border/40 pb-4">
          <div className="flex items-start gap-2">
            <TrendingUp
              className="mt-0.5 h-5 w-5 shrink-0 text-sky-600 dark:text-sky-400"
              aria-hidden="true"
            />
            <div className="min-w-0">
              <CardTitle className="text-base sm:text-lg">
                BTC 滚动相关性 — {windowLabel}窗口 · {methodMeta.label}
              </CardTitle>
              <p className="mt-1 text-xs leading-5 text-muted-foreground">
                同日对数收益率 · 按 NYSE 交易日（标普500 交易日历）对齐 ·{" "}
                {typeof windowDays === "number"
                  ? `约 ${windowDays} 个 NYSE 交易日滚动窗口`
                  : `${windowLabel}滚动窗口`}
              </p>
            </div>
          </div>
        </CardHeader>
        <CardContent className="pt-4">
          {currentRolling ? (
            <div className="space-y-4">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs text-muted-foreground">资产线</span>
                {rollingEntries.map(([key, pair]) => {
                  const pressed = visiblePairs.has(key);
                  const color = corrColors[key] ?? theme.subtext;
                  return (
                    <button
                      key={key}
                      type="button"
                      aria-pressed={pressed}
                      onClick={() => togglePair(key)}
                      title={pressed ? `隐藏 ${pair.label}` : `显示 ${pair.label}`}
                      className={cn(
                        "inline-flex min-h-10 items-center gap-1.5 rounded-full border px-3 text-xs transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500/40 motion-reduce:transition-none sm:min-h-8",
                        pressed
                          ? "border-border bg-background text-foreground shadow-sm"
                          : "border-border/50 bg-transparent text-muted-foreground hover:text-foreground",
                      )}
                    >
                      <span
                        className="h-2 w-2 shrink-0 rounded-full"
                        style={{ backgroundColor: color }}
                        aria-hidden="true"
                      />
                      {pair.label}
                    </button>
                  );
                })}
                {hasProfileBtc && (
                  <span className="inline-flex min-h-10 items-center gap-1.5 px-1 text-xs text-muted-foreground sm:min-h-8">
                    <span
                      className="h-2 w-2 rounded-full"
                      style={{ backgroundColor: btcLineColor }}
                      aria-hidden="true"
                    />
                    BTC 价格（右轴，USD）
                  </span>
                )}
              </div>

              {chartWindow && (
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-muted-foreground">
                  <span>
                    样本区间：{chartWindow.startDate} → {chartWindow.endDate}
                  </span>
                  <span>· 任一可见资产有效 {chartWindow.days} 个交易日</span>
                  <span>
                    · 左轴 {methodMeta.axisName}
                    {methodMeta.fixedRange ? "（无量纲，[-1, 1]）" : "（依赖统计量，自适应）"}
                  </span>
                  {hasRollingBtc && <span>· 右轴 BTC（USD）</span>}
                </div>
              )}

              {chartWindow ? (
                <EChart
                  key={`rolling-${windowMonths}-${corrMethod}-${visibleSignature}-${chartWindow.dates.length}-${hasRollingBtc ? "btc" : "nobtc"}`}
                  option={chart1Option}
                  style={{
                    height: "clamp(320px, 50vh, 440px)",
                    width: "100%",
                  }}
                />
              ) : (
                <EmptyState
                  compact
                  title="暂无可绘制的相关性曲线"
                  description="当前窗口与方法下没有有效样本，或所选资产线均无数据。"
                />
              )}

              {corrMethod === "hoeffding" && (
                <p className="text-[11px] leading-5 text-muted-foreground">
                  Hoeffding D 是依赖性统计量，不是 [-1, 1] 区间内的相关系数；纵轴按实际数据自适应。
                </p>
              )}
            </div>
          ) : (
            <EmptyState
              compact
              title="暂无相关性数据"
              description="该滚动窗口与方法下尚未生成有效结果。"
            />
          )}
        </CardContent>
      </Card>

      {/* 相关性数据表：统一取最新对齐交易日，缺失显示 — */}
      <Card className="overflow-hidden border-border/50 bg-card/30 backdrop-blur-sm">
        <CardHeader className="border-b border-border/40 pb-4">
          <CardTitle className="text-base">
            相关性数据表 · {methodMeta.label}
          </CardTitle>
          <p className="mt-1 text-xs leading-5 text-muted-foreground">
            取最新对齐交易日 {lastDate ?? "—"} 的滚动值；数值为 {methodMeta.label}
            {methodMeta.fixedRange ? "（无量纲）" : "（依赖统计量，非 [-1, 1]）"}
            ；某窗口无有效样本时显示 —，不回填更早日期。
          </p>
        </CardHeader>
        <CardContent className="pt-4">
          {corrTable.length > 0 ? (
            <div
              role="region"
              aria-label="相关性数据表"
              tabIndex={0}
              className="overflow-x-auto rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500/30"
            >
              <table className="w-full min-w-[520px] border-collapse text-sm">
                <thead>
                  <tr className="border-b border-border text-[11px] text-muted-foreground">
                    <th
                      scope="col"
                      className="py-2 text-left font-medium"
                    >
                      资产对
                    </th>
                    {WINDOWS.map((item) => (
                      <th
                        key={item.value}
                        scope="col"
                        className="py-2 text-right font-medium"
                      >
                        {item.label}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {corrTable.map((row) => (
                    <tr
                      key={row.key}
                      className="border-b border-border/50 last:border-0"
                    >
                      <th
                        scope="row"
                        className="py-2 pr-3 text-left text-xs font-normal"
                      >
                        {row.label}
                      </th>
                      {row.values.map((value, index) => (
                        <td
                          key={WINDOWS[index]?.value ?? index}
                          className={cn(
                            "py-2 text-right font-mono text-xs tabular-nums",
                            value == null
                              ? "text-muted-foreground"
                              : methodMeta.fixedRange
                                ? value >= 0
                                  ? "text-primary"
                                  : "text-muted-foreground"
                                : "text-foreground",
                          )}
                        >
                          {formatStat(value)}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <EmptyState
              compact
              title="暂无相关性数据"
              description={`${methodMeta.label} 下没有可用的数据行。`}
            />
          )}
        </CardContent>
      </Card>

      {/* Chart 2: BTC(t) vs DXY(t+lag) 事后位移对照 */}
      <Card
        id="dxy-leadlag"
        className="scroll-mt-24 overflow-hidden border-border/50 bg-card/30 backdrop-blur-sm"
      >
        <CardHeader className="border-b border-border/40 pb-4">
          <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
            <div className="flex items-start gap-2">
              <Activity
                className="mt-0.5 h-5 w-5 shrink-0 text-sky-600 dark:text-sky-400"
                aria-hidden="true"
              />
              <div>
                <CardTitle className="text-base sm:text-lg">
                  BTC × DXY 事后位移对照
                </CardTitle>
                <p className="mt-1 text-xs leading-5 text-muted-foreground">
                  DXY(t+{lagLabel}) 对齐 BTC(t)
                  {typeof lagDays === "number"
                    ? `（${lagDays} 个 NYSE 交易日）`
                    : ""}
                </p>
              </div>
            </div>

            <div className="flex flex-col gap-2 sm:items-end">
              <span className="text-[11px] text-muted-foreground">
                位移窗口
              </span>
              <Tabs value={lagHorizon} onValueChange={setLagHorizon}>
                <TabsList className="h-auto min-h-12 w-full flex-wrap justify-start gap-1 p-1 sm:min-h-9 sm:w-auto">
                  {LAG_OPTIONS.map((item) => (
                    <TabsTrigger
                      key={item.value}
                      value={item.value}
                      className="min-h-11 flex-1 whitespace-nowrap px-2.5 text-xs sm:min-h-7 sm:flex-none sm:px-3"
                    >
                      {item.label}
                    </TabsTrigger>
                  ))}
                </TabsList>
              </Tabs>
            </div>
          </div>
        </CardHeader>
        <CardContent className="space-y-4 pt-4">
          <div className="rounded-lg border border-sky-500/15 bg-sky-500/[0.04] px-3 py-2.5 text-xs leading-5 text-muted-foreground">
            比较方法（事后对照）：两条序列均按 NYSE 交易日对齐；把 DXY 在 t+{lagLabel}
            {typeof lagDays === "number"
              ? `（${lagDays} 个 NYSE 交易日）`
              : ""}
            的取值与 BTC 在 t 日的取值同日叠放（即 DXY(t+N) 对 BTC(t)）。若两线同向，仅说明约 N 个交易日后的 DXY 与当前 BTC 走势节奏相近，属事后历史对照，不代表 DXY 领先 BTC，也不代表因果或未来预测。两轴单位不同，不比较绝对点位。
          </div>

          {lagSample && lagSample.count >= 2 ? (
            <>
              <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-[11px] text-muted-foreground">
                <span className="inline-flex items-center gap-1.5">
                  <span
                    className="h-2 w-2 rounded-full"
                    style={{ backgroundColor: btcLineColor }}
                    aria-hidden="true"
                  />
                  BTC（t 日，USD，左轴）
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <span
                    className="h-2 w-2 rounded-full"
                    style={{ backgroundColor: theme.crypto.dxy }}
                    aria-hidden="true"
                  />
                  DXY（t+{lagHorizon}，指数点，右轴）
                </span>
                <span>
                  样本区间：{lagSample.startDate} → {lagSample.endDate}
                </span>
                <span>· 共同有效样本 {lagSample.count} 个交易日</span>
              </div>
              <EChart
                key={`dxy-${lagHorizon}-${lagSample.count}-${lagSample.startDate}-${lagSample.endDate}`}
                option={chart2Option}
                style={{
                  height: "clamp(320px, 50vh, 440px)",
                  width: "100%",
                }}
              />
            </>
          ) : (
            <>
              {lagSample && (
                <div className="text-[11px] text-muted-foreground">
                  对齐区间：{lagSample.startDate} → {lagSample.endDate}
                </div>
              )}
              <EmptyState
                compact
                title="暂无可用的位移对照样本"
                description="当前窗口下 BTC(t) 与 DXY(t+N) 至少需要 2 个共同有效交易日；缺口不回填。"
              />
            </>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
