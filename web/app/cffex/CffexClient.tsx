"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useTheme } from "next-themes";
import {
  Activity,
  BarChart3,
  CalendarDays,
  Filter,
  Info,
  LineChart,
  Table2,
} from "lucide-react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Badge } from "@/components/ui/badge";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { EChart } from "@/components/EChart";
import { DashboardToc, type TocItem } from "@/components/DashboardToc";
import { EmptyState } from "@/components/ui/empty-state";
import { InlineErrorState } from "@/components/ui/error-state";
import { getChartTheme } from "@/lib/chart-theme";
import { cn } from "@/lib/utils";
import {
  MEASURE_KEYS,
  RANGE_KEYS,
  VARIETIES,
  VARIETY_NAMES,
  measureValue,
  type CffexDashboardData,
  type MeasureKey,
  type RangeKey,
  type StatBlock,
  type Variety,
} from "@/lib/cffex-analytics";

const TOC_ITEMS: TocItem[] = [
  { id: "overview", label: "概览" },
  { id: "contracts", label: "四合约基差" },
  { id: "rolls", label: "展期成本" },
  { id: "term", label: "期限结构" },
  { id: "history", label: "历史滚动" },
  { id: "stats", label: "分位统计" },
  { id: "methods", label: "口径说明" },
];

const RANGE_LABELS: Record<RangeKey, string> = {
  "1Y": "近1年",
  "3Y": "近3年",
  "5Y": "近5年",
};

const RANGE_GRANULARITY_LABELS: Record<RangeKey, string> = {
  "1Y": "日频",
  "3Y": "周频（取期末）",
  "5Y": "月频（取期末）",
};

const MEASURE_META: Record<MeasureKey, { label: string; short: string; unit: "点" | "%" }> = {
  basis: { label: "基差 (S-F)", short: "基差", unit: "点" },
  premium: { label: "升贴水率", short: "升贴水", unit: "%" },
  ann: { label: "年化升贴水率", short: "年化", unit: "%" },
  rollLong: { label: "展期成本·多", short: "展期成本", unit: "%" },
};

interface CffexClientProps {
  initialData: CffexDashboardData | null;
  error?: string | null;
}

interface TooltipDatum {
  axisValue?: string | number;
  seriesName?: string;
  value?: unknown;
  color?: string;
  dataIndex?: number;
}

function asTooltipList(raw: unknown): TooltipDatum[] {
  if (Array.isArray(raw)) return raw as TooltipDatum[];
  if (raw && typeof raw === "object") return [raw as TooltipDatum];
  return [];
}

function numericValue(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string") {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  }
  if (Array.isArray(value)) return numericValue(value[1]);
  return null;
}

function formatPrice(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "--";
  return value.toFixed(2);
}

function formatMeasure(value: number | null | undefined, measure: MeasureKey, digits = 2): string {
  if (value == null || !Number.isFinite(value)) return "--";
  const unit = MEASURE_META[measure].unit;
  return unit === "%" ? `${value.toFixed(digits)}%` : `${value.toFixed(digits)} 点`;
}

function formatSignedMeasure(
  value: number | null | undefined,
  measure: MeasureKey,
  digits = 2,
): string {
  if (value == null || !Number.isFinite(value)) return "--";
  const sign = value > 0 ? "+" : "";
  const unit = MEASURE_META[measure].unit;
  return unit === "%" ? `${sign}${value.toFixed(digits)}%` : `${sign}${value.toFixed(digits)} 点`;
}

function formatDays(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "--";
  return `${Math.round(value)} 天`;
}

function formatLiquidity(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "--";
  const abs = Math.abs(value);
  if (abs >= 100_000_000) return `${(value / 100_000_000).toFixed(2)}亿`;
  if (abs >= 10_000) return `${(value / 10_000).toFixed(1)}万`;
  return Math.round(value).toLocaleString("zh-CN");
}

function formatPercentile(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "--";
  return `${value.toFixed(0)}%`;
}

function directionClass(value: number | null | undefined, invert = false): string {
  if (value == null || !Number.isFinite(value) || value === 0) return "text-muted-foreground";
  const positive = value > 0;
  const favorable = invert ? !positive : positive;
  return favorable ? "text-up" : "text-down";
}

function statBand(stat: StatBlock, multiplier: number): number | null {
  if (stat.mean == null || stat.std == null) return null;
  return stat.mean + multiplier * stat.std;
}

