"use client";

import { useMemo, useState } from "react";
import { AlertTriangle, Loader2 } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { EChart } from "@/components/EChart";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { formatDateCN } from "@/lib/asset-range";
import { getChartTheme, withAlpha, type ChartTheme } from "@/lib/chart-theme";
import {
  stressWindowsFromMetrics,
  type BasketStressWindow,
} from "@/lib/basket-latest-result";
import {
  basketNavLegend,
  basketNavSeriesFlags,
  basketWeightRows,
  formatPct,
  formatRatio,
  formatSignedPct,
} from "@/lib/basket-format";
import type {
  BasketBacktestResult,
  BasketRebalanceEvent,
  BasketWeight,
} from "@/lib/basket-types";
import { cn } from "@/lib/utils";

export function BasketErrorPanel({ message }: { message: string }) {
  return (
    <div
      role="alert"
      className="flex gap-2 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive"
    >
      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
      <span className="min-w-0 break-words">{message}</span>
    </div>
  );
}

function Pulse({ className }: { className?: string }) {
  return <div className={cn("animate-pulse rounded-md bg-muted/70", className)} />;
}

function hasFinite(value: number | null | undefined): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function resolveAssetName(
  symbol: string,
  nameByKey: ReadonlyMap<string, string>,
): string {
  const direct = nameByKey.get(symbol);
  if (direct) return direct;
  const base = symbol.includes("@") ? symbol.split("@")[0] : symbol;
  const prefixed = nameByKey.get(base);
  if (prefixed) return prefixed;
  for (const [key, value] of nameByKey) {
    if (key === base || key.startsWith(`${base}@`)) return value;
  }
  return symbol;
}

function SignedBar({
  value,
  maxAbs,
  upColor,
  downColor,
}: {
  value: number;
  maxAbs: number;
  upColor: string;
  downColor: string;
}) {
  const width = maxAbs > 0 ? Math.min(50, (Math.abs(value) / maxAbs) * 50) : 0;
  const safeWidth = width > 0 ? Math.max(width, 0.6) : 0;
  const color = value > 0 ? upColor : value < 0 ? downColor : "transparent";
  return (
    <div
      className="relative h-2 overflow-hidden rounded-full bg-muted/70"
      aria-hidden="true"
    >
      <div className="absolute inset-y-0 left-1/2 w-px -translate-x-1/2 bg-border" />
      {safeWidth > 0 ? (
        <div
          className="absolute inset-y-0 rounded-full"
          style={
            value >= 0
              ? { left: "50%", width: `${safeWidth}%`, backgroundColor: color }
              : { right: "50%", width: `${safeWidth}%`, backgroundColor: color }
          }
        />
      ) : null}
    </div>
  );
}

function StressBarRow({
  label,
  code,
  value,
  maxAbs,
  upColor,
  downColor,
  emphasis = false,
}: {
  label: string;
  code?: string;
  value: number;
  maxAbs: number;
  upColor: string;
  downColor: string;
  emphasis?: boolean;
}) {
  return (
    <div className="space-y-1">
      <div className="flex items-baseline justify-between gap-2 text-xs">
        <span
          className={cn(
            "min-w-0 truncate",
            emphasis ? "font-medium text-foreground" : "text-muted-foreground",
          )}
          title={label}
        >
          {label}
          {code ? (
            <span className="ml-1.5 font-mono text-[10px] text-muted-foreground/80">
              {code}
            </span>
          ) : null}
        </span>
        <span
          className={cn(
            "shrink-0 font-mono tabular-nums",
            value > 0
              ? "text-up"
              : value < 0
                ? "text-down"
                : "text-muted-foreground",
            emphasis && "font-medium",
          )}
        >
          {formatSignedPct(value / 100, 2)}
        </span>
      </div>
      <SignedBar
        value={value}
        maxAbs={maxAbs}
        upColor={upColor}
        downColor={downColor}
      />
    </div>
  );
}

