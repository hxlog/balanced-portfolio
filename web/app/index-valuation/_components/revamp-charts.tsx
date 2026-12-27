"use client";

/**
 * /valuation 首页图表组件（统一走 chart-theme + valuation-chart-model）。
 *
 * - Valuation Band：左轴估值指标、右轴同日指数收盘，hover 同时给出估值/收盘/分位/
 *   均值/中位数与分位或标准差参考线；ECharts 动画 + CrossFade 由父组件控制。
 * - 行业热力：近 3 年 PE 与 PB 分位各半（industryHeatmap），连续色阶，不展示样本只数。
 */
import { useEffect, useMemo, useState, type CSSProperties } from "react";
import { useTheme } from "next-themes";
import { EChart } from "@/components/EChart";
import { getChartTheme } from "@/lib/chart-theme";
import {
  buildValuationPriceOption,
  industryHeatmap,
  scaleColor,
} from "@/lib/valuation-chart-model";
import { cn } from "@/lib/utils";
import type {
  BroadProxyCard,
  HistoryPoint,
  IndexQuoteRow,
  PercentileStats,
  ValuationMetric,
} from "@/lib/valuation-types";
import { PercentileBar, percentileTone } from "./valuation-ui";

export const METRIC_LABEL: Record<ValuationMetric, string> = {
  pe_ttm: "PE",
  pb: "PB",
  dividend_yield_ttm: "股息率",
  erp: "风险溢价",
};

export const METRIC_UNIT: Record<ValuationMetric, string> = {
  pe_ttm: "x",
  pb: "x",
  dividend_yield_ttm: "%",
  erp: "%",
};

export function formatValue(value: number | null, metric: ValuationMetric): string {
  if (value == null) return "—";
  if (metric === "dividend_yield_ttm" || metric === "erp") return value.toFixed(2) + "%";
  return value.toFixed(2);
}

function usePrefersReducedMotion(): boolean {
  const [reduced, setReduced] = useState(false);
  useEffect(() => {
    const media = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    if (!media) return;
    const update = () => setReduced(media.matches);
    update();
    media.addEventListener?.("change", update);
    return () => media.removeEventListener?.("change", update);
  }, []);
  return reduced;
}

/** 代表性宽基卡：最新值 + 真实历史分位 + 迷你分位条。 */
export function ProxyCard({ card }: { card: BroadProxyCard }) {
  const tone = percentileTone(card.pe_percentile);
  return (
    <div className="rounded-xl border border-border bg-card p-4 transition-colors hover:border-foreground/20">
      <div className="flex items-baseline justify-between gap-2">
        <span className="truncate text-sm font-medium">{card.name}</span>
        <span className="font-mono text-xs text-muted-foreground">{card.index_code}</span>
      </div>
      <div className="mt-1.5 flex items-end justify-between gap-2">
        <div>
          <div className="font-mono text-2xl font-semibold leading-none tracking-tight tabular-nums">
            {card.pe == null ? "—" : card.pe.toFixed(2)}
          </div>
          <div className="mt-1 text-xs text-muted-foreground">PE(TTM)</div>
        </div>
        <div className="text-right">
          <div className={cn("font-mono text-sm font-medium tabular-nums", tone)}>
            {card.pe_percentile == null ? "—" : card.pe_percentile.toFixed(1) + "%"}
          </div>
          <div className="mt-0.5 text-xs text-muted-foreground">PE 分位</div>
        </div>
      </div>
      <div className="mt-2">
        <PercentileBar value={card.pe_percentile} showLabels={false} />
      </div>
      <div className="mt-2 flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 text-xs text-muted-foreground">
        <span>
          PB{" "}
          <b className="font-mono font-medium text-foreground tabular-nums">
            {card.pb == null ? "—" : card.pb.toFixed(2)}
          </b>
          <span className="ml-1 font-mono">
            ({card.pb_percentile == null ? "—" : card.pb_percentile.toFixed(0) + "%"})
          </span>
        </span>
        <span>
          股息{" "}
          <b className="font-mono font-medium text-foreground tabular-nums">
            {card.dividend_yield_pct == null ? "—" : card.dividend_yield_pct.toFixed(2) + "%"}
          </b>
        </span>
      </div>
    </div>
  );
}

export type BandMode = "pct" | "sd";

/**
 * 估值 × 收盘双轴 Band 图。
 *
 * `series` 可携带同日 `close`（/bands 与 /history 都返回），由
 * `buildValuationPriceOption` 按同一交易日对齐右轴；缺失日期保留空值、不补前值。
 */
