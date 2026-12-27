"use client";

import { useEffect, useMemo, useState } from "react";
import { useTheme } from "next-themes";
import { EChart } from "@/components/EChart";
import { getChartTheme } from "@/lib/chart-theme";
import { duoOiColors, duoPriceMetricColors } from "@/lib/crypto-series-colors";
import type { DuoHistory } from "@/lib/duo-history";
import type { CryptoIcPublished, CryptoOiDay } from "@/lib/crypto-oi-ic";
import { fundingRateToPct, oiDailyChange } from "@/lib/crypto-oi-utils";
import {
  DUO_METRICS,
  DUO_METRIC_KEYS,
  addUtcDays,
  metricAxisLabel,
  metricLabel,
  metricUnit,
  metricValue,
  utcDatesBetween,
  type DuoDay,
  type DuoMetricKey,
  type DuoScope,
  type DuoTotalDay,
} from "@/lib/duo-factor";

type UiRange = "1m" | "3m" | "1y" | "3y";
type AxesMode = "dual" | "normalized";

const RANGE_KEYS: readonly UiRange[] = ["1m", "3m", "1y", "3y"];
const RANGE_LABELS: Record<UiRange, string> = { "1m": "1M", "3m": "3M", "1y": "1Y", "3y": "3Y" };
const RANGE_DAYS: Record<UiRange, number> = { "1m": 30, "3m": 90, "1y": 365, "3y": 1095 };
const SCOPE_OPTIONS: readonly DuoScope[] = ["BTCUSDT", "ETHUSDT", "DUO_USDT"];
const AXES_OPTIONS: readonly { value: AxesMode; label: string }[] = [
  { value: "dual", label: "双轴" },
  { value: "normalized", label: "归一" },
];