function BasketStressAttribution({
  windows,
  nameByKey,
  theme,
}: {
  windows: BasketStressWindow[];
  nameByKey: ReadonlyMap<string, string>;
  theme: ChartTheme;
}) {
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      {windows.map((window, index) => {
        const sorted = [...window.contributions].sort(
          (a, b) => Math.abs(b.contribution_pct) - Math.abs(a.contribution_pct),
        );
        const visible = sorted.length > 6 ? sorted.slice(0, 6) : sorted;
        const rest = sorted.length > 6 ? sorted.slice(6) : [];
        const assetSum = sorted.reduce(
          (sum, row) => sum + row.contribution_pct,
          0,
        );
        const fee = window.fee_pct;
        const residual = window.residual_pct;
        const total = assetSum + (fee ?? 0) + (residual ?? 0);
        const maxAbs = Math.max(
          0.01,
          ...sorted.map((row) => Math.abs(row.contribution_pct)),
          Math.abs(fee ?? 0),
          Math.abs(residual ?? 0),
        );
        const dateRange =
          window.start_date || window.end_date
            ? `${window.start_date || "—"} ~ ${window.end_date || "—"}`
            : null;
        const renderRows = (rows: typeof sorted) =>
          rows.map((row, rowIndex) => {
            const label = resolveAssetName(row.symbol, nameByKey);
            return (
              <StressBarRow
                key={`${row.symbol}-${rowIndex}`}
                label={label}
                code={label !== row.symbol ? row.symbol : undefined}
                value={row.contribution_pct}
                maxAbs={maxAbs}
                upColor={theme.up}
                downColor={theme.down}
              />
            );
          });
        return (
          <section
            key={`${window.label}-${window.start_date}-${index}`}
            className="rounded-xl border border-border/80 bg-background/70 p-4"
            aria-label={`压力窗口 ${window.label}`}
          >
            <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
              <div className="min-w-0">
                <h3
                  className="truncate text-sm font-semibold tracking-tight"
                  title={window.label}
                >
                  {window.label}
                </h3>
                {dateRange ? (
                  <p className="mt-0.5 font-mono text-[11px] text-muted-foreground">
                    {dateRange}
                  </p>
                ) : null}
              </div>
              <div className="shrink-0 text-right">
                <div className="text-[11px] text-muted-foreground">区间收益</div>
                <div
                  className={cn(
                    "font-mono text-sm font-semibold tabular-nums",
                    window.return_pct == null
                      ? "text-muted-foreground"
                      : window.return_pct > 0
                        ? "text-up"
                        : window.return_pct < 0
                          ? "text-down"
                          : "",
                  )}
                >
                  {window.return_pct == null
                    ? "—"
                    : formatSignedPct(window.return_pct / 100, 2)}
                </div>
              </div>
            </div>
            {visible.length > 0 ? (
              <div className="space-y-2.5">{renderRows(visible)}</div>
            ) : (
              <p className="rounded-lg border border-dashed border-border px-3 py-3 text-xs text-muted-foreground">
                该窗口未返回逐项资产贡献。
              </p>
            )}
            {rest.length > 0 ? (
              <details className="mt-2 rounded-lg border border-border/70 bg-card/60 px-3 py-2">
                <summary className="cursor-pointer select-none text-xs text-muted-foreground">
                  其余 {rest.length} 项
                  <span className="ml-1 font-mono tabular-nums">
                    （合计{" "}
                    {formatSignedPct(
                      rest.reduce(
                        (sum, row) => sum + row.contribution_pct,
                        0,
                      ) / 100,
                      2,
                    )}
                    ）
                  </span>
                </summary>
                <div className="mt-2.5 space-y-2.5">{renderRows(rest)}</div>
              </details>
            ) : null}
            <div className="mt-4 space-y-2 border-t border-border/70 pt-3">
              <StressBarRow
                label="资产贡献合计"
                value={assetSum}
                maxAbs={maxAbs}
                upColor={theme.up}
                downColor={theme.down}
                emphasis
              />
              {fee != null ? (
                <StressBarRow
                  label="费用贡献"
                  value={fee}
                  maxAbs={maxAbs}
                  upColor={theme.up}
                  downColor={theme.down}
                />
              ) : null}
              {residual != null ? (
                <StressBarRow
                  label="残差"
                  value={residual}
                  maxAbs={maxAbs}
                  upColor={theme.up}
                  downColor={theme.down}
                />
              ) : null}
              <div className="border-t border-border/70 pt-2">
                <StressBarRow
                  label="合计"
                  value={total}
                  maxAbs={maxAbs}
                  upColor={theme.up}
                  downColor={theme.down}
                  emphasis
                />
              </div>
              {fee == null || residual == null ? (
                <p className="text-[11px] text-muted-foreground">
                  部分分项未返回，合计仅包含已返回项。
                </p>
              ) : null}
            </div>
          </section>
        );
      })}
    </div>
  );
}

