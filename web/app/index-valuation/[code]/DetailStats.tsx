"use client";

/**
 * 详情页「描述统计」与「基金对比」模块（v3）。
 *
 * - 描述统计：日收益率分布 + 年化波动率 / Beta / Pearson / Spearman，基准可切换（默认沪深300）。
 * - 基金对比：勾选最多 5 只基金、自定义区间（默认年初至今），对比收益/波动/回撤/跟踪误差/信息比率。
 */
import { useEffect, useMemo, useState } from "react";
import { useTheme } from "next-themes";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { EChart } from "@/components/EChart";
import { getChartTheme, withAlpha } from "@/lib/chart-theme";
import {
  buildReturnDistribution,
  formatSharePercent,
} from "@/lib/return-bins";
import { cn } from "@/lib/utils";
import type { DetailTrackerFund } from "@/lib/valuation-detail-types";

const BENCHMARK_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: "000300", label: "沪深300" },
  { value: "000905", label: "中证500" },
  { value: "000016", label: "上证50" },
  { value: "000852", label: "中证1000" },
  { value: "000510", label: "中证A500" },
];

const HTML_ESCAPE: Record<string, string> = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
};

function escapeHtml(value: string): string {
  return value.replace(/[&<>"']/g, (character) => HTML_ESCAPE[character] ?? character);
}

interface BenchmarkStats {
  as_of: string;
  benchmark_code: string;
  benchmark_name: string;
  n_obs: number;
  ann_vol: number;
  beta: number | null;
  pearson: number | null;
  spearman: number | null;
  mean_daily_pct: number | null;
  std_daily_pct: number | null;
  skew: number | null;
  kurtosis: number | null;
  /** 端点原始单位：bin 为百分数点，count 为观测日数。 */
  histogram?: unknown;
  /** 基准同窗口/公共 bins 的日收益分布；缺失时只画本指数单系列。 */
  benchmark_histogram?: unknown;
}

interface LoadedStats {
  benchmark: string;
  data: BenchmarkStats;
}

function fmt(value: number | null | undefined, digits = 2, suffix = "") {
  return typeof value === "number" && Number.isFinite(value)
    ? value.toFixed(digits) + suffix
    : "—";
}

function formatCount(value: number | null | undefined): string {
  return typeof value === "number" && Number.isInteger(value) && value >= 0
    ? String(value)
    : "—";
}

export function DetailStats({ indexCode }: { indexCode: string }) {
  const { resolvedTheme } = useTheme();
  const isDark = resolvedTheme === "dark";
  const theme = getChartTheme(isDark);
  // 与 /dashboard 直方图同源：索引 = palette[0]（sky），基准 = palette[2]（琥珀）。
  const palette = { index: theme.palette[0], benchmark: theme.palette[2] };
  const indexFill = withAlpha(palette.index, isDark ? 0.36 : 0.34);
  const benchmarkFill = withAlpha(palette.benchmark, isDark ? 0.22 : 0.2);

  const [benchmark, setBenchmark] = useState("000300");
  const [loaded, setLoaded] = useState<LoadedStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    const params = new URLSearchParams({ benchmark });

    setLoading(true);
    setLoadError(false);

    const run = async () => {
      try {
        const response = await fetch(
          `/api/valuation/${encodeURIComponent(indexCode)}/benchmark-stats?${params.toString()}`,
          { signal: controller.signal },
        );
        if (!response.ok) throw new Error("benchmark stats request failed");

        const payload: unknown = await response.json();
        if (controller.signal.aborted) return;

        let data: BenchmarkStats | null = null;
        if (payload && typeof payload === "object" && "data" in payload) {
          const rawData = (payload as { data?: unknown }).data;
          if (rawData && typeof rawData === "object" && !Array.isArray(rawData)) {
            data = rawData as BenchmarkStats;
          }
        }

        setLoaded(data ? { benchmark, data } : null);
      } catch {
        if (controller.signal.aborted) return;
        setLoaded(null);
        setLoadError(true);
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    };

    void run();
    return () => controller.abort();
  }, [benchmark, indexCode]);

  const stats = loaded && loaded.benchmark === benchmark ? loaded.data : null;
  const isLoading =
    loading || (loaded != null && loaded.benchmark !== benchmark);
  const benchmarkName =
    typeof stats?.benchmark_name === "string" && stats.benchmark_name.trim()
      ? stats.benchmark_name.trim()
      : "基准";

  const distribution = useMemo(
    () => buildReturnDistribution(stats?.histogram, stats?.benchmark_histogram),
    [stats],
  );

  const option = useMemo(() => {
    const bins = distribution.bins;
    const xLabels = bins.map((item) => item.label);
    const indexData = bins.map((item) => item.indexPct);
    const benchmarkData = distribution.hasBenchmark
      ? bins.map((item) => item.benchmarkPct)
      : bins.map(() => null);

    const tooltipFormatter = (params: unknown): string => {
      const list = Array.isArray(params) ? params : [params];
      const first = list[0] as
        | { dataIndex?: unknown; axisValue?: unknown }
        | undefined;

      let dataIndex =
        typeof first?.dataIndex === "number" ? first.dataIndex : -1;
      if (dataIndex < 0 && typeof first?.axisValue === "string") {
        dataIndex = xLabels.indexOf(first.axisValue);
      }

      const binData = bins[dataIndex];
      if (!binData) return "";

      const intervalTitle = escapeHtml(binData.rangeLabel);
      if (binData.indexCount == null && binData.benchmarkCount == null) {
        return `<div style="font-size:11px;line-height:1.5">
          <div style="margin-bottom:3px;color:${theme.subtext}">区间 ${intervalTitle}</div>
          <div style="color:${theme.subtext}">该区间无可用观测</div>
        </div>`;
      }

      const seriesRow = (
        name: string,
        borderColor: string,
        fillColor: string,
        pct: number | null,
        count: number | null,
      ) => {
        const valueText = `密度 ${formatSharePercent(pct)} · ${
          count == null ? "—" : `${count} 日`
        }`;
        return `<div style="display:flex;align-items:center;gap:6px;margin-top:3px;color:${theme.text}">
          <span style="display:inline-block;flex:0 0 auto;width:8px;height:8px;border-radius:2px;background:${fillColor};border:1px solid ${borderColor}"></span>
          <span style="flex:1 1 auto;max-width:120px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escapeHtml(name)}</span>
          <span style="white-space:nowrap;font-variant-numeric:tabular-nums">${escapeHtml(valueText)}</span>
        </div>`;
      };

      return `<div style="min-width:150px;font-size:11px;line-height:1.5">
        <div style="margin-bottom:4px;color:${theme.subtext}">区间 ${intervalTitle}</div>
        ${seriesRow("本指数", palette.index, indexFill, binData.indexPct, binData.indexCount)}
        ${
          distribution.hasBenchmark
            ? seriesRow(
                benchmarkName,
                palette.benchmark,
                benchmarkFill,
                binData.benchmarkPct,
                binData.benchmarkCount,
              )
            : ""
        }
      </div>`;
    };

    return {
      animation: false,
      animationDuration: 0,
      aria: {
        enabled: true,
        label: {
          description: `日收益率分布：本指数 ${distribution.totalIndex} 日${
            distribution.hasBenchmark
              ? `，${benchmarkName} ${distribution.totalBenchmark} 日`
              : ""
          }，柱高按有效样本归一化。`,
        },
      },
      grid: {
        left: 8,
        right: 12,
        top: 30,
        bottom: 38,
        containLabel: true,
      },
      tooltip: {
        trigger: "axis",
        triggerOn: "mousemove|click",
        confine: true,
        transitionDuration: 0,
        axisPointer: {
          type: "shadow",
          shadowStyle: { color: withAlpha(theme.text, 0.055) },
        },
        backgroundColor: theme.tooltipBg,
        borderColor: theme.tooltipBorder,
        borderWidth: 1,
        padding: [8, 10],
        textStyle: { color: theme.text, fontSize: 11 },
        extraCssText: "border-radius:10px;",
        formatter: tooltipFormatter,
      },
      xAxis: {
        type: "category",
        data: xLabels,
        boundaryGap: true,
        axisLine: { lineStyle: { color: theme.axisLine } },
        axisTick: { show: false },
        axisLabel: {
          color: theme.subtext,
          fontSize: 10,
          margin: 8,
          hideOverlap: true,
          interval: "auto",
          showMinLabel: true,
          showMaxLabel: true,
        },
        name: "日收益率（%）",
        nameLocation: "middle",
        nameGap: 26,
        nameTextStyle: { color: theme.subtext, fontSize: 10 },
      },
      yAxis: {
        type: "value",
        min: 0,
        name: "密度（%）",
        nameTextStyle: { color: theme.subtext, fontSize: 10, align: "left" },
        nameGap: 10,
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: {
          color: theme.subtext,
          fontSize: 10,
          formatter: "{value}%",
        },
        splitLine: { lineStyle: { color: theme.splitLine } },
      },
      series: [
        {
          id: "return-index",
          name: "本指数",
          type: "bar",
          data: indexData,
          barWidth: "58%",
          barMaxWidth: 34,
          barGap: "-100%",
          barCategoryGap: "28%",
          z: 2,
          itemStyle: {
            color: indexFill,
            borderRadius: [2, 2, 0, 0],
          },
        },
        {
          id: "return-benchmark",
          name: benchmarkName,
          type: "bar",
          data: benchmarkData,
          barWidth: "58%",
          barMaxWidth: 34,
          barGap: "-100%",
          barCategoryGap: "28%",
          z: 3,
          itemStyle: {
            color: benchmarkFill,
            borderColor: palette.benchmark,
            borderWidth: 1,
            borderRadius: [2, 2, 0, 0],
          },
        },
      ],
    };
  }, [
    benchmarkFill,
    benchmarkName,
    distribution,
    indexFill,
    palette.benchmark,
    palette.index,
    theme,
  ]);

  const notes: string[] = [];
  if (distribution.hasIndex) {
    if (distribution.invalidIndex > 0) {
      notes.push(`已忽略本指数异常分箱 ${distribution.invalidIndex} 项`);
    }
    if (distribution.invalidBenchmark > 0) {
      notes.push(`已忽略基准异常分箱 ${distribution.invalidBenchmark} 项`);
    }
    if (distribution.benchmarkStatus === "misaligned") {
      notes.push("基准分箱与指数不一致，未叠加基准分布");
    } else if (distribution.benchmarkStatus === "invalid") {
      notes.push("基准直方图数据异常，未叠加基准分布");
    } else if (distribution.benchmarkStatus === "missing") {
      notes.push("基准分布暂缺，仅显示本指数");
    }
  }

  const emptyMessage = loadError
    ? "统计数据加载失败，请稍后重试"
    : distribution.invalidIndex > 0
      ? "直方图数据异常，暂无可展示分箱"
      : "暂无足够行情数据";

  return (
    <section
      className="rounded-xl border border-border bg-card p-4 sm:p-5"
      aria-busy={isLoading}
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span
              aria-hidden="true"
              className="h-1.5 w-1.5 shrink-0 rounded-full bg-sky-500 dark:bg-sky-300"
            />
            <h2 className="text-base font-semibold tracking-tight text-foreground">
              描述统计 · 日收益率分布
            </h2>
          </div>
          <p className="mt-1 text-xs leading-5 text-muted-foreground">
            基准可切换 · 近 1 年日收益 · 同区间公共分箱 · 样本{" "}
            <span className="font-mono tabular-nums">
              {formatCount(stats?.n_obs)}
            </span>{" "}
            日
            {isLoading ? " · 加载中…" : ""}
          </p>
        </div>

        <label className="flex shrink-0 items-center gap-2">
          <span className="text-[11px] text-muted-foreground">基准</span>
          <select
            value={benchmark}
            onChange={(event) => setBenchmark(event.target.value)}
            aria-label="选择对比基准"
            className="h-8 rounded-md border border-border bg-background px-2 text-xs text-foreground outline-none focus-visible:ring-2 focus-visible:ring-sky-500/40"
          >
            {BENCHMARK_OPTIONS.map((item) => (
              <option key={item.value} value={item.value}>
                vs {item.label}
              </option>
            ))}
          </select>
        </label>
      </div>

      <div className="mt-4 grid grid-cols-2 gap-2.5 sm:grid-cols-4">
        {[
          { label: "年化波动率", value: fmt(stats?.ann_vol, 2, "%") },
          { label: "Beta", value: fmt(stats?.beta, 3) },
          { label: "Pearson 相关", value: fmt(stats?.pearson, 3) },
          { label: "Spearman 相关", value: fmt(stats?.spearman, 3) },
        ].map((item) => (
          <div
            key={item.label}
            className="rounded-lg border border-border/80 bg-muted/30 px-3 py-2.5"
          >
            <div className="text-[11px] font-medium text-muted-foreground">
              {item.label}
            </div>
            <div className="mt-1 font-mono text-sm font-semibold tabular-nums text-foreground">
              {item.value}
            </div>
          </div>
        ))}
      </div>

      <div className="mt-4">
        {distribution.hasIndex ? (
          <>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-[11px] text-muted-foreground">
              <span className="inline-flex items-center gap-1.5">
                <span
                  aria-hidden="true"
                  className="inline-block h-2.5 w-3 rounded-[2px] border"
                  style={{
                    backgroundColor: indexFill,
                    borderColor: palette.index,
                  }}
                />
                <span className="font-medium text-foreground">本指数</span>
                <span className="font-mono tabular-nums">
                  N={distribution.totalIndex} 日
                </span>
              </span>

              {distribution.hasBenchmark ? (
                <span className="inline-flex items-center gap-1.5">
                  <span
                    aria-hidden="true"
                    className="inline-block h-2.5 w-3 rounded-[2px] border"
                    style={{
                      backgroundColor: benchmarkFill,
                      borderColor: palette.benchmark,
                    }}
                  />
                  <span className="max-w-[11rem] truncate font-medium text-foreground">
                    {benchmarkName}
                  </span>
                  <span className="font-mono tabular-nums">
                    N={distribution.totalBenchmark} 日
                  </span>
                </span>
              ) : null}
            </div>

            <EChart
              option={option}
              style={{ height: 250, width: "100%" }}
            />

            {notes.length > 0 ? (
              <p className="mt-1 text-[11px] leading-5 text-muted-foreground">
                {notes.join("；")}。
              </p>
            ) : null}
          </>
        ) : (
          <div className="flex h-[250px] items-center justify-center rounded-lg border border-dashed border-border bg-muted/20 px-4 text-center text-xs text-muted-foreground">
            {isLoading ? "加载中…" : emptyMessage}
          </div>
        )}
      </div>

      {stats ? (
        <p className="mt-2 text-[11px] leading-5 text-muted-foreground">
          偏度{" "}
          <span className="font-mono tabular-nums">
            {fmt(stats.skew, 2)}
          </span>{" "}
          · 峰度{" "}
          <span className="font-mono tabular-nums">
            {fmt(stats.kurtosis, 2)}
          </span>{" "}
          · 日均{" "}
          <span className="font-mono tabular-nums">
            {fmt(stats.mean_daily_pct, 3, "%")}
          </span>{" "}
          · 日波动{" "}
          <span className="font-mono tabular-nums">
            {fmt(stats.std_daily_pct, 3, "%")}
          </span>
          （未扣无风险利率）
        </p>
      ) : null}
    </section>
  );
}

interface CompareItem {
  fund_code: string;
  name: string | null;
  total_return_pct: number;
  ann_return_pct: number | null;
  ann_vol_pct: number;
  max_dd_pct: number;
  tracking_error_pct: number | null;
  info_ratio: number | null;
  excess_return_pct: number | null;
  n_obs: number;
}

export function CompareFundsDialog({
  funds,
  benchmark,
}: {
  funds: DetailTrackerFund[];
  benchmark: string;
}) {
  const [open, setOpen] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [rows, setRows] = useState<CompareItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const toggle = (code: string) => {
    setSelected((current) => {
      if (current.includes(code)) return current.filter((item) => item !== code);
      if (current.length >= 5) return current;
      return [...current, code];
    });
  };

  const compare = async () => {
    if (selected.length < 2) {
      setError("请至少选择 2 只基金");
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const params = new URLSearchParams({ codes: selected.join(","), benchmark });
      if (start) params.set("start", start);
      if (end) params.set("end", end);
      const response = await fetch("/api/valuation/funds/compare?" + params.toString());
      if (!response.ok) throw new Error("请求失败");
      const payload = await response.json();
      setRows((payload?.items ?? []) as CompareItem[]);
    } catch {
      setError("对比数据获取失败，请稍后重试");
    } finally {
      setLoading(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button variant="outline" size="sm" className="h-8 text-xs">
          基金对比
        </Button>
      </DialogTrigger>
      <DialogContent className="max-w-4xl">
        <DialogHeader>
          <DialogTitle>基金对比</DialogTitle>
          <DialogDescription>
            最多选择 5 只基金；默认区间为年初至今，可自定义起止日期；基准 {benchmark}。
          </DialogDescription>
        </DialogHeader>
        <div className="max-h-44 space-y-1 overflow-auto rounded-lg border border-border p-2">
          {funds.map((fund) => (
            <label key={fund.fund_code} className="flex cursor-pointer items-center gap-2 rounded px-1.5 py-1 text-xs hover:bg-muted">
              <input
                type="checkbox"
                checked={selected.includes(fund.fund_code)}
                onChange={() => toggle(fund.fund_code)}
                className="size-3.5"
              />
              <span className="font-mono text-muted-foreground">{fund.fund_code}</span>
              <span className="truncate">{fund.name}</span>
            </label>
          ))}
        </div>
        <div className="flex flex-wrap items-end gap-2">
          <label className="text-[11px] text-muted-foreground">
            开始
            <Input type="date" value={start} onChange={(event) => setStart(event.target.value)} className="mt-1 h-8 w-36 text-xs" />
          </label>
          <label className="text-[11px] text-muted-foreground">
            结束
            <Input type="date" value={end} onChange={(event) => setEnd(event.target.value)} className="mt-1 h-8 w-36 text-xs" />
          </label>
          <Button size="sm" className="h-8 text-xs" onClick={compare} disabled={loading}>
            {loading ? "计算中…" : "开始对比"}
          </Button>
          <span className="text-[11px] text-muted-foreground">已选 {selected.length}/5</span>
        </div>
        {error ? <p className="text-xs text-down">{error}</p> : null}
        {rows.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[760px] border-collapse text-[11px]">
              <thead>
                <tr className="border-b border-border text-muted-foreground">
                  <th className="py-1.5 text-left font-medium">基金</th>
                  <th className="py-1.5 text-right font-medium">区间收益</th>
                  <th className="py-1.5 text-right font-medium">年化收益</th>
                  <th className="py-1.5 text-right font-medium">年化波动</th>
                  <th className="py-1.5 text-right font-medium">最大回撤</th>
                  <th className="py-1.5 text-right font-medium">跟踪误差</th>
                  <th className="py-1.5 text-right font-medium">信息比率</th>
                  <th className="py-1.5 text-right font-medium">超额收益</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr key={row.fund_code} className="border-b border-border/50 last:border-0">
                    <td className="py-1.5">
                      <span className="font-mono text-muted-foreground">{row.fund_code}</span> {row.name}
                    </td>
                    {[
                      { value: row.total_return_pct, digits: 2, suffix: "%" },
                      { value: row.ann_return_pct, digits: 2, suffix: "%" },
                      { value: row.ann_vol_pct, digits: 2, suffix: "%" },
                      { value: row.max_dd_pct, digits: 2, suffix: "%" },
                      { value: row.tracking_error_pct, digits: 2, suffix: "%" },
                      { value: row.info_ratio, digits: 2, suffix: "" },
                      { value: row.excess_return_pct, digits: 2, suffix: "%" },
                    ].map((cell, cellIndex) => (
                      <td
                        key={cellIndex}
                        className={cn(
                          "py-1.5 text-right font-mono tabular-nums",
                          cellIndex === 0 || cellIndex === 1
                            ? (cell.value ?? 0) >= 0
                              ? "text-up"
                              : "text-down"
                            : "",
                        )}
                      >
                        {cell.value == null ? "—" : cell.value.toFixed(cell.digits) + cell.suffix}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="mt-2 text-[10px] text-muted-foreground">
              区间：{start || "年初"} ~ {end || "今天"}；跟踪误差/信息比率基于与基准 {benchmark} 的日收益差计算。
            </p>
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