function PageHeader({ data }: { data: CffexDashboardData | null }) {
  return (
    <header className="border-b border-border/40 bg-card/30 backdrop-blur-sm">
      <div className="container mx-auto max-w-[1600px] px-4 sm:px-6 py-6 sm:py-8">
        <div className="flex flex-col gap-4 md:flex-row md:items-end md:justify-between">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2 mb-2">
              <h1 className="text-2xl sm:text-3xl font-bold tracking-tight">
                股指期货基差与展期
              </h1>
              <Badge variant="outline" className="text-[11px] text-muted-foreground">
                同日对齐
              </Badge>
              <Badge variant="outline" className="text-[11px] text-muted-foreground">
                ACT365
              </Badge>
            </div>
            <p className="text-muted-foreground text-sm max-w-3xl">
              中金所 IF/IH/IC/IM 四个实际挂牌合约的基差、升贴水率、年化与展期成本；仅使用同日收盘与官方交易日历，缺失不推断。
            </p>
          </div>
          <div className="flex flex-col items-start md:items-end gap-1 text-xs text-muted-foreground">
            {data ? (
              <>
                <div className="flex flex-wrap items-center gap-2">
                  <Badge
                    variant="outline"
                    className={cn(
                      "text-[11px]",
                      data.calendarAvailable ? "text-up" : "text-muted-foreground",
                    )}
                  >
                    <CalendarDays className="w-3 h-3 mr-1" />
                    {data.calendarAvailable ? "官方日历可用" : "官方日历缺失"}
                  </Badge>
                  {data.futuresLatestDate && (
                    <span className="tabular-nums">期货最新 {data.futuresLatestDate}</span>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {data.indexLatestDate && (
                    <span className="tabular-nums">指数最新 {data.indexLatestDate}</span>
                  )}
                  {data.asOf && <span className="tabular-nums">快照 {data.asOf}</span>}
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <span>
                    指数源{" "}
                    <span className="font-mono">
                      {data.sources.indexSources.length > 0
                        ? data.sources.indexSources.join(" / ")
                        : "未配置"}
                    </span>
                  </span>
                </div>
              </>
            ) : (
              <span>直接服务端读模型 · 公开有界缓存</span>
            )}
            <Link
              href="/methodology"
              className="text-primary hover:underline underline-offset-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40 rounded"
            >
              口径与方法 →
            </Link>
          </div>
        </div>
      </div>
    </header>
  );
}

function CffexErrorShell({ error }: { error?: string | null }) {
  const router = useRouter();
  return (
    <div className="min-h-screen bg-background text-foreground pb-24">
      <PageHeader data={null} />
      <div className="container mx-auto max-w-[1600px] px-4 sm:px-6 py-6 sm:py-8">
        <InlineErrorState
          title="CFFEX 数据读取失败"
          message={error || "数据服务暂不可用"}
          onRetry={() => router.refresh()}
        />
      </div>
    </div>
  );
}

export function CffexClient({ initialData, error }: CffexClientProps) {
  if (!initialData) {
    return <CffexErrorShell error={error} />;
  }
  return <CffexDashboard data={initialData} />;
}

function CffexDashboard({ data }: { data: CffexDashboardData }) {
  const { resolvedTheme } = useTheme();
  const isDark = resolvedTheme === "dark";
  const theme = useMemo(() => getChartTheme(isDark), [isDark]);

  const [selectedVarieties, setSelectedVarieties] = useState<Variety[]>([...VARIETIES]);
  const [termVariety, setTermVariety] = useState<Variety>("IF");
  const [range, setRange] = useState<RangeKey>("1Y");
  const [measure, setMeasure] = useState<MeasureKey>("ann");

  const toggleVariety = (variety: Variety) => {
    setSelectedVarieties((previous) =>
      previous.includes(variety)
        ? previous.filter((item) => item !== variety)
        : VARIETIES.filter((item) => previous.includes(item) || item === variety),
    );
  };

  const filteredSnapshots = useMemo(
    () => data.snapshots.filter((snapshot) => selectedVarieties.includes(snapshot.variety)),
    [data.snapshots, selectedVarieties],
  );

  const termSnapshot = useMemo(
    () =>
      data.snapshots.find((snapshot) => snapshot.variety === termVariety) ??
      data.snapshots[0] ??
      null,
    [data.snapshots, termVariety],
  );

  const contractRows = useMemo(
    () =>
      filteredSnapshots.flatMap((snapshot) =>
        snapshot.contracts.map((contract) => ({ snapshot, contract })),
      ),
    [filteredSnapshots],
  );

  const rollRows = useMemo(
    () =>
      filteredSnapshots.flatMap((snapshot) =>
        snapshot.rolls.map((roll) => ({ snapshot, roll })),
      ),
    [filteredSnapshots],
  );

  const hasHistoryPoints = useMemo(
    () =>
      selectedVarieties.some(
        (variety) => (data.history[variety]?.ranges[range].points.length ?? 0) > 0,
      ),
    [data.history, selectedVarieties, range],
  );

  const statsRows = useMemo(
    () =>
      selectedVarieties.map((variety) => ({
        variety,
        stat: data.history[variety].stats[range][measure],
      })),
    [data.history, selectedVarieties, range, measure],
  );
  const hasStats = statsRows.some((row) => row.stat.count > 0);

  const termContracts = termSnapshot?.contracts ?? [];
  const termHasMetrics = termContracts.some(
    (contract) =>
      contract.basis != null || contract.premiumPct != null || contract.annPremiumPct != null,
  );

  const termOption = useMemo<Record<string, unknown>>(() => {
    if (!termSnapshot || termContracts.length === 0) return {};
    const contracts = termContracts;
    const basisColor = theme.palette[0] ?? theme.text;
    const premiumColor = theme.palette[3] ?? theme.subtext;
    const annColor = theme.palette[1] ?? theme.text;

    return {
      backgroundColor: "transparent",
      animationDuration: 250,
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "cross" },
        backgroundColor: theme.tooltipBg,
        borderColor: theme.tooltipBorder,
        textStyle: { color: theme.text, fontSize: 12 },
        formatter: (raw: unknown) => {
          const list = asTooltipList(raw);
          const index = list[0]?.dataIndex ?? -1;
          const contract = contracts[index];
          if (!contract) return "";
          return (
            `<div style="font-size:11px;margin-bottom:4px">${contract.slot} · ${contract.symbol}</div>` +
            `<div style="margin:2px 0">基差: <b>${formatSignedMeasure(contract.basis, "basis")}</b></div>` +
            `<div style="margin:2px 0">升贴水率: <b>${formatSignedMeasure(contract.premiumPct, "premium")}</b></div>` +
            `<div style="margin:2px 0">年化: <b>${formatSignedMeasure(contract.annPremiumPct, "ann")}</b></div>`
          );
        },
      },
      legend: {
        top: 4,
        type: "scroll",
        textStyle: { color: theme.subtext, fontSize: 11 },
        data: ["基差 (点)", "升贴水率 (%)", "年化 (%)"],
      },
      grid: { left: 8, right: 8, top: 82, bottom: 24, containLabel: true },
      xAxis: {
        type: "category",
        data: contracts.map((contract) => contract.slot),
        axisLine: { lineStyle: { color: theme.axisLine } },
        axisTick: { show: false },
        axisLabel: { color: theme.subtext, fontSize: 11 },
      },
      yAxis: [
        {
          type: "value",
          name: "基差 (点)",
          nameTextStyle: { color: theme.subtext, fontSize: 11, align: "left" },
          nameGap: 16,
          axisLabel: {
            color: theme.subtext,
            fontSize: 10,
            formatter: (value: number) => `${value.toFixed(0)}`,
          },
          splitLine: { lineStyle: { color: theme.splitLine, type: "dashed" } },
        },
        {
          type: "value",
          name: "百分比 (%)",
          nameTextStyle: { color: theme.subtext, fontSize: 11, align: "right" },
          nameGap: 16,
          axisLabel: {
            color: theme.subtext,
            fontSize: 10,
            formatter: (value: number) => `${value.toFixed(1)}%`,
          },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: "基差 (点)",
          type: "bar",
          yAxisIndex: 0,
          barMaxWidth: 32,
          itemStyle: { color: basisColor, borderRadius: [4, 4, 0, 0] },
          connectNulls: false,
          data: contracts.map((contract) => contract.basis),
        },
        {
          name: "升贴水率 (%)",
          type: "line",
          yAxisIndex: 1,
          symbol: "circle",
          symbolSize: 6,
          connectNulls: false,
          lineStyle: { width: 1.5, type: "dashed", color: premiumColor },
          itemStyle: { color: premiumColor },
          data: contracts.map((contract) => contract.premiumPct),
        },
        {
          name: "年化 (%)",
          type: "line",
          yAxisIndex: 1,
          symbol: "circle",
          symbolSize: 6,
          connectNulls: false,
          lineStyle: { width: 2, color: annColor },
          itemStyle: { color: annColor },
          data: contracts.map((contract) => contract.annPremiumPct),
        },
      ],
    };
  }, [termSnapshot, termContracts, theme]);

  const historyOption = useMemo<Record<string, unknown>>(() => {
    const entries = selectedVarieties.map((variety) => ({
      variety,
      points: data.history[variety]?.ranges[range].points ?? [],
    }));
    const dateSet = new Set<string>();
    for (const entry of entries) {
      for (const point of entry.points) dateSet.add(point.date);
    }
    const dates = Array.from(dateSet).sort();
    if (dates.length === 0) return {};

    const meta = MEASURE_META[measure];
    const series = entries.map(({ variety, points }) => {
      const byDate = new Map(points.map((point) => [point.date, point]));
      const color = theme.cffex[variety] ?? theme.text;
      return {
        name: `${variety} ${VARIETY_NAMES[variety]}`,
        type: "line",
        yAxisIndex: 0,
        symbol: "none",
        connectNulls: false,
        lineStyle: { width: 2, color },
        itemStyle: { color },
        data: dates.map((date) => {
          const point = byDate.get(date);
          return point ? measureValue(point, measure) : null;
        }),
      };
    });

    return {
      backgroundColor: "transparent",
      animationDuration: 250,
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "line" },
        backgroundColor: theme.tooltipBg,
        borderColor: theme.tooltipBorder,
        textStyle: { color: theme.text, fontSize: 12 },
        formatter: (raw: unknown) => {
          const list = asTooltipList(raw);
          if (list.length === 0) return "";
          const date = String(list[0]?.axisValue ?? "");
          const lines = list
            .map((datum) => {
              const value = numericValue(datum.value);
              if (value == null) return "";
              const color =
                typeof datum.color === "string" ? datum.color : theme.subtext;
              const formatted =
                meta.unit === "%" ? `${value.toFixed(2)}%` : `${value.toFixed(2)} 点`;
              return `<div style="margin:2px 0"><span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${color};margin-right:4px"></span>${datum.seriesName ?? ""}: <b>${formatted}</b></div>`;
            })
            .join("");
          return `<div style="font-size:11px;margin-bottom:4px">${date}</div>${lines}`;
        },
      },
      legend: {
        top: 4,
        type: "scroll",
        textStyle: { color: theme.subtext, fontSize: 11 },
        data: series.map((item) => item.name),
      },
      grid: { left: 8, right: 16, top: 64, bottom: 24, containLabel: true },
      xAxis: {
        type: "category",
        boundaryGap: false,
        data: dates,
        axisLine: { lineStyle: { color: theme.axisLine } },
        axisTick: { show: false },
        axisLabel: { color: theme.subtext, fontSize: 10, hideOverlap: true },
      },
      yAxis: {
        type: "value",
        name: `${meta.label} (${meta.unit})`,
        nameTextStyle: { color: theme.subtext, fontSize: 11 },
        nameGap: 16,
        scale: true,
        axisLabel: {
          color: theme.subtext,
          fontSize: 10,
          formatter: (value: number) =>
            meta.unit === "%" ? `${value.toFixed(1)}%` : `${value.toFixed(0)}`,
        },
        splitLine: { lineStyle: { color: theme.splitLine, type: "dashed" } },
      },
      series,
    };
  }, [data.history, selectedVarieties, range, measure, theme]);

  const selectedLabels =
    selectedVarieties.length > 0 ? selectedVarieties.join(" / ") : "未选择";

  return (
    <div className="min-h-screen bg-background text-foreground pb-24">
      <PageHeader data={data} />

      <div className="container mx-auto max-w-[1600px] px-4 sm:px-6 py-6 sm:py-8">
        <div className="flex gap-6">
          <DashboardToc items={TOC_ITEMS} />

          <div className="min-w-0 flex-1 space-y-6">
            <section id="overview" className="scroll-mt-24">
              {filteredSnapshots.length === 0 ? (
                <EmptyState
                  compact
                  icon={Filter}
                  title="未选择品种"
                  description="点击下方 IF / IH / IC / IM 选择要展示的品种。"
                />
              ) : (
                <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-3">
                  {filteredSnapshots.map((snapshot) => {
                    const front = snapshot.contracts[0] ?? null;
                    return (
                      <button
                        key={snapshot.variety}
                        type="button"
                        aria-pressed={termVariety === snapshot.variety}
                        onClick={() => setTermVariety(snapshot.variety)}
                        className={cn(
                          "rounded-xl border p-4 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
                          termVariety === snapshot.variety
                            ? "border-primary/60 bg-primary/5"
                            : "border-border/50 bg-card/50 hover:bg-card/80",
                        )}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-semibold">
                            {snapshot.variety}{" "}
                            <span className="text-xs font-normal text-muted-foreground">
                              {snapshot.name}
                            </span>
                          </span>
                          <span className="text-[11px] text-muted-foreground tabular-nums">
                            {snapshot.tradeDate ?? "--"}
                          </span>
                        </div>
                        <div className="mt-2 flex items-baseline justify-between gap-2">
                          <div className="text-xl font-bold tabular-nums">
                            {formatPrice(snapshot.indexClose)}
                          </div>
                          <div
                            className={cn(
                              "text-sm font-medium tabular-nums",
                              directionClass(front?.basis ?? null),
                            )}
                          >
                            {front?.basis != null
                              ? `${front.basis > 0 ? "+" : ""}${front.basis.toFixed(2)} 点`
                              : "--"}
                          </div>
                        </div>
                        <div className="mt-1 flex items-center justify-between gap-2 text-xs text-muted-foreground">
                          <span>近月基差</span>
                          <span className="tabular-nums">
                            {front?.annPremiumPct != null
                              ? `年化 ${front.annPremiumPct.toFixed(2)}%`
                              : "年化 --"}
                          </span>
                        </div>
                        <div className="mt-1 truncate text-[11px] text-muted-foreground">
                          {snapshot.indexDate
                            ? `指数 ${snapshot.indexDate} · ${snapshot.indexSource ?? "--"}`
                            : "指数缺失（仅期货）"}
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}
            </section>

            <section id="contracts" className="scroll-mt-24">
              <Card className="border-border/50 bg-card/30 backdrop-blur-sm">
                <CardHeader className="border-b border-border/40 pb-4">
                  <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
                    <div className="flex items-center gap-2">
                      <Activity className="w-5 h-5 text-muted-foreground" />
                      <CardTitle className="text-lg">四合约基差与流动性</CardTitle>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <Filter className="w-4 h-4 text-muted-foreground" />
                      {VARIETIES.map((variety) => {
                        const on = selectedVarieties.includes(variety);
                        return (
                          <Button
                            key={variety}
                            variant={on ? "default" : "outline"}
                            size="sm"
                            className="h-7 text-xs"
                            aria-pressed={on}
                            aria-label={`${on ? "隐藏" : "显示"} ${variety} ${VARIETY_NAMES[variety]} 合约`}
                            onClick={() => toggleVariety(variety)}
                          >
                            {variety}
                          </Button>
                        );
                      })}
                    </div>
                  </div>
                  <p className="mt-2 text-xs text-muted-foreground">
                    基差 = S - F（点，现货 − 期货；正=贴水、负=升水）；升贴水率 = (F/S - 1) × 100，正=升水、负=贴水。仅同日收盘/收盘；结算价并列展示，不替代收盘。
                  </p>
                </CardHeader>
                <CardContent className="p-0">
                  {filteredSnapshots.length > 0 && (
                    <div className="flex flex-wrap gap-x-4 gap-y-1 px-4 pt-3 text-[11px] text-muted-foreground">
                      {filteredSnapshots.map((snapshot) => (
                        <span key={snapshot.variety} className="tabular-nums">
                          <span className="font-medium text-foreground">
                            {snapshot.variety}
                          </span>{" "}
                          期货 {snapshot.futuresDate ?? "--"} · 指数{" "}
                          {snapshot.indexDate ?? "--"}
                          {snapshot.indexSource ? ` · ${snapshot.indexSource}` : ""}
                        </span>
                      ))}
                    </div>
                  )}
                  <div className="overflow-x-auto">
                    <div className="min-w-[920px]">
                      <Table>
                        <TableHeader className="bg-muted/30">
                          <TableRow className="hover:bg-transparent">
                            <TableHead className="sticky left-0 z-20 w-[170px] bg-muted/30 p-2 sm:p-3">
                              品种 / 合约
                            </TableHead>
                            <TableHead className="text-right whitespace-nowrap">收盘 (点)</TableHead>
                            <TableHead className="text-right whitespace-nowrap">
                              结算 (点)
                            </TableHead>
                            <TableHead className="text-right whitespace-nowrap">
                              基差 S-F (点)
                            </TableHead>
                            <TableHead className="text-right whitespace-nowrap">
                              升贴水率 (%)
                            </TableHead>
                            <TableHead className="text-right whitespace-nowrap">
                              年化 (%)
                            </TableHead>
                            <TableHead className="text-right whitespace-nowrap">
                              到期 (天)
                            </TableHead>
                            <TableHead className="text-right whitespace-nowrap">
                              持仓量 OI
                            </TableHead>
                            <TableHead className="text-right whitespace-nowrap">
                              成交量
                            </TableHead>
                          </TableRow>
                        </TableHeader>
                        <TableBody>
                          {contractRows.length === 0 ? (
                            <TableRow className="hover:bg-transparent">
                              <TableCell colSpan={9} className="p-0">
                                {selectedVarieties.length === 0 ? (
                                  <EmptyState
                                    compact
                                    icon={Filter}
                                    title="未选择品种"
                                    description="点击上方 IF / IH / IC / IM 选择要展示的品种。"
                                  />
                                ) : (
                                  <EmptyState
                                    compact
                                    icon={Activity}
                                    title="暂无可展示合约"
                                    description="该品种暂无已确认的同日收盘与指数数据。"
                                  />
                                )}
                              </TableCell>
                            </TableRow>
                          ) : (
                            contractRows.map(({ snapshot, contract }) => (
                              <TableRow
                                key={`${snapshot.variety}-${contract.symbol}`}
                                className={cn(
                                  "transition-colors hover:bg-muted/20",
                                  contract.isDominant && "bg-primary/5",
                                )}
                              >
                                <TableCell
                                  className={cn(
                                    "sticky left-0 z-10 p-2 sm:p-3",
                                    contract.isDominant ? "bg-primary/5" : "bg-card",
                                  )}
                                >
                                  <div className="flex flex-col gap-0.5">
                                    <span className="text-xs text-muted-foreground">
                                      {snapshot.variety} · {snapshot.name}
                                    </span>
                                    <span className="flex items-center gap-1.5 font-mono text-sm">
                                      {contract.symbol}
                                      {contract.isDominant && (
                                        <Badge
                                          variant="outline"
                                          className="h-4 border-primary/40 px-1.5 py-0 text-[10px] text-primary"
                                        >
                                          主力
                                        </Badge>
                                      )}
                                    </span>
                                    <span className="text-[11px] text-muted-foreground">
                                      {contract.slot}
                                    </span>
                                  </div>
                                </TableCell>
                                <TableCell className="text-right font-mono tabular-nums">
                                  {formatPrice(contract.close)}
                                </TableCell>
                                <TableCell className="text-right font-mono tabular-nums text-muted-foreground">
                                  {formatPrice(contract.settle)}
                                </TableCell>
                                <TableCell
                                  className={cn(
                                    "text-right font-mono tabular-nums",
                                    directionClass(contract.basis),
                                  )}
                                >
                                  {formatSignedMeasure(contract.basis, "basis")}
                                </TableCell>
                                <TableCell
                                  className={cn(
                                    "text-right font-mono tabular-nums",
                                    directionClass(contract.premiumPct),
                                  )}
                                >
                                  {formatSignedMeasure(contract.premiumPct, "premium")}
                                </TableCell>
                                <TableCell
                                  className={cn(
                                    "text-right font-mono tabular-nums",
                                    directionClass(contract.annPremiumPct),
                                  )}
                                >
                                  {formatSignedMeasure(contract.annPremiumPct, "ann")}
                                </TableCell>
                                <TableCell className="text-right font-mono tabular-nums text-muted-foreground">
                                  {formatDays(contract.daysToExpiry)}
                                </TableCell>
                                <TableCell
                                  className={cn(
                                    "text-right font-mono tabular-nums",
                                    contract.isDominant && "font-semibold",
                                  )}
                                >
                                  {formatLiquidity(contract.openInterest)}
                                </TableCell>
                                <TableCell
                                  className={cn(
                                    "text-right font-mono tabular-nums",
                                    contract.isDominant && "font-semibold",
                                  )}
                                >
                                  {formatLiquidity(contract.volume)}
                                </TableCell>
                              </TableRow>
                            ))
                          )}
                        </TableBody>
                      </Table>
                    </div>
                  </div>
                  <div className="px-4 py-3 text-[11px] text-muted-foreground">
                    主力 = 当日持仓量最高（并列看成交量）；年化仅在使用官方日历确认到期日且未到期时计算。
                  </div>
                </CardContent>
              </Card>
            </section>

            <section id="rolls" className="scroll-mt-24">
              <Card className="border-border/50 bg-card/30 backdrop-blur-sm">
                <CardHeader className="border-b border-border/40 pb-4">
                  <div className="flex items-center gap-2">
                    <LineChart className="w-5 h-5 text-muted-foreground" />
                    <CardTitle className="text-lg">展期成本（相邻实际合约，近→远）</CardTitle>
                  </div>
                  <p className="mt-2 text-xs text-muted-foreground">
                    多头成本 = (远月 - 近月) / 现货；空头反向。正=成本，负=展期收益；非已实现盈亏，不含分红、保证金或交易成本假设。
                  </p>
                </CardHeader>
                <CardContent className="p-0">
                  <div className="overflow-x-auto">
                    <div className="min-w-[820px]">
                      <Table>
                        <TableHeader className="bg-muted/30">
                          <TableRow className="hover:bg-transparent">
                            <TableHead className="sticky left-0 z-20 w-[100px] bg-muted/30 p-2 sm:p-3">
                              品种
                            </TableHead>
                            <TableHead className="whitespace-nowrap">展期组合</TableHead>
                            <TableHead className="text-right whitespace-nowrap">
                              多头成本 (点)
                            </TableHead>
                            <TableHead className="text-right whitespace-nowrap">
                              多头成本 (%)
                            </TableHead>
                            <TableHead className="text-right whitespace-nowrap">
                              空头成本 (点)
                            </TableHead>
                            <TableHead className="text-right whitespace-nowrap">
                              空头成本 (%)
                            </TableHead>
                          </TableRow>
                        </TableHeader>
                        <TableBody>
                          {rollRows.length === 0 ? (
                            <TableRow className="hover:bg-transparent">
                              <TableCell colSpan={6} className="p-0">
                                <EmptyState
                                  compact
                                  icon={LineChart}
                                  title="暂无展期组合"
                                  description="至少需要同一品种两个实际挂牌合约才能计算。"
                                />
                              </TableCell>
                            </TableRow>
                          ) : (
                            rollRows.map(({ snapshot, roll }) => (
                              <TableRow
                                key={`${snapshot.variety}-${roll.fromSymbol}-${roll.toSymbol}`}
                                className="transition-colors hover:bg-muted/20"
                              >
                                <TableCell className="sticky left-0 z-10 bg-card p-2 sm:p-3 font-medium">
                                  {snapshot.variety}
                                  <span className="ml-1 text-xs font-normal text-muted-foreground">
                                    {snapshot.name}
                                  </span>
                                </TableCell>
                                <TableCell className="whitespace-nowrap font-mono text-xs">
                                  {roll.fromSymbol}{" "}
                                  <span className="text-muted-foreground">
                                    ({roll.fromSlot})
                                  </span>
                                  <span className="mx-1 text-muted-foreground">→</span>
                                  {roll.toSymbol}{" "}
                                  <span className="text-muted-foreground">
                                    ({roll.toSlot})
                                  </span>
                                </TableCell>
                                <TableCell
                                  className={cn(
                                    "text-right font-mono tabular-nums",
                                    directionClass(roll.longCostPoints, true),
                                  )}
                                >
                                  {formatSignedMeasure(roll.longCostPoints, "basis")}
                                </TableCell>
                                <TableCell
                                  className={cn(
                                    "text-right font-mono tabular-nums",
                                    directionClass(roll.longCostPct, true),
                                  )}
                                >
                                  {formatSignedMeasure(roll.longCostPct, "rollLong")}
                                </TableCell>
                                <TableCell
                                  className={cn(
                                    "text-right font-mono tabular-nums",
                                    directionClass(roll.shortCostPoints, true),
                                  )}
                                >
                                  {formatSignedMeasure(roll.shortCostPoints, "basis")}
                                </TableCell>
                                <TableCell
                                  className={cn(
                                    "text-right font-mono tabular-nums",
                                    directionClass(roll.shortCostPct, true),
                                  )}
                                >
                                  {formatSignedMeasure(roll.shortCostPct, "rollLong")}
                                </TableCell>
                              </TableRow>
                            ))
                          )}
                        </TableBody>
                      </Table>
                    </div>
                  </div>
                </CardContent>
              </Card>
            </section>

            <section id="term" className="scroll-mt-24">
              <Card className="border-border/50 bg-card/30 backdrop-blur-sm">
                <CardHeader className="border-b border-border/40 pb-4">
                  <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                    <div className="flex items-center gap-2">
                      <BarChart3 className="w-5 h-5 text-muted-foreground" />
                      <CardTitle className="text-lg">期限结构（最新同日收盘）</CardTitle>
                    </div>
                    <Select
                      value={termVariety}
                      onValueChange={(value) => setTermVariety(value as Variety)}
                    >
                      <SelectTrigger className="h-8 w-[160px] text-xs">
                        <SelectValue placeholder="选择品种" />
                      </SelectTrigger>
                      <SelectContent>
                        {VARIETIES.map((variety) => (
                          <SelectItem key={variety} value={variety}>
                            {variety} {VARIETY_NAMES[variety]}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                  <p className="mt-2 text-xs text-muted-foreground tabular-nums">
                    {termSnapshot?.tradeDate ? `${termSnapshot.tradeDate} 收盘` : "暂无同日收盘"}
                    {termSnapshot?.indexClose != null
                      ? ` · 指数 ${termSnapshot.indexClose.toFixed(2)} · ${termSnapshot.indexSource ?? "--"}`
                      : " · 指数缺失"}
                  </p>
                </CardHeader>
                <CardContent className="pt-4 pb-4">
                  {termHasMetrics ? (
                    <div role="img" aria-label={`${termVariety} 期限结构图`}>
                      <EChart
                        option={termOption}
                        style={{ height: "clamp(300px, 42vh, 420px)", width: "100%" }}
                      />
                    </div>
                  ) : (
                    <EmptyState
                      compact
                      icon={BarChart3}
                      title="暂无可计算期限结构"
                      description="需要同一交易日的期货收盘与挂钩指数收盘；缺失时不使用其他日期替代。"
                    />
                  )}
                  <p className="mt-2 text-[11px] text-muted-foreground">
                    左轴：基差（点）；右轴：升贴水率/年化（%）。年化 = 升贴水率 × 365 / 到期天数，仅在官方日历确认且未到期时计算。
                  </p>
                </CardContent>
              </Card>
            </section>

            <section id="history" className="scroll-mt-24">
              <Card className="border-border/50 bg-card/30 backdrop-blur-sm">
                <CardHeader className="border-b border-border/40 pb-4">
                  <div className="flex flex-col gap-3 xl:flex-row xl:items-center xl:justify-between">
                    <div className="flex items-center gap-2">
                      <LineChart className="w-5 h-5 text-muted-foreground" />
                      <CardTitle className="text-lg">历史滚动序列（近月合约）</CardTitle>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <Tabs
                        value={range}
                        onValueChange={(value) => setRange(value as RangeKey)}
                      >
                        <TabsList className="grid w-full grid-cols-3 sm:w-auto">
                          {RANGE_KEYS.map((key) => (
                            <TabsTrigger
                              key={key}
                              value={key}
                              className="px-2.5 text-xs whitespace-nowrap sm:px-3"
                            >
                              {RANGE_LABELS[key]}
                            </TabsTrigger>
                          ))}
                        </TabsList>
                      </Tabs>
                      <Select
                        value={measure}
                        onValueChange={(value) => setMeasure(value as MeasureKey)}
                      >
                        <SelectTrigger className="h-8 w-[180px] text-xs">
                          <SelectValue placeholder="选择指标" />
                        </SelectTrigger>
                        <SelectContent>
                          {MEASURE_KEYS.map((key) => (
                            <SelectItem key={key} value={key}>
                              {MEASURE_META[key].label} ({MEASURE_META[key].unit})
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    </div>
                  </div>
                  <p className="mt-2 text-xs text-muted-foreground">
                    近月 = 当日实际挂牌合约中到期最近者；展期成本取近月→次月。{RANGE_GRANULARITY_LABELS[range]}；长区间仅展示降采样，不插值。
                  </p>
                </CardHeader>
                <CardContent className="pt-4 pb-4">
                  {selectedVarieties.length === 0 ? (
                    <EmptyState
                      compact
                      icon={Filter}
                      title="未选择品种"
                      description="请选择至少一个品种查看历史滚动序列。"
                    />
                  ) : hasHistoryPoints ? (
                    <div role="img" aria-label={`${selectedLabels} 历史滚动序列图`}>
                      <EChart
                        option={historyOption}
                        style={{ height: "clamp(300px, 44vh, 440px)", width: "100%" }}
                      />
                    </div>
                  ) : (
                    <EmptyState
                      compact
                      icon={LineChart}
                      title="暂无可对齐的历史序列"
                      description="需要同一交易日的期货收盘与指数收盘；缺失日期不会被补齐。"
                    />
                  )}
                  <p className="mt-2 text-[11px] text-muted-foreground">
                    当前选择：{selectedLabels} · {RANGE_LABELS[range]} ·{" "}
                    {MEASURE_META[measure].label}（{MEASURE_META[measure].unit}）。
                  </p>
                </CardContent>
              </Card>
            </section>

            <section id="stats" className="scroll-mt-24">
              <Card className="border-border/50 bg-card/30 backdrop-blur-sm">
                <CardHeader className="border-b border-border/40 pb-4">
                  <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                    <div className="flex items-center gap-2">
                      <Table2 className="w-5 h-5 text-muted-foreground" />
                      <CardTitle className="text-lg">历史分位与描述统计</CardTitle>
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge variant="outline" className="text-[11px]">
                        {RANGE_LABELS[range]}
                      </Badge>
                      <Badge variant="outline" className="text-[11px]">
                        {MEASURE_META[measure].short}（{MEASURE_META[measure].unit}）
                      </Badge>
                      <Badge variant="outline" className="text-[11px]">
                        带符号
                      </Badge>
                    </div>
                  </div>
                  <p className="mt-2 text-xs text-muted-foreground">
                    分位基于所选区间日频样本，不取绝对值；当前分位 = 样本中小于等于当前值的占比；标准差为总体标准差。
                  </p>
                </CardHeader>
                <CardContent className="p-0">
                  {selectedVarieties.length === 0 || !hasStats ? (
                    <EmptyState
                      compact
                      icon={Table2}
                      title="暂无足够历史样本"
                      description="需要同日对齐的期货与指数收盘，且官方日历可确认到期日（年化指标）后才形成有效样本。"
                    />
                  ) : (
                    <div className="overflow-x-auto">
                      <div className="min-w-[760px] lg:min-w-[1240px]">
                        <Table>
                          <TableHeader className="bg-muted/30">
                            <TableRow className="hover:bg-transparent">
                              <TableHead className="sticky left-0 z-20 w-[110px] bg-muted/30 p-2 sm:p-3">
                                品种
                              </TableHead>
                              <TableHead className="text-right whitespace-nowrap">
                                当前
                              </TableHead>
                              <TableHead className="hidden text-right whitespace-nowrap sm:table-cell">
                                当前分位
                              </TableHead>
                              <TableHead className="hidden text-right whitespace-nowrap md:table-cell">
                                样本数
                              </TableHead>
                              <TableHead className="text-right whitespace-nowrap">10%</TableHead>
                              <TableHead className="text-right whitespace-nowrap">30%</TableHead>
                              <TableHead className="bg-muted/10 text-right font-semibold whitespace-nowrap">
                                50%
                              </TableHead>
                              <TableHead className="text-right whitespace-nowrap">70%</TableHead>
                              <TableHead className="text-right whitespace-nowrap">90%</TableHead>
                              <TableHead className="hidden text-right whitespace-nowrap lg:table-cell">
                                均值
                              </TableHead>
                              <TableHead className="hidden text-right whitespace-nowrap lg:table-cell">
                                标准差
                              </TableHead>
                              <TableHead className="hidden text-right whitespace-nowrap xl:table-cell">
                                最小
                              </TableHead>
                              <TableHead className="hidden text-right whitespace-nowrap xl:table-cell">
                                最大
                              </TableHead>
                              <TableHead className="hidden text-right whitespace-nowrap lg:table-cell">
                                +1σ
                              </TableHead>
                              <TableHead className="hidden text-right whitespace-nowrap lg:table-cell">
                                -1σ
                              </TableHead>
                              <TableHead className="hidden text-right whitespace-nowrap xl:table-cell">
                                +2σ
                              </TableHead>
                              <TableHead className="hidden text-right whitespace-nowrap xl:table-cell">
                                -2σ
                              </TableHead>
                            </TableRow>
                          </TableHeader>
                          <TableBody>
                            {statsRows.map(({ variety, stat }) => (
                              <TableRow
                                key={variety}
                                className="transition-colors hover:bg-muted/20"
                              >
                                <TableCell className="sticky left-0 z-10 bg-card p-2 sm:p-3">
                                  <div className="flex flex-col">
                                    <span className="font-medium">{variety}</span>
                                    <span className="text-xs text-muted-foreground">
                                      {VARIETY_NAMES[variety]}
                                    </span>
                                  </div>
                                </TableCell>
                                <TableCell className="text-right font-mono tabular-nums font-semibold">
                                  {formatMeasure(stat.latest, measure)}
                                </TableCell>
                                <TableCell className="hidden text-right font-mono tabular-nums text-muted-foreground sm:table-cell">
                                  {formatPercentile(stat.latestPercentile)}
                                </TableCell>
                                <TableCell className="hidden text-right font-mono tabular-nums text-muted-foreground md:table-cell">
                                  {stat.count}
                                </TableCell>
                                <TableCell className="text-right font-mono tabular-nums">
                                  {formatMeasure(stat.p10, measure)}
                                </TableCell>
                                <TableCell className="text-right font-mono tabular-nums">
                                  {formatMeasure(stat.p30, measure)}
                                </TableCell>
                                <TableCell className="bg-muted/10 text-right font-mono tabular-nums font-semibold">
                                  {formatMeasure(stat.p50, measure)}
                                </TableCell>
                                <TableCell className="text-right font-mono tabular-nums">
                                  {formatMeasure(stat.p70, measure)}
                                </TableCell>
                                <TableCell className="text-right font-mono tabular-nums">
                                  {formatMeasure(stat.p90, measure)}
                                </TableCell>
                                <TableCell className="hidden text-right font-mono tabular-nums lg:table-cell">
                                  {formatMeasure(stat.mean, measure)}
                                </TableCell>
                                <TableCell className="hidden text-right font-mono tabular-nums lg:table-cell">
                                  {formatMeasure(stat.std, measure)}
                                </TableCell>
                                <TableCell className="hidden text-right font-mono tabular-nums lg:table-cell">
                                  {formatMeasure(stat.min, measure)}
                                </TableCell>
                                <TableCell className="hidden text-right font-mono tabular-nums lg:table-cell">
                                  {formatMeasure(stat.max, measure)}
                                </TableCell>
                                <TableCell className="hidden text-right font-mono tabular-nums text-up lg:table-cell">
                                  {formatMeasure(statBand(stat, 1), measure)}
                                </TableCell>
                                <TableCell className="hidden text-right font-mono tabular-nums text-down lg:table-cell">
                                  {formatMeasure(statBand(stat, -1), measure)}
                                </TableCell>
                                <TableCell className="hidden text-right font-mono tabular-nums text-up xl:table-cell">
                                  {formatMeasure(statBand(stat, 2), measure)}
                                </TableCell>
                                <TableCell className="hidden text-right font-mono tabular-nums text-down xl:table-cell">
                                  {formatMeasure(statBand(stat, -2), measure)}
                                </TableCell>
                              </TableRow>
                            ))}
                          </TableBody>
                        </Table>
                      </div>
                    </div>
                  )}
                </CardContent>
              </Card>
            </section>

            <section id="methods" className="scroll-mt-24">
              <Card className="border-border/50 bg-card/30 backdrop-blur-sm">
                <CardHeader className="border-b border-border/40 pb-4">
                  <div className="flex items-center gap-2">
                    <Info className="w-5 h-5 text-muted-foreground" />
                    <CardTitle className="text-lg">口径说明</CardTitle>
                  </div>
                </CardHeader>
                <CardContent className="space-y-3 pt-4 text-sm text-muted-foreground">
                  <ul className="grid gap-2 sm:grid-cols-2">
                    <li>基差 = 现货指数收盘 - 期货收盘（S - F；与后端 bp_api/cffex.py 同口径，正=贴水）。</li>
                    <li>升贴水率 = (F/S - 1) × 100；正=升水，负=贴水。</li>
                    <li>年化 = 升贴水率 × 365 / 到期天数（ACT365）。</li>
                    <li>
                      到期日 = 合约月第三个周五；非交易日顺延至官方日历下一已验证交易日；未知或已到期为空。
                    </li>
                    <li>
                      展期成本：近→远，多头 = (远 - 近) / S；空头反向；正=成本，负=收益；非已实现盈亏。
                    </li>
                    <li>
                      价格对齐：仅同一交易日收盘/收盘；指数仅用 csindex_perf / cn_index_sina，bfq；结算价只展示。
                    </li>
                    <li>
                      日历：public.bp_trading_calendar，market=CN 且 confidence=official；缺失不顺延猜测。
                    </li>
                    <li>
                      数据源：cffex_futures/cffex；index_quote 按已复核来源。历史最多近 5 年，长区间降采样。
                    </li>
                  </ul>
                  <div className="flex flex-wrap items-center gap-3 pt-1 text-xs">
                    <Link
                      href="/methodology"
                      className="text-primary underline underline-offset-4 hover:text-primary/80 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40 rounded"
                    >
                      查看完整方法 →
                    </Link>
                    <span>不包含分红、保证金、展期滑点或交易成本假设。</span>
                  </div>
                </CardContent>
              </Card>
            </section>
          </div>
        </div>
      </div>
    </div>
  );
}