export function BasketResults({
  weights,
  nameByKey,
  assetCount,
  methodShort,
  optimizeLoading,
  optimizeError,
  optimizeDirty,
  backtest,
  backtestLoading,
  backtestError,
  backtestDirty,
  /** 已还原的 latest_result 参数与当前表单不一致（需重新回测才能写回结果）。 */
  backtestParamsStale,
  bandPct,
  isDark,
}: {
  weights: BasketWeight[];
  nameByKey: ReadonlyMap<string, string>;
  assetCount: number;
  methodShort: string;
  optimizeLoading: boolean;
  optimizeError: string | null;
  optimizeDirty: boolean;
  backtest: BasketBacktestResult | null;
  backtestLoading: boolean;
  backtestError: string | null;
  backtestDirty: boolean;
  /** 已还原的 latest_result 参数与当前表单不一致（需重新回测才能写回结果）。 */
  backtestParamsStale: boolean;
  bandPct: number;
  isDark: boolean;
}) {
  const theme = useMemo(() => getChartTheme(isDark), [isDark]);
  const [rebalanceDetail, setRebalanceDetail] = useState<BasketRebalanceEvent | null>(null);
  const rows = useMemo(
    () => basketWeightRows(weights, nameByKey, isDark),
    [weights, nameByKey, isDark],
  );
  const activeRows = useMemo(
    () => rows.filter((row) => row.weight > 0),
    [rows],
  );

  const donutOption = useMemo<Record<string, unknown>>(
    () => ({
      animationDuration: 320,
      tooltip: {
        trigger: "item",
        backgroundColor: theme.tooltipBg,
        borderColor: theme.tooltipBorder,
        textStyle: { color: theme.text },
        formatter: (params: { name?: string; value?: number }) =>
          `${params.name ?? ""}<br/><span style="font-family:monospace;font-variant-numeric:tabular-nums">${formatPct(
            Number(params.value ?? 0),
            2,
          )}</span>`,
      },
      title: {
        text: methodShort,
        subtext: `${activeRows.length} 项有效`,
        left: "center",
        top: "40%",
        textAlign: "center",
        textStyle: { color: theme.text, fontSize: 13, fontWeight: 600 },
        subtextStyle: { color: theme.subtext, fontSize: 11 },
      },
      series: [
        {
          name: "目标权重",
          type: "pie",
          radius: ["56%", "78%"],
          center: ["50%", "50%"],
          itemStyle: { borderColor: theme.tooltipBg, borderWidth: 2 },
          label: { show: false },
          labelLine: { show: false },
          emphasis: { scaleSize: 4 },
          data: activeRows.map((row) => ({
            name: row.name,
            value: +row.weight.toFixed(6),
            itemStyle: { color: row.color },
          })),
        },
      ],
    }),
    [activeRows, methodShort, theme],
  );

  const navOption = useMemo<Record<string, unknown>>(() => {
    const points = backtest?.nav ?? [];
    const eqPoints = backtest?.equal_weight_nav ?? [];
    const events = backtest?.rebalance_events ?? [];
    const navByDate = new Map(points.map((point) => [point.trade_date, point.nav]));
    return {
      animationDuration: 320,
      legend: {
        top: 0,
        left: 0,
        itemWidth: 14,
        itemHeight: 8,
        textStyle: { color: theme.subtext, fontSize: 11 },
        // 只列真实画出的系列：latest_result 还原 / 旧后端可能缺等权净值与调仓事件。
        data: basketNavLegend(backtest),
      },
      tooltip: {
        trigger: "axis",
        backgroundColor: theme.tooltipBg,
        borderColor: theme.tooltipBorder,
        textStyle: { color: theme.text, fontFamily: "monospace" },
        axisPointer: { type: "cross" },
        valueFormatter: (value: number) =>
          value == null || !Number.isFinite(value) ? "-" : Number(value).toFixed(4),
      },
      grid: { top: 34, right: 18, bottom: 30, left: 52 },
      xAxis: {
        type: "category",
        data: points.map((point) => point.trade_date),
        axisLabel: { color: theme.subtext, hideOverlap: true },
        axisLine: { lineStyle: { color: theme.axisLine } },
      },
      yAxis: {
        type: "value",
        scale: true,
        axisLabel: { color: theme.subtext },
        splitLine: { lineStyle: { color: theme.splitLine } },
      },
      series: [
        {
          name: "篮子净值",
          type: "line",
          showSymbol: false,
          smooth: true,
          data: points.map((point) => point.nav),
          lineStyle: { width: 2, color: theme.palette[0] },
          areaStyle: {
            color: {
              type: "linear",
              x: 0,
              y: 0,
              x2: 0,
              y2: 1,
              colorStops: [
                { offset: 0, color: withAlpha(theme.palette[0], 0.28) },
                { offset: 1, color: withAlpha(theme.palette[0], 0) },
              ],
            },
          },
        },
        {
          name: "等权净值",
          type: "line",
          showSymbol: false,
          smooth: true,
          data: eqPoints.length > 0 ? eqPoints.map((point) => point.nav) : [],
          lineStyle: { width: 1.6, color: theme.palette[1], type: "dashed" },
          itemStyle: { color: theme.palette[1] },
        },
        {
          name: "调仓",
          type: "scatter",
          symbol: "diamond",
          symbolSize: 11,
          z: 5,
          data: events.map((event) => ({
            value: [event.trade_date, navByDate.get(event.trade_date) ?? 1.0],
            rb: event,
          })),
          itemStyle: { color: "#d97706", borderColor: "#fff", borderWidth: 1 },
          tooltip: {
            formatter: (params: { data?: { rb?: BasketRebalanceEvent } }) => {
              const rb = params.data?.rb;
              if (!rb) return "";
              return (
                "<b>调仓 " + rb.trade_date + "</b><br/>" +
                "换手 " + formatPct(rb.turnover, 2) + "<br/>" +
                "点击查看权重变化"
              );
            },
          },
        },
      ],
    };
  }, [backtest, theme]);

  const clickEvents = useMemo(
    () => ({
      click: (params: unknown) => {
        const detail = params as { seriesName?: string; data?: { rb?: BasketRebalanceEvent } } | null;
        if (detail?.seriesName === "调仓" && detail?.data?.rb) {
          setRebalanceDetail(detail.data.rb);
        }
      },
    }),
    [],
  );

  const sortedLatestWeights = useMemo(
    () => [...activeRows].sort((a, b) => b.weight - a.weight),
    [activeRows],
  );

  const showWeightsSkeleton = optimizeLoading && rows.length === 0;
  const showDiagSkeleton = backtestLoading && backtest == null;
  const navSeries = backtest
    ? basketNavSeriesFlags(backtest)
    : { equalWeight: false, rebalance: false };
  const fees = backtest?.fees ?? null;
  const feeSummary = fees
    ? `佣金 ${formatPct(fees.fee_rate, 2)} · 滑点 ${formatPct(
        fees.slippage_rate,
        2,
      )} · 卖出印花税 ${formatPct(fees.stamp_duty_rate, 2)}`
    : null;
  const stressWindows = useMemo(
    () => stressWindowsFromMetrics(backtest?.metrics),
    [backtest],
  );

  return (
    <div className="space-y-6">
      <Card className="border-border/80">
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <CardTitle className="text-base tracking-tight">目标权重</CardTitle>
              <CardDescription>
                {methodShort} · {activeRows.length} 项有效 / {assetCount} 项资产
              </CardDescription>
            </div>
            <div className="flex items-center gap-2">
              {optimizeDirty && (
                <Badge variant="outline" className="border-warning/40 text-warning">
                  参数已变更
                </Badge>
              )}
              {optimizeLoading && rows.length > 0 && (
                <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" />
              )}
            </div>
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          {optimizeError && <BasketErrorPanel message={optimizeError} />}
          {showWeightsSkeleton ? (
            <div className="grid items-center gap-6 lg:grid-cols-[minmax(0,1fr)_260px]">
              <div className="space-y-4">
                {Array.from({ length: 5 }).map((_, index) => (
                  <div key={index} className="space-y-1.5">
                    <div className="flex justify-between gap-4">
                      <Pulse className="h-3 w-28" />
                      <Pulse className="h-3 w-12" />
                    </div>
                    <Pulse className="h-2 w-full" />
                  </div>
                ))}
              </div>
              <Pulse className="mx-auto h-[220px] w-[220px] rounded-full" />
            </div>
          ) : rows.length === 0 ? (
            optimizeError ? null : (
              <div className="rounded-lg border border-dashed border-border bg-bg-subtle/40 px-4 py-10 text-center text-sm text-muted-foreground">
                {assetCount === 0
                  ? "添加资产后自动计算权重"
                  : "暂无可展示的权重，请检查参数后重试"}
              </div>
            )
          ) : (
            <div className="grid items-center gap-6 lg:grid-cols-[minmax(0,1fr)_260px]">
              <div className="space-y-3">
                {rows.map((row) => (
                  <div key={row.key} className="group">
                    <div className="mb-1 flex items-center justify-between gap-3 text-xs">
                      <span className="min-w-0 truncate font-medium">{row.name}</span>
                      <span className="shrink-0 font-mono tabular-nums text-muted-foreground">
                        {formatPct(row.weight, 2)}
                      </span>
                    </div>
                    <div className="h-2 overflow-hidden rounded-full bg-muted">
                      <div
                        className="h-full rounded-full transition-[width] duration-500 ease-out"
                        style={{
                          width: `${row.weight * 100}%`,
                          minWidth: row.weight > 0 ? 2 : 0,
                          backgroundColor: row.color,
                        }}
                      />
                    </div>
                  </div>
                ))}
              </div>
              <div className="h-[250px] w-full">
                {activeRows.length > 0 ? (
                  <EChart
                    option={donutOption}
                    style={{ height: "100%", width: "100%" }}
                  />
                ) : (
                  <div className="flex h-full items-center justify-center rounded-lg border border-dashed border-border text-sm text-muted-foreground">
                    暂无有效权重
                  </div>
                )}
              </div>
            </div>
          )}
        </CardContent>
      </Card>

      <div>
        <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-base font-semibold tracking-tight">组合诊断</h2>
              {backtest ? (
                fees ? (
                  <Badge
                    variant="outline"
                    className="border-primary/40 bg-primary/5 font-normal text-primary"
                  >
                    扣费后
                  </Badge>
                ) : (
                  <Badge
                    variant="outline"
                    className="border-warning/40 bg-warning/5 font-normal text-warning"
                  >
                    费用明细未返回
                  </Badge>
                )
              ) : null}
            </div>
            <p className="mt-0.5 text-xs text-muted-foreground">
              {backtest
                ? [
                    "最近一次回测",
                    hasFinite(backtest.n_obs)
                      ? `${backtest.n_obs} 个交易日`
                      : null,
                    feeSummary ?? "费用参数未返回",
                  ]
                    .filter(Boolean)
                    .join(" · ")
                : "运行回测后生成；未返回的指标以 — 表示"}
            </p>
          </div>
        </div>
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
          {showDiagSkeleton
            ? Array.from({ length: 7 }).map((_, index) => (
                <Card key={index}>
                  <CardContent className="space-y-2 p-4">
                    <Pulse className="h-3 w-16" />
                    <Pulse className="h-7 w-24" />
                    <Pulse className="h-3 w-20" />
                  </CardContent>
                </Card>
              ))
            : (
                <>
                  <DiagnosticCard
                    label="年化收益"
                    value={backtest ? formatSignedPct(backtest.annualized_return) : "—"}
                    caption={
                      !backtest
                        ? "尚未回测"
                        : hasFinite(backtest.annualized_return)
                          ? "扣费后 · 年化"
                          : "本次结果未返回"
                    }
                    tone={
                      backtest && hasFinite(backtest.annualized_return)
                        ? backtest.annualized_return > 0
                          ? "up"
                          : backtest.annualized_return < 0
                            ? "down"
                            : "neutral"
                        : "neutral"
                    }
                  />
                  <DiagnosticCard
                    label="最大回撤"
                    value={backtest ? formatPct(backtest.max_drawdown) : "—"}
                    caption={
                      !backtest
                        ? "尚未回测"
                        : hasFinite(backtest.max_drawdown)
                          ? "扣费后 · 区间峰值回撤"
                          : "本次结果未返回"
                    }
                    tone={
                      backtest &&
                      hasFinite(backtest.max_drawdown) &&
                      backtest.max_drawdown < 0
                        ? "down"
                        : "neutral"
                    }
                  />
                  <DiagnosticCard
                    label="年化换手"
                    value={backtest ? formatPct(backtest.turnover) : "—"}
                    caption={
                      !backtest
                        ? "尚未回测"
                        : hasFinite(backtest.turnover)
                          ? "双边 · 扣费后净值口径"
                          : "本次结果未返回"
                    }
                  />
                  <DiagnosticCard
                    label="交易日数量"
                    value={
                      backtest && hasFinite(backtest.n_obs)
                        ? `${backtest.n_obs} 日`
                        : "—"
                    }
                    caption={
                      !backtest
                        ? "尚未回测"
                        : hasFinite(backtest.n_obs)
                          ? "回测区间交易日"
                          : "本次结果未返回"
                    }
                  />
                  <DiagnosticCard
                    label="Sharpe"
                    value={backtest ? formatRatio(backtest.sharpe) : "—"}
                    caption={
                      !backtest
                        ? "尚未回测"
                        : hasFinite(backtest.sharpe)
                          ? "扣费后 · 年化风险调整"
                          : "本次结果未返回"
                    }
                  />
                  <DiagnosticCard
                    label="Sortino"
                    value={
                      backtest ? formatRatio(backtest.sortino ?? null) : "—"
                    }
                    caption={
                      !backtest
                        ? "尚未回测"
                        : hasFinite(backtest.sortino)
                          ? "扣费后 · 下行风险调整"
                          : "本次结果未返回"
                    }
                  />
                  <DiagnosticCard
                    label="Calmar"
                    value={backtest ? formatRatio(backtest.calmar ?? null) : "—"}
                    caption={
                      !backtest
                        ? "尚未回测"
                        : hasFinite(backtest.calmar)
                          ? "扣费后 · 年化收益/最大回撤"
                          : "本次结果未返回"
                    }
                  />
                </>
              )}
        </div>
      </div>

      <Card className="border-border/80">
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <CardTitle className="text-base tracking-tight">回测净值</CardTitle>
              <CardDescription>
                {backtest
                  ? [
                      `偏离带 ${formatPct(bandPct / 100, 2)}`,
                      hasFinite(backtest.rebalance_count)
                        ? `${backtest.rebalance_count} 次调仓`
                        : null,
                      `有效起点 ${formatDateCN(backtest.effective_start) ?? "—"}`,
                      feeSummary
                        ? `扣费后（${feeSummary}）`
                        : "费用明细未返回",
                    ]
                      .filter(Boolean)
                      .join(" · ")
                  : `任一资产偏离目标超过 ${formatPct(
                      bandPct / 100,
                      2,
                    )} 时整体再平衡；运行回测后展示净值与费用明细`}
              </CardDescription>
            </div>
            <div className="flex items-center gap-2">
              {backtestParamsStale ? (
                <Badge variant="outline" className="border-warning/40 text-warning">
                  结果参数已变更，请重新回测
                </Badge>
              ) : backtestDirty ? (
                <Badge variant="outline" className="border-warning/40 text-warning">
                  参数已变更
                </Badge>
              ) : null}
              {backtestLoading && (
                <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" />
              )}
            </div>
          </div>
        </CardHeader>
        <CardContent>
          {backtestError ? (
            <BasketErrorPanel message={backtestError} />
          ) : backtestLoading && !backtest ? (
            <div className="space-y-3" aria-busy="true">
              <Pulse className="h-[260px] w-full sm:h-[320px]" />
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                {Array.from({ length: 4 }).map((_, index) => (
                  <div key={index} className="space-y-2">
                    <Pulse className="h-3 w-16" />
                    <Pulse className="h-5 w-20" />
                  </div>
                ))}
              </div>
            </div>
          ) : !backtest ? (
            <div className="flex h-[240px] flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-border bg-bg-subtle/40 text-center">
              <p className="text-sm text-muted-foreground">
                点击「运行回测」生成净值曲线
              </p>
              <p className="text-xs text-muted-foreground">
                回测只读清洗行情，成分不足窗口时权重为 0，不拖后整体起点。
              </p>
            </div>
          ) : (
            <>
              <div className="h-[280px] w-full sm:h-[340px]">
                <EChart
                  option={navOption}
                  style={{ height: "100%", width: "100%" }}
                  onEvents={clickEvents}
                />
              </div>
              <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
                实线=篮子净值（{methodShort}，扣费后）
                {navSeries.equalWeight ? " · 虚线=等权净值" : null}
                {navSeries.rebalance ? (
                  <>
                    {" · "}
                    <span className="text-warning">◆ 调仓点</span>
                    （点击查看权重变化）
                  </>
                ) : null}
              </p>
              <div className="mt-4 grid grid-cols-2 gap-3 border-t border-border pt-4 sm:grid-cols-4">
                <MiniStat
                  label="年化收益（扣费后）"
                  value={formatSignedPct(backtest.annualized_return)}
                  tone={
                    backtest.annualized_return > 0
                      ? "up"
                      : backtest.annualized_return < 0
                        ? "down"
                        : "neutral"
                  }
                />
                <MiniStat
                  label="最大回撤"
                  value={formatPct(backtest.max_drawdown)}
                  tone={backtest.max_drawdown < 0 ? "down" : "neutral"}
                />
                <MiniStat
                  label="年化换手（扣费后）"
                  value={formatPct(backtest.turnover)}
                />
                <MiniStat
                  label="交易日数量"
                  value={
                    hasFinite(backtest.n_obs) ? `${backtest.n_obs} 日` : "—"
                  }
                />
              </div>
            </>
          )}
        </CardContent>
      </Card>

      <Card className="border-border/80">
        <CardHeader>
          <div>
            <CardTitle className="text-base tracking-tight">情景压力归因</CardTitle>
            <CardDescription>
              读取 metrics.stress_windows：按历史压力窗口的当时持仓拆解收益，分项为百分点贡献，正负号表示方向。
            </CardDescription>
          </div>
        </CardHeader>
        <CardContent>
          {!backtest ? (
            <div className="rounded-lg border border-dashed border-border bg-bg-subtle/40 px-4 py-8 text-center text-sm text-muted-foreground">
              运行回测后查看历史压力窗口的逐项贡献与合计
            </div>
          ) : stressWindows.length === 0 ? (
            <div className="rounded-lg border border-dashed border-border bg-bg-subtle/40 px-4 py-8 text-center text-sm text-muted-foreground">
              本次结果未返回情景压力归因（metrics.stress_windows）
            </div>
          ) : (
            <BasketStressAttribution
              windows={stressWindows}
              nameByKey={nameByKey}
              theme={theme}
            />
          )}
        </CardContent>
      </Card>

      <Dialog open={rebalanceDetail != null} onOpenChange={(open) => { if (!open) setRebalanceDetail(null); }}>
        <DialogContent className="max-h-[85vh] w-[calc(100vw-2rem)] max-w-2xl overflow-hidden">
          <DialogHeader>
            <DialogTitle>调仓明细 · {rebalanceDetail?.trade_date ?? ""}</DialogTitle>
            <DialogDescription>
              {rebalanceDetail?.reason ?? "再平衡"}
              {rebalanceDetail ? " · 换手 " + formatPct(rebalanceDetail.turnover, 2) : ""}
            </DialogDescription>
          </DialogHeader>
          <div className="max-h-[52vh] overflow-auto">
            <table className="w-full min-w-[520px] border-collapse text-xs">
              <thead className="sticky top-0 bg-background">
                <tr className="border-b border-border text-muted-foreground">
                  <th className="py-1.5 text-left font-medium">资产</th>
                  <th className="py-1.5 text-right font-medium">变化前</th>
                  <th className="py-1.5 text-right font-medium">变化后</th>
                  <th className="py-1.5 text-right font-medium">变化量</th>
                </tr>
              </thead>
              <tbody>
                {(rebalanceDetail?.assets ?? [])
                  .filter((item) => Math.abs(item.delta) > 1e-8)
                  .sort((a, b) => Math.abs(b.delta) - Math.abs(a.delta))
                  .map((item) => (
                    <tr key={item.key} className="border-b border-border/50 last:border-0">
                      <td className="py-1.5">
                        {nameByKey.get(item.key) ?? item.symbol}
                        <span className="ml-1 font-mono text-[10px] text-muted-foreground">{item.symbol}</span>
                      </td>
                      <td className="py-1.5 text-right font-mono tabular-nums">{formatPct(item.prev_weight, 2)}</td>
                      <td className="py-1.5 text-right font-mono tabular-nums">{formatPct(item.target_weight, 2)}</td>
                      <td className={cn("py-1.5 text-right font-mono tabular-nums", item.delta > 0 ? "text-up" : item.delta < 0 ? "text-down" : "")}>
                        {item.delta > 0 ? "+" : ""}
                        {formatPct(item.delta, 2)}
                      </td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
          <div className="border-t border-border pt-3">
            <p className="mb-1 text-xs font-medium">最新一期权重</p>
            <div className="max-h-40 overflow-auto">
              <table className="w-full min-w-[240px] border-collapse text-xs">
                <tbody>
                  {sortedLatestWeights.map((row) => (
                    <tr key={row.key ?? row.name} className="border-b border-border/40 last:border-0">
                      <td className="py-1 text-left">{row.name}</td>
                      <td className="py-1 text-right font-mono tabular-nums">{formatPct(row.weight, 2)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function DiagnosticCard({
  label,
  value,
  caption,
  tone = "neutral",
}: {
  label: string;
  value: string;
  caption: string;
  tone?: "up" | "down" | "neutral";
}) {
  return (
    <Card className="border-border/80 bg-gradient-to-br from-card to-primary/5">
      <CardContent className="p-4">
        <div className="text-xs text-muted-foreground">{label}</div>
        <div
          className={cn(
            "mt-1.5 font-mono text-xl font-semibold tabular-nums sm:text-2xl",
            tone === "up" && "text-up",
            tone === "down" && "text-down",
          )}
        >
          {value}
        </div>
        <div className="mt-1 truncate text-[11px] text-muted-foreground">
          {caption}
        </div>
      </CardContent>
    </Card>
  );
}

function MiniStat({
  label,
  value,
  tone = "neutral",
}: {
  label: string;
  value: string;
  tone?: "up" | "down" | "neutral";
}) {
  return (
    <div>
      <div className="text-[11px] text-muted-foreground">{label}</div>
      <div
        className={cn(
          "mt-0.5 font-mono text-sm font-medium tabular-nums sm:text-base",
          tone === "up" && "text-up",
          tone === "down" && "text-down",
        )}
      >
        {value}
      </div>
    </div>
  );
}