export function PeBandChart({
  series,
  stats,
  metric,
  mode,
  sigma,
  showBandArea = true,
  height = 300,
  style,
  priceSeries: priceSeriesProp,
}: {
  series: HistoryPoint[];
  stats: PercentileStats | null;
  metric: ValuationMetric;
  mode: BandMode;
  sigma: number;
  showBandArea?: boolean;
  height?: number;
  style?: CSSProperties;
  priceSeries?: ReadonlyArray<{ trade_date: string; close: number }>;
}) {
  const { resolvedTheme } = useTheme();
  const theme = getChartTheme(resolvedTheme === "dark");
  const reduceMotion = usePrefersReducedMotion();
  const priceSeries = useMemo(() => {
    const closes = new Map<string, number>();
    for (const point of priceSeriesProp ?? []) {
      if (point.trade_date && Number.isFinite(point.close) && point.close > 0) {
        closes.set(point.trade_date, point.close);
      }
    }
    for (const point of series) {
      if (point.trade_date && point.close != null && Number.isFinite(point.close) && point.close > 0) {
        closes.set(point.trade_date, point.close);
      }
    }
    return [...closes].map(([trade_date, close]) => ({ trade_date, close }));
  }, [series, priceSeriesProp]);
  const option = useMemo(
    () =>
      buildValuationPriceOption({
        series: series.map((point) => ({ trade_date: point.trade_date, value: point.value })),
        priceSeries,
        stats,
        metricLabel: METRIC_LABEL[metric],
        unit: METRIC_UNIT[metric],
        mode,
        sigma,
        showBandArea,
        theme,
        animate: !reduceMotion,
      }),
    [series, priceSeries, stats, metric, mode, sigma, showBandArea, theme, reduceMotion],
  );

  return <EChart option={option} style={style || { height, width: "100%" }} />;
}

/** 在饱和色块上选可读文字色（深色字/白字二选一）。 */
function readableInk(color: string): string {
  const hex = color.replace("#", "");
  if (hex.length !== 6) return "currentColor";
  const r = parseInt(hex.slice(0, 2), 16);
  const g = parseInt(hex.slice(2, 4), 16);
  const b = parseInt(hex.slice(4, 6), 16);
  const luminance = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
  return luminance > 0.62 ? "#111111" : "#FFFFFF";
}

/**
 * 行业估值热力块：近 3 年 PE 分位与 PB 分位各占一半（仅两项齐全的指数参与），
 * 连续绿→黄→红渐变；不展示「多少只」。悬停 title 给出细分项。
 */
export function IndustryHeatmap({ rows }: { rows: IndexQuoteRow[] }) {
  const { resolvedTheme } = useTheme();
  const theme = getChartTheme(resolvedTheme === "dark");
  const cells = useMemo(
    () =>
      industryHeatmap(rows).flatMap((cell) =>
        cell.score == null || cell.n <= 0 || cell.pe == null || cell.pb == null
          ? []
          : [{ ...cell, score: cell.score, pe: cell.pe, pb: cell.pb }],
      ),
    [rows],
  );

  if (cells.length === 0) {
    return (
      <div className="flex min-h-[200px] items-center justify-center rounded-lg border border-dashed border-border p-6 text-center text-xs text-muted-foreground">
        行业 3 年 PE / PB 分位数据准备中
      </div>
    );
  }

  const gradient = `linear-gradient(90deg, ${[0, 25, 50, 75, 100]
    .map((value) => scaleColor(value, theme))
    .join(", ")})`;

  return (
    <div className="flex h-full flex-col">
      <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-3">
        {cells.map((cell) => {
          const background = scaleColor(cell.score, theme);
          return (
            <div
              key={cell.industry}
              title={
                cell.industry +
                " · 3 年 PE 分位 " +
                cell.pe.toFixed(1) +
                "% · PB 分位 " +
                cell.pb.toFixed(1) +
                "% · 综合 " +
                cell.score.toFixed(1) +
                "%"
              }
              className="min-w-0 rounded-lg border border-transparent px-2.5 py-2 transition-colors hover:border-foreground/25"
              style={{ backgroundColor: background, color: readableInk(background) }}
            >
              <div className="truncate text-xs font-medium opacity-90">{cell.industry}</div>
              <div className="mt-0.5 font-mono text-lg font-semibold leading-tight tabular-nums">
                {cell.score.toFixed(0)}
                <span className="text-xs font-normal opacity-80">%</span>
              </div>
            </div>
          );
        })}
      </div>
      <div className="mt-auto flex items-center gap-2 pt-3 text-xs text-muted-foreground">
        <span>便宜</span>
        <span
          className="h-1.5 flex-1 rounded-full"
          style={{ background: gradient }}
          aria-hidden="true"
        />
        <span>贵</span>
      </div>
    </div>
  );
}