const numberFormats = new Map<number, Intl.NumberFormat>();
function formatNumber(value: number | null | undefined, digits = 2): string {
  if (value == null || !Number.isFinite(value)) return "—";
  let fmt = numberFormats.get(digits);
  if (!fmt) {
    fmt = new Intl.NumberFormat("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
    numberFormats.set(digits, fmt);
  }
  return fmt.format(value);
}
const compactFormat = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 2 });
function compactNumber(value: number): string { return Number.isFinite(value) ? compactFormat.format(value) : ""; }
function formatSigned(value: number | null | undefined, digits = 3): string { return value == null || !Number.isFinite(value) ? "—" : `${value > 0 ? "+" : ""}${formatNumber(value, digits)}`; }
function formatPctChange(value: number | null | undefined): string { return value == null || !Number.isFinite(value) ? "—" : `${value > 0 ? "+" : ""}${formatNumber(value, 2)}%`; }
function formatUtcTimestamp(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return `${date.toISOString().slice(0, 16).replace("T", " ")} UTC`;
}
function formatValue(scope: DuoScope, metric: DuoMetricKey, value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  const text = formatNumber(value, DUO_METRICS[metric].precision);
  if (metric === "fundingRate") return `${text}%`;
  const unit = metricUnit(scope, metric);
  return unit === "—" ? text : `${text} ${unit}`;
}
function formatDelta(scope: DuoScope, metric: DuoMetricKey, delta: number | null | undefined): string {
  if (delta == null || !Number.isFinite(delta)) return "—";
  const sign = delta > 0 ? "+" : "";
  const kind = DUO_METRICS[metric].kind;
  if (kind === "percent") return `${sign}${formatNumber(delta, 4)} 个百分点`;
  if (kind === "ratio") return `${sign}${formatNumber(delta, 2)} x`;
  const unit = metricUnit(scope, metric);
  return `${sign}${formatNumber(delta, DUO_METRICS[metric].precision)}${unit === "—" ? "" : ` ${unit}`}`;
}
function formatMetricAxisTick(value: number, metric: DuoMetricKey): string {
  if (!Number.isFinite(value)) return "";
  if (metric === "price" || metric === "oiUsdt" || metric === "oiUnits") return compactNumber(value);
  return formatNumber(value, metric === "fundingRate" ? 4 : 2);
}
function formatAxisDate(ms: number, range: UiRange): string {
  if (!Number.isFinite(ms)) return "";
  const iso = new Date(ms).toISOString().slice(0, 10);
  return range === "1m" || range === "3m" ? iso.slice(5) : iso.slice(0, 7);
}
function joinLabels(values: readonly string[]): string { return values.length > 0 ? values.join("、") : "—"; }
function formatGap(start: string, end: string, days: number): string { return `${start === end ? start : `${start}~${end}`}（${days}日）`; }
function useReducedMotion(): boolean {
  const [reduced, setReduced] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const sync = () => setReduced(mq.matches);
    sync(); mq.addEventListener("change", sync);
    return () => mq.removeEventListener("change", sync);
  }, []);
  return reduced;
}
function Segmented<T extends string>({ label, value, options, onChange }: { label: string; value: T; options: readonly { value: T; label: string }[]; onChange: (value: T) => void; }) {
  return (
    <div className="min-w-0">
      <div className="mb-1 text-[11px] font-medium uppercase tracking-wider text-muted-foreground">{label}</div>
      <div role="group" aria-label={label} className="inline-flex flex-wrap rounded-lg border border-border bg-muted/40 p-0.5">
        {options.map((opt) => {
          const active = opt.value === value;
          return (
            <button key={opt.value} type="button" aria-pressed={active} onClick={() => onChange(opt.value)} className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500/50 ${active ? "bg-sky-500/15 text-sky-700 shadow-sm dark:text-sky-300" : "text-muted-foreground hover:bg-background hover:text-foreground"}`}>{opt.label}</button>
          );
        })}
      </div>
    </div>
  );
}
function SnapshotRow({ label, value, change, changeStyle, title }: { label: string; value: string; change?: string; changeStyle?: string; title?: string }) {
  return (
    <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-1.5" title={title}>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="text-right font-medium tabular-nums">{value}{change ? <span className="ml-2 text-xs font-normal" style={{ color: changeStyle }}>{change}</span> : null}</dd>
    </div>
  );
}

const IC_FACTOR_LABELS: Record<string, string> = {
  top_account_ratio: "大户多空账户比",
  top_position_ratio: "大户多空持仓比",
  oi_change_1d: "OI 日变化率",
  funding_rate: "资金费率",
};

function formatUsdCompact(value: number | null | undefined): string {
  return value == null || !Number.isFinite(value) ? "—" : "$" + compactNumber(value);
}

function formatUpt(value: number | null | undefined, digits = 2): string {
  return value == null || !Number.isFinite(value) ? "—" : formatNumber(value, digits) + "x";
}

function pctOrDash(value: number | null | undefined): string {
  return value == null || !Number.isFinite(value) ? "—" : (value > 0 ? "+" : "") + formatNumber(value * 100, 2) + "%";
}

function OiStat({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="rounded-xl border border-border bg-card px-4 py-3">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="mt-1 font-mono text-xl font-semibold tabular-nums text-foreground">{value}</div>
      <div className="mt-1 text-[11px] text-muted-foreground">{sub ?? "—"}</div>
    </div>
  );
}

export default function DuoBoard({
  data,
  oiDaily = [],
  icPublished = { as_of: null, rows: [] },
  oiStatus = "ok",
  icStatus = "ok",
}: {
  data: DuoHistory;
  oiDaily?: CryptoOiDay[];
  icPublished?: CryptoIcPublished;
  oiStatus?: "ok" | "error";
  icStatus?: "ok" | "error";
}) {
  const { resolvedTheme } = useTheme();
  const theme = getChartTheme(resolvedTheme === "dark");
  const reducedMotion = useReducedMotion();
  const [scope, setScope] = useState<DuoScope>("BTCUSDT");
  const [metric, setMetric] = useState<DuoMetricKey>("topAccounts");
  const [range, setRange] = useState<UiRange>("1y");
  const [axesMode, setAxesMode] = useState<AxesMode>("dual");
  const selectedMetric: DuoMetricKey = scope === "DUO_USDT" ? "oiUsdt" : metric;
  const endDate = data.coverage.to ?? data.latest.date;
  const rawStart = endDate ? addUtcDays(endDate, -(RANGE_DAYS[range] - 1)) : null;
  const chartStart = rawStart && data.coverage.from && rawStart < data.coverage.from ? data.coverage.from : rawStart;
  const dates = useMemo(() => (chartStart && endDate ? utcDatesBetween(chartStart, endDate) : []), [chartStart, endDate]);
  const chartDayMap = useMemo(() => {
    const map = new Map<string, DuoDay>();
    if (scope === "DUO_USDT" || !chartStart || !endDate) return map;
    for (const day of data.days) if (day.complete && day.symbol === scope && day.date >= chartStart && day.date <= endDate) map.set(day.date, day);
    return map;
  }, [data.days, scope, chartStart, endDate]);
  const chartTotalMap = useMemo(() => {
    const map = new Map<string, DuoTotalDay>();
    if (scope !== "DUO_USDT" || !chartStart || !endDate) return map;
    for (const total of data.totals) if (total.date >= chartStart && total.date <= endDate) map.set(total.date, total);
    return map;
  }, [data.totals, scope, chartStart, endDate]);
  const chartModel = useMemo(() => {
    const timeline: { ts: number; price: number | null; metric: number | null }[] = [];
    const rawPrice = new Map<string, number>(); const rawMetric = new Map<string, number>();
    let priceValid = 0, metricValid = 0, firstPrice: number | null = null, firstMetric: number | null = null;
    for (const date of dates) {
      const ts = Date.parse(`${date}T00:00:00.000Z`);
      const day = chartDayMap.get(date); const total = chartTotalMap.get(date);
      let price: number | null = scope === "DUO_USDT" ? null : (day?.close ?? null);
      let metricVal: number | null = scope === "DUO_USDT" ? (total?.oiUsdt ?? null) : selectedMetric === "price" ? null : day ? metricValue(day, selectedMetric) : null;
      if (price != null && !Number.isFinite(price)) price = null;
      if (metricVal != null && !Number.isFinite(metricVal)) metricVal = null;
      if (price != null) { rawPrice.set(date, price); priceValid += 1; if (firstPrice == null) firstPrice = price; }
      if (metricVal != null) { rawMetric.set(date, metricVal); metricValid += 1; if (firstMetric == null) firstMetric = metricVal; }
      timeline.push({ ts, price, metric: metricVal });
    }
    return { timeline, rawPrice, rawMetric, priceValid, metricValid, firstPrice, firstMetric, presentDays: scope === "DUO_USDT" ? chartTotalMap.size : chartDayMap.size };
  }, [dates, chartDayMap, chartTotalMap, scope, selectedMetric]);
  const priceRequested = scope !== "DUO_USDT";
  const metricRequested = scope === "DUO_USDT" || selectedMetric !== "price";
  const hasPriceData = priceRequested && chartModel.priceValid > 0;
  const hasMetricData = metricRequested && chartModel.metricValid > 0;
  const hasAnySeries = hasPriceData || hasMetricData;
  const canSwitchAxes = hasPriceData && hasMetricData;
  const normalized = axesMode === "normalized" && canSwitchAxes;
  const dualAxes = hasPriceData && hasMetricData && !normalized;
  const metricName = scope === "DUO_USDT" ? "BTC+ETH 合计 OI 名义" : metricLabel(scope, selectedMetric);
  const { price: priceColorRaw, metric: metricColor } = duoPriceMetricColors(theme, scope);
  const priceColor = priceColorRaw ?? theme.crypto.btc;
  const oiColors = useMemo(() => duoOiColors(theme), [theme]);
  const latestCoin = scope === "DUO_USDT" ? null : data.latest.coins[scope];
  const latestTotal = data.latest.total;
  const latestMetric = useMemo(() => {
    if (scope === "DUO_USDT") return null;
    const byDate = new Map<string, DuoDay>(); let lastDate: string | null = null;
    for (const day of data.days) {
      if (day.symbol !== scope || !day.complete) continue;
      byDate.set(day.date, day);
      if (lastDate == null || day.date > lastDate) lastDate = day.date;
    }
    if (lastDate == null) return null;
    const last = byDate.get(lastDate); if (!last) return null;
    const prev = byDate.get(addUtcDays(last.date, -1)) ?? null;
    const value = metricValue(last, selectedMetric); const prevValue = prev ? metricValue(prev, selectedMetric) : null;
    return { value, delta: value != null && prevValue != null ? value - prevValue : null };
  }, [data.days, scope, selectedMetric]);
  const selectedCoverage = data.coverage[scope];
  const windowGaps = useMemo(() => {
    if (!chartStart || !endDate) return [];
    return selectedCoverage.gaps.filter((gap) => gap.end >= chartStart && gap.start <= endDate).map((gap) => {
      const start = gap.start < chartStart ? chartStart : gap.start; const end = gap.end > endDate ? endDate : gap.end;
      return { start, end, days: utcDatesBetween(start, end).length };
    });
  }, [selectedCoverage, chartStart, endDate]);
  const windowMissing = Math.max(0, dates.length - chartModel.presentDays);
  const axisMetricName = metricAxisLabel(scope, selectedMetric);
  const activeAxisText = dualAxes ? `左轴 价格 (USDT) · 右轴 ${axisMetricName}` : normalized ? "单轴 归一指数（各序列窗口首值=100）" : hasPriceData && !hasMetricData ? "单轴 价格 (USDT)" : `单轴 ${axisMetricName}`;
  const chartAriaLabel = `${chartStart ?? "—"} 至 ${endDate ?? "—"} UTC 日频图；${activeAxisText}。${priceRequested ? `价格有效 ${chartModel.priceValid} 日；` : ""}${metricRequested ? `指标有效 ${chartModel.metricValid} 日；` : ""}缺口以断线显示。`;
  const changeColor = (value: number | null | undefined): string | undefined => value == null || !Number.isFinite(value) ? undefined : value > 0 ? theme.up : value < 0 ? theme.down : theme.subtext;
  const noData = data.status !== "ok" || data.days.length === 0;
  const chartOption = useMemo<Record<string, unknown>>(() => {
    const norm = (v: number | null, base: number | null) => (v == null || base == null || base === 0 ? null : (v / base) * 100);
    const priceData = chartModel.timeline.map((p) => [p.ts, p.price == null ? null : normalized ? norm(p.price, chartModel.firstPrice) : p.price]);
    const metricData = chartModel.timeline.map((p) => [p.ts, p.metric == null ? null : normalized ? norm(p.metric, chartModel.firstMetric) : p.metric]);
    const base = { type: "value", scale: true, axisLine: { show: true, lineStyle: { color: theme.axisLine } }, axisTick: { show: false }, nameTextStyle: { color: theme.subtext, fontSize: 10 }, nameGap: 12 };
    const priceLabelFmt = { color: theme.subtext, fontSize: 10, hideOverlap: true, formatter: (v: number) => compactNumber(v) };
    const metricLabelFmt = { color: theme.subtext, fontSize: 10, hideOverlap: true, formatter: (v: number) => (normalized ? formatNumber(v, 0) : formatMetricAxisTick(v, selectedMetric)) };
    const priceAxis = { ...base, name: "价格 (USDT)", position: "left", splitLine: { show: true, lineStyle: { color: theme.splitLine } }, axisLabel: priceLabelFmt };
    const metricAxis = { ...base, name: axisMetricName, position: "right", splitLine: { show: false }, axisLabel: metricLabelFmt };
    const singleAxis = { ...base, name: normalized ? "归一指数 (首值=100)" : hasPriceData && !hasMetricData ? "价格 (USDT)" : axisMetricName, position: "left", splitLine: { show: true, lineStyle: { color: theme.splitLine } }, axisLabel: normalized || !hasPriceData ? metricLabelFmt : priceLabelFmt };
    const series: Record<string, unknown>[] = [];
    if (hasPriceData) series.push({ name: "收盘价", type: "line", yAxisIndex: 0, data: priceData, smooth: false, connectNulls: false, showSymbol: false, lineStyle: { width: 2, color: priceColor, type: "solid" }, itemStyle: { color: priceColor }, emphasis: { focus: "series" }, z: 2 });
    if (hasMetricData) series.push({ name: metricName, type: "line", yAxisIndex: dualAxes ? 1 : 0, data: metricData, smooth: false, connectNulls: false, showSymbol: false, lineStyle: { width: 2, color: metricColor, type: "solid" }, itemStyle: { color: metricColor }, emphasis: { focus: "series" }, z: 3 });
    return {
      animation: !reducedMotion, animationDuration: reducedMotion ? 0 : 320, animationDurationUpdate: reducedMotion ? 0 : 240,
      grid: { left: 8, right: 8, top: 48, bottom: 8, containLabel: true },
      xAxis: { type: "time", boundaryGap: false, min: chartModel.timeline[0]?.ts, max: chartModel.timeline[chartModel.timeline.length - 1]?.ts, axisLine: { lineStyle: { color: theme.axisLine } }, axisTick: { show: false }, axisLabel: { color: theme.subtext, fontSize: 10, hideOverlap: true, formatter: (v: number) => formatAxisDate(v, range) }, splitLine: { show: false } },
      yAxis: dualAxes ? [priceAxis, metricAxis] : [singleAxis],
      tooltip: { trigger: "axis", confine: true, backgroundColor: theme.tooltipBg, borderColor: theme.tooltipBorder, textStyle: { color: theme.text, fontSize: 12 }, axisPointer: { type: "line", lineStyle: { color: theme.axisLine } }, formatter: (raw: unknown) => {
        if (!Array.isArray(raw) || raw.length === 0) return "";
        const first = raw[0] as { axisValue?: number | string };
        const ts = typeof first.axisValue === "number" ? first.axisValue : Number(first.axisValue);
        if (!Number.isFinite(ts)) return "";
        const date = new Date(ts).toISOString().slice(0, 10);
        const price = chartModel.rawPrice.get(date); const metricVal = chartModel.rawMetric.get(date);
        const lines = [`<div style="font-weight:600;margin-bottom:4px">${date} <span style="opacity:.65">UTC</span></div>`];
        if (hasPriceData && price != null) { const n = normalized && chartModel.firstPrice ? (price / chartModel.firstPrice) * 100 : null; lines.push(`<div>收盘价：${formatValue(scope, "price", price)}${n != null ? ` <span style="opacity:.65">（归一 ${formatNumber(n, 2)}）</span>` : ""}</div>`); }
        if (hasMetricData && metricVal != null) { const n = normalized && chartModel.firstMetric ? (metricVal / chartModel.firstMetric) * 100 : null; lines.push(`<div>${metricName}：${formatValue(scope, selectedMetric, metricVal)}${n != null ? ` <span style="opacity:.65">（归一 ${formatNumber(n, 2)}）</span>` : ""}</div>`); }
        if (lines.length === 1) lines.push('<div style="opacity:.65">该 UTC 日无完整观测</div>');
        return lines.join("");
      } },
      series,
    };
  }, [chartModel, hasPriceData, hasMetricData, dualAxes, normalized, scope, selectedMetric, metricName, axisMetricName, range, theme, priceColor, metricColor, reducedMotion]);

  // ---- bp_crypto_oi_daily：全市场 OI（BINANCE_TOTAL）+ BTC/ETH 大户多空比 ----
  const oi = useMemo(() => {
    const byAsset: Record<string, CryptoOiDay[]> = { BTC: [], ETH: [], BINANCE_TOTAL: [] };
    for (const row of oiDaily) {
      if (!row.trade_date) continue;
      (byAsset[row.asset] ??= []).push(row);
    }
    for (const list of Object.values(byAsset)) {
      list.sort((a, b) => (a.trade_date < b.trade_date ? -1 : a.trade_date > b.trade_date ? 1 : 0));
    }
    const last = (asset: string) => {
      const list = byAsset[asset] ?? [];
      return list.length > 0 ? list[list.length - 1] : null;
    };
    // 24h 变化只与「前一个 UTC 日」精确对照：缺失该日时为 null（显示 —），不跨缺口比较。
    const total = last("BINANCE_TOTAL");
    const btc = last("BTC");
    const eth = last("ETH");
    const oiEnd = total?.trade_date ?? btc?.trade_date ?? null;
    const oiStart = oiEnd ? addUtcDays(oiEnd, -(RANGE_DAYS[range] - 1)) : null;
    const inRange = (list: CryptoOiDay[]) =>
      oiStart != null && oiEnd != null
        ? list.filter((d) => d.trade_date >= oiStart && d.trade_date <= oiEnd)
        : [];
    return {
      total,
      btc,
      eth,
      totalPct: oiDailyChange(byAsset.BINANCE_TOTAL ?? [], "oi_notional_usd"),
      btcOiPct: oiDailyChange(byAsset.BTC ?? [], "oi_notional_usd"),
      ethOiPct: oiDailyChange(byAsset.ETH ?? [], "oi_notional_usd"),
      totalCoverage: total
        ? {
            covered: total.contracts_covered,
            universe: total.contracts_total,
            ratio: total.coverage_ratio,
          }
        : null,
      btcTopAccPct: oiDailyChange(byAsset.BTC ?? [], "top_account_ratio"),
      ethTopAccPct: oiDailyChange(byAsset.ETH ?? [], "top_account_ratio"),
      totalSeries: inRange(byAsset.BINANCE_TOTAL ?? []),
      btcSeries: inRange(byAsset.BTC ?? []),
      ethSeries: inRange(byAsset.ETH ?? []),
      oiStart,
      oiEnd,
      latestRows: [total, btc, eth].filter((row): row is CryptoOiDay => row != null),
    };
  }, [oiDaily, range]);
  const oiChartOption = useMemo<Record<string, unknown>>(() => {
    const ts = (d: string) => Date.parse(`${d}T00:00:00.000Z`);
    const income = (rows: CryptoOiDay[]) => rows.map((d) => [ts(d.trade_date), d.oi_notional_usd]);
    const baseLine = { type: "line", showSymbol: false, connectNulls: false, smooth: false, emphasis: { focus: "series" } };
    return {
      animation: !reducedMotion,
      animationDuration: reducedMotion ? 0 : 320,
      animationDurationUpdate: reducedMotion ? 0 : 240,
      grid: { left: 8, right: 8, top: 34, bottom: 8, containLabel: true },
      legend: {
        top: 0,
        left: 0,
        itemWidth: 14,
        itemHeight: 8,
        textStyle: { color: theme.subtext, fontSize: 11 },
        data: ["全市场 BINANCE_TOTAL", "BTC", "ETH"],
      },
      xAxis: {
        type: "time",
        axisLine: { lineStyle: { color: theme.axisLine } },
        axisTick: { show: false },
        axisLabel: { color: theme.subtext, fontSize: 10, hideOverlap: true, formatter: (v: number) => formatAxisDate(v, range) },
        splitLine: { show: false },
      },
      yAxis: {
        type: "value",
        scale: true,
        axisLine: { show: false },
        axisLabel: { color: theme.subtext, fontSize: 10, formatter: (v: number) => compactNumber(v) },
        splitLine: { lineStyle: { color: theme.splitLine } },
      },
      tooltip: {
        trigger: "axis",
        confine: true,
        backgroundColor: theme.tooltipBg,
        borderColor: theme.tooltipBorder,
        textStyle: { color: theme.text, fontSize: 12 },
        valueFormatter: (v: number | null) => (v == null || !Number.isFinite(v) ? "—" : "$" + formatNumber(v, 0)),
      },
      series: [
        { ...baseLine, name: "全市场 BINANCE_TOTAL", data: income(oi.totalSeries), lineStyle: { width: 2, color: oiColors.total }, itemStyle: { color: oiColors.total }, areaStyle: { color: oiColors.total, opacity: 0.08 } },
        { ...baseLine, name: "BTC", data: income(oi.btcSeries), lineStyle: { width: 1.5, color: oiColors.btc }, itemStyle: { color: oiColors.btc } },
        { ...baseLine, name: "ETH", data: income(oi.ethSeries), lineStyle: { width: 1.5, color: oiColors.eth }, itemStyle: { color: oiColors.eth } },
      ],
    };
  }, [oi, oiColors, reducedMotion, range]);

  return (
    <div className="space-y-10 text-foreground">
      <section id="duo-market" className="scroll-mt-24 space-y-4">
        <header className="space-y-1">
          <p className="text-[11px] font-semibold uppercase tracking-[0.2em] text-sky-700 dark:text-sky-300">Binance · complete UTC days</p>
          <h2 className="text-xl font-semibold tracking-tight sm:text-2xl">BTC / ETH 双币看板</h2>
          <p className="max-w-3xl text-sm leading-relaxed text-muted-foreground">同步时间序列：收盘价对比大户账户、大户持仓、全市场账户、主动买卖、OI 名义/合约量及资金费率；仅 complete=true 的 UTC 日，线性不插值，缺口断开，null 不补零。</p>
        </header>
        {noData ? (
          <div className="rounded-xl border border-border bg-card p-5 text-sm">
            <h3 className="font-semibold">{data.status === "policy_denied" ? "策略未放行" : "暂无完整 UTC 日观测"}</h3>
            <p className="mt-1 text-muted-foreground">{data.status === "policy_denied" ? "未获公开可见性批准，未读取 public.bp_binance_day，也不回退到其他来源。" : "当前可见范围内没有 complete=true 的 BTCUSDT/ETHUSDT UTC 日观测；不补日、不补零。"}</p>
            <p className="mt-2 text-xs text-muted-foreground">策略 dataset=binance_duo · source=binance_vision · allow_web={String(data.visibility.allowWeb)} · reviewed={String(data.visibility.reviewed)}</p>
            <p className="mt-1 text-xs text-muted-foreground">查询 public.bp_binance_day · completeOnly=true · 最大 3 年 / 默认 1 年 / 行上限 2500</p>
          </div>
        ) : (
          <>
            <div className="flex flex-wrap items-end gap-x-5 gap-y-3 rounded-xl border border-border bg-card/70 p-3">
              <Segmented label="标的" value={scope} options={SCOPE_OPTIONS.map((item) => ({ value: item, label: item === "DUO_USDT" ? "BTC+ETH 合计" : item.replace("USDT", "") }))} onChange={(next) => { setScope(next); if (next === "DUO_USDT") setMetric("oiUsdt"); }} />
              <div className="min-w-0">
                <label htmlFor="duo-metric" className="mb-1 block text-[11px] font-medium uppercase tracking-wider text-muted-foreground">指标</label>
                <select id="duo-metric" value={selectedMetric} disabled={scope === "DUO_USDT"} onChange={(event) => setMetric(event.target.value as DuoMetricKey)} className="h-8 rounded-lg border border-border bg-background px-2 text-xs text-foreground shadow-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500/50 disabled:opacity-70">
                  {scope === "DUO_USDT" ? <option value="oiUsdt">{metricLabel("DUO_USDT", "oiUsdt")}</option> : DUO_METRIC_KEYS.map((key) => <option key={key} value={key}>{DUO_METRICS[key].label}</option>)}
                </select>
              </div>
              <Segmented label="区间" value={range} options={RANGE_KEYS.map((item) => ({ value: item, label: RANGE_LABELS[item] }))} onChange={(next) => setRange(next)} />
              {canSwitchAxes && <Segmented label="坐标轴" value={axesMode} options={AXES_OPTIONS} onChange={(next) => setAxesMode(next)} />}
            </div>
            <div className="rounded-xl border border-border bg-card p-3 sm:p-4">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <h3 className="text-base font-semibold tracking-tight">同步时间序列</h3>
                  <p className="mt-0.5 text-xs text-muted-foreground">UTC 日频 · 线性不插值 · 缺口断开 · 仅完整日</p>
                </div>
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
                  {hasPriceData && <span className="inline-flex items-center gap-1.5"><span className="h-2 w-2 rounded-sm" style={{ background: priceColor }} />{normalized ? "收盘价（归一）" : "收盘价 (USDT)"}</span>}
                  {hasMetricData && <span className="inline-flex items-center gap-1.5"><span className="h-2 w-2 rounded-sm" style={{ background: metricColor }} />{normalized ? `${axisMetricName}（归一）` : axisMetricName}</span>}
                </div>
              </div>
              <p className="mt-1.5 text-[11px] text-muted-foreground">生效轴：{activeAxisText}；悬停查看精确值与单位。</p>
              {hasAnySeries ? (
                <div role="img" aria-label={chartAriaLabel} className="mt-1 h-[340px] w-full sm:h-[420px]">
                  <EChart option={chartOption} style={{ height: "100%", width: "100%" }} />
                </div>
              ) : <div className="mt-1 flex h-[340px] items-center justify-center rounded-lg border border-dashed border-border text-sm text-muted-foreground sm:h-[420px]">当前区间所选序列无有效观测</div>}
              <p className="mt-1 text-[11px] text-muted-foreground">{priceRequested ? `价格有效 ${chartModel.priceValid} 日 · ` : ""}{metricRequested ? `指标有效 ${chartModel.metricValid} 日 · ` : ""}完整日 {chartModel.presentDays}/{dates.length} · 窗口缺口 {windowMissing} 日</p>
            </div>
            <div className="grid gap-4 rounded-xl border border-border bg-card p-4 md:grid-cols-[1.15fr_0.85fr]">
              <div className="space-y-3">
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <h3 className="text-base font-semibold tracking-tight">最新截点</h3>
                  <p className="text-xs text-muted-foreground">最新交易日 {data.latest.date ?? "—"} · 指标观测 {formatUtcTimestamp(data.latest.metricsAt)}</p>
                </div>
                {scope !== "DUO_USDT" && <p className="text-xs text-muted-foreground">{scope} 最后完整日 {latestCoin?.date ?? "—"} · 指标观测 {formatUtcTimestamp(latestCoin?.metricsAt)}</p>}
                <dl className="grid grid-cols-1 gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
                  {scope !== "DUO_USDT" && (
                    <>
                      <SnapshotRow label={`${scope} 收盘价`} value={formatValue(scope, "price", latestCoin?.close)} change={`24h ${formatPctChange(latestCoin?.priceChange24hPct)}`} changeStyle={changeColor(latestCoin?.priceChange24hPct)} title="24h 变化基于相邻完整 UTC 日；缺失时为 —" />
                      <SnapshotRow label={`${scope} OI 名义`} value={formatValue(scope, "oiUsdt", latestCoin?.oiUsdt)} change={`24h ${formatPctChange(latestCoin?.oiUsdtChange24hPct)}`} changeStyle={changeColor(latestCoin?.oiUsdtChange24hPct)} title="OI 名义价值，单位 USDT" />
                    </>
                  )}
                  {scope !== "DUO_USDT" && selectedMetric !== "price" && selectedMetric !== "oiUsdt" && <SnapshotRow label={metricLabel(scope, selectedMetric)} value={formatValue(scope, selectedMetric, latestMetric?.value)} change={`前日 ${formatDelta(scope, selectedMetric, latestMetric?.delta)}`} changeStyle={changeColor(latestMetric?.delta)} title="前一 UTC 日完整观测缺失时为 —" />}
                  <SnapshotRow label="BTC+ETH 同日完整合计 OI" value={formatValue("DUO_USDT", "oiUsdt", latestTotal?.oiUsdt)} change={`24h ${formatPctChange(latestTotal?.oiUsdtChange24hPct)}`} changeStyle={changeColor(latestTotal?.oiUsdtChange24hPct)} title="仅同一 UTC 日两标的均完整时汇总，仅 USDT 金额；合约量不相加" />
                </dl>
                <p className="text-[11px] leading-relaxed text-muted-foreground">合计日期 {latestTotal?.date ?? "—"}，仅汇总同一完整 UTC 日的 USDT 金额，不跨币种相加合约量；24h 变化在相邻完整日缺失时为 —。{scope === "DUO_USDT" ? ` 分币最后完整日 OI：BTC ${formatValue("BTCUSDT", "oiUsdt", data.latest.coins.BTCUSDT?.oiUsdt)}（${data.latest.coins.BTCUSDT?.date ?? "—"}） · ETH ${formatValue("ETHUSDT", "oiUsdt", data.latest.coins.ETHUSDT?.oiUsdt)}（${data.latest.coins.ETHUSDT?.date ?? "—"}）` : ""}</p>
              </div>
              <div className="space-y-3 md:border-l md:border-border md:pl-4">
                <div className="space-y-2">
                  <h4 className="text-sm font-semibold">覆盖与缺口</h4>
                  <p className="text-xs text-muted-foreground">窗口 {chartStart ?? "—"} → {endDate ?? "—"} · 完整 {chartModel.presentDays}/{dates.length} 日 · 缺口 {windowMissing} 日</p>
                  <p className="text-xs leading-relaxed text-muted-foreground">窗口缺口：{windowGaps.length === 0 ? "无" : `${windowGaps.slice(0, 3).map((gap) => formatGap(gap.start, gap.end, gap.days)).join("；")}${windowGaps.length > 3 ? `；另 ${windowGaps.length - 3} 段` : ""}`}</p>
                  <p className="text-xs leading-relaxed text-muted-foreground">全查询区间 {data.coverage.from ?? "—"} → {data.coverage.to ?? "—"}：BTC {data.coverage.BTCUSDT.completeDays}/{data.coverage.BTCUSDT.expectedDays} 日 · ETH {data.coverage.ETHUSDT.completeDays}/{data.coverage.ETHUSDT.expectedDays} 日 · 合计 {data.coverage.DUO_USDT.completeDays}/{data.coverage.DUO_USDT.expectedDays} 日</p>
                </div>
                <div className="space-y-1.5 border-t border-border/60 pt-3">
                  <h4 className="text-sm font-semibold">来源与口径</h4>
                  <p className="text-xs leading-relaxed text-muted-foreground">表 public.bp_binance_day · complete=true · UTC 日；策略 dataset=binance_duo、source=binance_vision（allow_web 且 reviewed）。</p>
                  <p className="text-xs leading-relaxed text-muted-foreground">实际标签：主 {joinLabels(data.sources.actual.source)}；指标 {joinLabels(data.sources.actual.metricsSource)}；K线 {joinLabels(data.sources.actual.klinesSource)}；资金费率 {joinLabels(data.sources.actual.fundingSource)}。</p>
                  <p className="text-[11px] text-muted-foreground">缺失 = null / —，不补零；不完整日不进入图表与 IC；服务端生成 {formatUtcTimestamp(data.generatedAt)}。</p>
                </div>
              </div>
            </div>
          </>
        )}
      </section>

      <section id="duo-oi" className="scroll-mt-24 space-y-4">
        <header className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-xl font-semibold tracking-tight sm:text-2xl">全市场持仓 OI 与大户多空比</h2>
            <span className="rounded-full border border-border px-2 py-0.5 text-[11px] text-muted-foreground">bp_crypto_oi_daily</span>
          </div>
          <p className="max-w-3xl text-sm leading-relaxed text-muted-foreground">
            Binance 全市场未平仓名义额（BINANCE_TOTAL，5 分钟快照日终口径：UTC 22:00 后每合约最后一条，按 USDT 名义额求和；不跨币种累加张数）与 BTC / ETH 大户多空账户比、持仓比、全市场账户比。缺失日断线，不补零。
          </p>
        </header>
        {oiStatus === "error" ? (
          <div role="alert" className="rounded-xl border border-border bg-card p-5 text-sm">
            <p className="font-medium text-foreground">OI 日频数据暂不可用（读取失败）</p>
            <p className="mt-1 text-muted-foreground">
              读取 bp_crypto_oi_daily 时出错，这不代表数据为空或生产器未运行，请稍后重试。
            </p>
            <a
              href="/crypto"
              className="mt-3 inline-flex min-h-9 items-center rounded-lg border border-border px-3 text-xs font-medium text-foreground transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500/40"
            >
              重新加载
            </a>
          </div>
        ) : oiDaily.length === 0 ? (
          <div className="rounded-xl border border-border bg-card p-5 text-sm text-muted-foreground">
            暂无 OI 日频数据（等待 bp_ingest.crypto_oi_ic 生产器写入 bp_crypto_oi_daily）。
          </div>
        ) : (
          <>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
              <OiStat
                label="全市场未平仓名义（BINANCE_TOTAL）"
                value={formatUsdCompact(oi.total?.oi_notional_usd)}
                sub={
                  oi.total
                    ? `${oi.total.trade_date} · 24h ${pctOrDash(oi.totalPct)} · 覆盖 ${oi.totalCoverage?.covered ?? "—"}/${oi.totalCoverage?.universe ?? "—"}（${oi.totalCoverage?.ratio == null ? "—" : formatNumber(oi.totalCoverage.ratio * 100, 1) + "%"}）`
                    : "暂无"
                }
              />
              <OiStat
                label="BTC 大户多空账户比"
                value={formatUpt(oi.btc?.top_account_ratio)}
                sub={oi.btc ? `${oi.btc.trade_date} · 24h ${pctOrDash(oi.btcTopAccPct)} · 持仓比 ${formatUpt(oi.btc.top_position_ratio)}` : "暂无"}
              />
              <OiStat
                label="ETH 大户多空账户比"
                value={formatUpt(oi.eth?.top_account_ratio)}
                sub={oi.eth ? `${oi.eth.trade_date} · 24h ${pctOrDash(oi.ethTopAccPct)} · 持仓比 ${formatUpt(oi.eth.top_position_ratio)}` : "暂无"}
              />
              <OiStat
                label="BTC / ETH 单币 OI 名义"
                value={formatUsdCompact(oi.btc?.oi_notional_usd)}
                sub={`ETH ${formatUsdCompact(oi.eth?.oi_notional_usd)} · 24h BTC ${pctOrDash(oi.btcOiPct)} / ETH ${pctOrDash(oi.ethOiPct)}`}
              />
            </div>
            <div className="rounded-xl border border-border bg-card p-3 sm:p-4">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                  <h3 className="text-base font-semibold tracking-tight">未平仓名义额走势 · USD</h3>
                  <p className="mt-0.5 text-xs text-muted-foreground">
                    {oi.oiStart ?? "—"} → {oi.oiEnd ?? "—"} · 全市场 BINANCE_TOTAL 与 BTC / ETH 单币 OI（USDT 名义，同轴可比）
                  </p>
                </div>
              </div>
              <div role="img" aria-label="全市场与 BTC/ETH 未平仓名义额走势" className="mt-1 h-[300px] w-full sm:h-[340px]">
                <EChart option={oiChartOption} style={{ height: "100%", width: "100%" }} />
              </div>
            </div>
            <div className="overflow-x-auto rounded-xl border border-border bg-card">
              <table className="w-full min-w-[820px] text-left text-xs">
                <thead className="border-b border-border bg-muted/40 text-muted-foreground">
                  <tr>
                    <th scope="col" className="px-3 py-2 font-medium">资产</th>
                    <th scope="col" className="px-3 py-2 font-medium">最新日期</th>
                    <th scope="col" className="px-3 py-2 text-right font-medium">OI 名义 (USD)</th>
                    <th scope="col" className="px-3 py-2 text-right font-medium">OI 张数</th>
                    <th scope="col" className="px-3 py-2 text-right font-medium">大户账户比</th>
                    <th scope="col" className="px-3 py-2 text-right font-medium">大户持仓比</th>
                    <th scope="col" className="px-3 py-2 text-right font-medium">全市场账户比</th>
                    <th scope="col" className="px-3 py-2 text-right font-medium">资金费率均值</th>
                    <th scope="col" className="px-3 py-2 text-right font-medium">收盘价</th>
                    <th scope="col" className="px-3 py-2 text-right font-medium">覆盖</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {oi.latestRows.map((row) => (
                    <tr key={row.asset}>
                      <th scope="row" className="whitespace-nowrap px-3 py-2 font-medium">{row.asset}</th>
                      <td className="whitespace-nowrap px-3 py-2 tabular-nums">{row.trade_date}</td>
                      <td className="whitespace-nowrap px-3 py-2 text-right tabular-nums">{row.oi_notional_usd == null ? "—" : formatNumber(row.oi_notional_usd, 0)}</td>
                      <td className="whitespace-nowrap px-3 py-2 text-right tabular-nums">{row.oi_contracts == null ? "—" : formatNumber(row.oi_contracts, 0)}</td>
                      <td className="whitespace-nowrap px-3 py-2 text-right tabular-nums">{formatUpt(row.top_account_ratio)}</td>
                      <td className="whitespace-nowrap px-3 py-2 text-right tabular-nums">{formatUpt(row.top_position_ratio)}</td>
                      <td className="whitespace-nowrap px-3 py-2 text-right tabular-nums">{formatUpt(row.long_short_account_ratio)}</td>
                      <td className="whitespace-nowrap px-3 py-2 text-right tabular-nums">{(() => { const pct = fundingRateToPct(row.funding_rate_avg); return pct == null ? "—" : formatNumber(pct, 4) + "%"; })()}</td>
                      <td className="whitespace-nowrap px-3 py-2 text-right tabular-nums">{row.close_price == null ? "—" : formatNumber(row.close_price, 2)}</td>
                      <td className="whitespace-nowrap px-3 py-2 text-right tabular-nums">{row.coverage_ratio == null ? "—" : formatNumber(row.coverage_ratio * 100, 1) + "%"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="text-[11px] leading-relaxed text-muted-foreground">
              口径：BTC / ETH 来自 Binance Vision 日频 metrics（complete=true；缺失字段为 —，不估算）；BINANCE_TOTAL 为 bp_crypto_futures_snapshot_5m 每 UTC 日 22:00 后每合约最后一条 oi_notional 之和（oi_contracts 恒 —，不同币种张数不可相加）；coverage_ratio = 当日在覆盖合约数 / 活跃合约总数。来源 bp_crypto_oi_daily（method_version crypto_oi_daily_v1）。
            </p>
          </>
        )}
      </section>

      <section id="duo-factors" className="scroll-mt-24 space-y-4">
        <header className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-xl font-semibold tracking-tight sm:text-2xl">因子前瞻 IC / ICIR</h2>
            <span className="rounded-full border border-sky-500/30 bg-sky-500/10 px-2 py-0.5 text-[11px] font-medium text-sky-700 dark:text-sky-300">已审批发布视图 · 非预测</span>
          </div>
          <p className="max-w-3xl text-sm leading-relaxed text-muted-foreground">
            Binance 大户多空比、OI 日变化率与资金费率对未来 3 / 7 / 14 / 30 UTC 日收益的因果 Rank IC / ICIR（非重叠样本、按半年度分块）。公开读取只走 bp_crypto_ic_published；未发布时仅展示研究状态。
          </p>
        </header>
        {icStatus === "error" ? (
          <div role="alert" className="rounded-xl border border-border bg-card p-5 text-sm">
            <h3 className="font-semibold text-foreground">因子 IC 数据暂不可用（读取失败）</h3>
            <p className="mt-1.5 leading-relaxed text-muted-foreground">
              读取已发布视图 bp_crypto_ic_published 时出错，这不代表尚未发布；接口恢复后将照常展示已审批记录。
            </p>
            <a
              href="/crypto"
              className="mt-3 inline-flex min-h-9 items-center rounded-lg border border-border px-3 text-xs font-medium text-foreground transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500/40"
            >
              重新加载
            </a>
          </div>
        ) : icPublished.rows.length === 0 ? (
          <div className="rounded-xl border border-border bg-card p-5 text-sm">
            <h3 className="font-semibold text-foreground">研究阶段 · 尚未发布</h3>
            <p className="mt-1.5 leading-relaxed text-muted-foreground">
              bp_crypto_ic_published 目前为空：研究表 bp_crypto_factor_ic_daily 仅在后台研究使用，只有通过复核（is_published=true 且标签成熟 label_matured_at ≤ 当日）的因子记录才会在此公开。未发布时不展示、也不回退任何研究表数值。
            </p>
            <ul className="mt-3 space-y-1 text-xs text-muted-foreground">
              <li>· 因子：大户多空账户比 top_account_ratio、大户多空持仓比 top_position_ratio、OI 日变化率 oi_change_1d、资金费率 funding_rate</li>
              <li>· 前瞻收益：close(t+h)/close(t) − 1，h ∈ {"{3,7,14,30}"} UTC 自然日；样本非重叠（相邻样本间隔 ≥ h），窗口 730 天、至少 8 个样本</li>
              <li>· ICIR：按标签成熟日所在半年度分块（每块 ≥ 4 个样本、≥ 2 块）；t 检验针对 Rank IC（df = n−2，双侧）</li>
            </ul>
          </div>
        ) : (
          <>
            <p className="text-xs text-muted-foreground">
              发布截至 {icPublished.as_of ?? "—"} · 最新 as_of 快照 · 共 {icPublished.rows.length} 条（仅 bp_crypto_ic_published 中已审批且标签成熟的记录）
            </p>
            <div className="overflow-x-auto rounded-xl border border-border bg-card">
              <table className="w-full min-w-[820px] text-left text-xs">
                <thead className="border-b border-border bg-muted/40 text-muted-foreground">
                  <tr>
                    <th scope="col" className="px-3 py-2 font-medium">资产</th>
                    <th scope="col" className="px-3 py-2 font-medium">因子</th>
                    <th scope="col" className="px-3 py-2 text-right font-medium">期限</th>
                    <th scope="col" className="px-3 py-2 text-right font-medium">Rank IC</th>
                    <th scope="col" className="px-3 py-2 text-right font-medium">Pearson IC</th>
                    <th scope="col" className="px-3 py-2 text-right font-medium">ICIR</th>
                    <th scope="col" className="px-3 py-2 text-right font-medium">t</th>
                    <th scope="col" className="px-3 py-2 text-right font-medium">p</th>
                    <th scope="col" className="px-3 py-2 text-right font-medium">样本</th>
                    <th scope="col" className="px-3 py-2 text-right font-medium">标签成熟日</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {icPublished.rows.map((row) => (
                    <tr key={row.asset + ":" + row.factor_name + ":" + row.horizon_days}>
                      <th scope="row" className="whitespace-nowrap px-3 py-2 font-medium">{row.asset}</th>
                      <td className="whitespace-nowrap px-3 py-2">{IC_FACTOR_LABELS[row.factor_name] ?? row.factor_name}</td>
                      <td className="whitespace-nowrap px-3 py-2 text-right tabular-nums">{row.horizon_days}D</td>
                      <td className="whitespace-nowrap px-3 py-2 text-right tabular-nums">{formatSigned(row.rank_ic, 3)}</td>
                      <td className="whitespace-nowrap px-3 py-2 text-right tabular-nums">{formatSigned(row.pearson_ic, 3)}</td>
                      <td className="whitespace-nowrap px-3 py-2 text-right tabular-nums">{formatSigned(row.icir, 2)}</td>
                      <td className="whitespace-nowrap px-3 py-2 text-right tabular-nums">{formatSigned(row.t_stat, 2)}</td>
                      <td className="whitespace-nowrap px-3 py-2 text-right tabular-nums">{row.p_value == null ? "—" : formatNumber(row.p_value, 4)}</td>
                      <td className="whitespace-nowrap px-3 py-2 text-right tabular-nums">{row.sample_n ?? "—"}</td>
                      <td className="whitespace-nowrap px-3 py-2 text-right tabular-nums">{row.label_matured_at ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="space-y-1.5 rounded-xl border border-border bg-muted/30 p-4 text-xs leading-relaxed text-muted-foreground">
              <p className="font-medium text-foreground">方法口径 · bp_ingest.crypto_oi_ic（crypto_oi_daily_v1）</p>
              <p>前瞻收益 = close(t+h)/close(t) − 1，h ∈ {"{3,7,14,30}"} UTC 自然日；非重叠样本（相邻样本间隔 ≥ h），窗口 730 天、至少 8 个样本；ICIR 按标签成熟日所在半年度分块（每块 ≥ 4 个样本、≥ 2 块）。</p>
              <p>t 检验针对 Rank IC（df = n−2，双侧）；标签未成熟或未审批的记录不会公开，不把重叠样本视为独立样本。</p>
            </div>
          </>
        )}
      </section>
    </div>
  );
}
