"use client";

import {
  useEffect,
  useId,
  useMemo,
  useState,
  type ComponentType,
  type CSSProperties,
  type ReactNode,
} from "react";
import { useTheme } from "next-themes";
import { getChartTheme } from "@/lib/chart-theme";
import * as EChartModule from "@/components/EChart";
import {
  airbagPayoff,
  computeAnnualizedPct,
  computeBasis,
  computePremiumPct,
  computeRollCost,
  impliedRoe,
  positiveEmpiricalPercentile,
  riskContributionShares2,
  spearmanRankCorrelation,
  twoAssetErcWeights,
} from "@/lib/method-notes";

/* -------------------------------------------------------------------------- */
/* 图表适配与通用 UI                                                            */
/* -------------------------------------------------------------------------- */

interface ChartProps {
  option: Record<string, unknown>;
  style?: CSSProperties;
  height?: number;
  className?: string;
  notMerge?: boolean;
}

type ResolvedChart = ComponentType<ChartProps>;

const chartModule = EChartModule as unknown as {
  EChart?: ResolvedChart;
  default?: ResolvedChart;
};

const ResolvedEChart: ResolvedChart | undefined = chartModule.EChart ?? chartModule.default;

interface DemoPalette {
  primary: string;
  secondary: string;
  up: string;
  down: string;
  warning: string;
  text: string;
  subtext: string;
  axis: string;
  grid: string;
  tooltipBg: string;
  tooltipBorder: string;
}

function useDemoPalette(): DemoPalette {
  const { resolvedTheme } = useTheme();
  const dark = resolvedTheme === "dark";
  return useMemo(() => {
    // 与全站 ECharts 主题同源（chart-theme.ts），不再在组件内写死 hex。
    const t = getChartTheme(dark);
    return {
      primary: t.palette[0],
      secondary: t.palette[5] ?? t.palette[0],
      up: t.up,
      down: t.down,
      warning: t.palette[2],
      text: t.text,
      subtext: t.subtext,
      axis: t.axisLine,
      grid: t.splitLine,
      tooltipBg: t.tooltipBg,
      tooltipBorder: t.tooltipBorder,
    };
  }, [dark]);
}

function useReducedMotion(): boolean {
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

function M({ ml, label }: { ml: string; label: string }) {
  return (
    <span
      role="math"
      aria-label={label}
      className="inline-block align-middle [&_math]:inline"
      dangerouslySetInnerHTML={{
        __html: `<math xmlns="http://www.w3.org/1998/Math/MathML">${ml}</math>`,
      }}
    />
  );
}

function ChartFrame({
  option,
  label,
  height = 220,
}: {
  option: Record<string, unknown>;
  label: string;
  height?: number;
}) {
  const Chart = ResolvedEChart;
  return (
    <div role="img" aria-label={label} className="relative w-full" style={{ height }}>
      {Chart ? (
        <Chart option={option} style={{ width: "100%", height: "100%" }} />
      ) : (
        <div className="flex h-full items-center justify-center rounded-xl border border-dashed border-border text-xs text-muted-foreground">
          图表组件不可用，请查看下方数值与数据表。
        </div>
      )}
    </div>
  );
}

function DemoFrame({
  title,
  children,
  details,
  caption,
}: {
  title: string;
  children: ReactNode;
  details?: ReactNode;
  caption: string;
}) {
  return (
    <section
      aria-label={title}
      className="rounded-xl border border-primary/15 bg-card p-4 sm:p-5"
    >
      <div className="mb-4 flex flex-wrap items-start justify-between gap-2">
        <div>
          <div className="text-[11px] font-medium uppercase tracking-[0.16em] text-primary">
            Interactive · 算例
          </div>
          <h3 className="mt-1 text-base font-semibold tracking-tight text-foreground">{title}</h3>
        </div>
        <span className="rounded-full border border-border bg-background/80 px-2.5 py-1 text-[11px] text-muted-foreground">
          非实时 · 不构成预测
        </span>
      </div>
      {children}
      {details ? (
        <details className="mt-4 rounded-xl border border-border/70 bg-background/60 px-3 py-2 text-xs text-muted-foreground">
          <summary className="cursor-pointer font-medium text-foreground">查看算例数据表</summary>
          <div className="mt-2 overflow-x-auto">{details}</div>
        </details>
      ) : null}
      <p className="mt-3 text-[11px] leading-relaxed text-muted-foreground">{caption}</p>
    </section>
  );
}

function Metric({
  label,
  value,
  hint,
  tone = "default",
}: {
  label: string;
  value: string;
  hint?: ReactNode;
  tone?: "default" | "primary" | "up" | "down";
}) {
  const toneClass =
    tone === "primary"
      ? "text-primary"
      : tone === "up"
        ? "text-up"
        : tone === "down"
          ? "text-down"
          : "text-foreground";
  return (
    <div className="rounded-xl border border-border/70 bg-background/70 px-3 py-2">
      <div className="text-[11px] text-muted-foreground">{label}</div>
      <div className={`mt-0.5 font-mono text-base font-semibold tabular-nums ${toneClass}`}>
        {value}
      </div>
      {hint ? (
        <div className="mt-0.5 text-[11px] leading-relaxed text-muted-foreground">{hint}</div>
      ) : null}
    </div>
  );
}

function RangeControl({
  id,
  label,
  value,
  min,
  max,
  step,
  display,
  onChange,
}: {
  id: string;
  label: string;
  value: number;
  min: number;
  max: number;
  step: number;
  display: string;
  onChange: (value: number) => void;
}) {
  return (
    <div className="space-y-1">
      <div className="flex items-baseline justify-between gap-3">
        <label htmlFor={id} className="text-xs font-medium text-foreground">
          {label}
        </label>
        <output htmlFor={id} className="font-mono text-xs tabular-nums text-primary">
          {display}
        </output>
      </div>
      <input
        id={id}
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        aria-valuetext={display}
        onChange={(event) => onChange(Number(event.target.value))}
        className="w-full accent-[var(--primary)]"
      />
    </div>
  );
}

function signed(value: number, digits = 2, suffix = ""): string {
  const clean = Math.abs(value) < 1e-12 ? 0 : value;
  return `${clean > 0 ? "+" : ""}${clean.toFixed(digits)}${suffix}`;
}

function fixed(value: number, digits = 2, suffix = ""): string {
  const clean = Math.abs(value) < 1e-12 ? 0 : value;
  return `${clean.toFixed(digits)}${suffix}`;
}

/* -------------------------------------------------------------------------- */
/* 1. 指数估值                                                                  */
/* -------------------------------------------------------------------------- */

const PE_SAMPLE = [18.2, 21.5, 19.8, 25.1, 22.7, 17.4, 28.3, 23.9, 20.6, 26.8, 24.4, 16.9] as const;
const PB_SAMPLE = [2.4, 2.9, 2.6, 3.5, 3.1, 2.3, 4.0, 3.3, 2.8, 3.7, 3.2, 2.2] as const;

export function ValuationDemo() {
  const uid = useId();
  const palette = useDemoPalette();
  const reduced = useReducedMotion();
  const [pe, setPe] = useState(24.4);
  const [pb, setPb] = useState(3.2);
  const [sameBasis, setSameBasis] = useState(true);

  const peResult = useMemo(() => positiveEmpiricalPercentile(PE_SAMPLE, pe), [pe]);
  const pbResult = useMemo(() => positiveEmpiricalPercentile(PB_SAMPLE, pb), [pb]);
  const roe = useMemo(() => impliedRoe(pb, pe, sameBasis), [pb, pe, sameBasis]);

  const option = useMemo<Record<string, unknown>>(
    () => ({
      animation: !reduced,
      grid: { left: 8, right: 28, top: 18, bottom: 26, containLabel: true },
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "shadow" },
        backgroundColor: palette.tooltipBg,
        borderColor: palette.tooltipBorder,
        textStyle: { color: palette.text, fontSize: 12 },
      },
      xAxis: {
        type: "value",
        min: 0,
        max: 100,
        name: "分位（%）",
        nameLocation: "middle",
        nameGap: 24,
        nameTextStyle: { color: palette.subtext, fontSize: 11 },
        axisLabel: { color: palette.subtext, fontSize: 11, formatter: "{value}%" },
        splitLine: { lineStyle: { color: palette.grid } },
        axisLine: { show: false },
      },
      yAxis: {
        type: "category",
        data: ["PE", "PB"],
        axisLabel: { color: palette.text, fontSize: 12 },
        axisLine: { lineStyle: { color: palette.axis } },
        axisTick: { show: false },
      },
      series: [
        {
          type: "bar",
          barWidth: 18,
          data: [
            peResult ? Number(peResult.percentile.toFixed(1)) : null,
            pbResult ? Number(pbResult.percentile.toFixed(1)) : null,
          ],
          itemStyle: { color: palette.primary, borderRadius: [0, 6, 6, 0] },
          label: {
            show: true,
            position: "right",
            color: palette.text,
            fontSize: 11,
            formatter: "{c}%",
          },
        },
      ],
    }),
    [palette, reduced, peResult, pbResult],
  );

  return (
    <DemoFrame
      title="PE / PB midrank 经验分位"
      caption="12 个有效观测的教学算例，不是任何真实指数。分位公式与后端 valuation.py 相同（midrank，仅剔除缺失值）；分位只描述历史位置，不构成择时信号；行业热力等权、口径边界见下文。"
      details={
        <table className="w-full min-w-[420px] border-collapse text-left">
          <thead>
            <tr className="border-b border-border text-foreground">
              <th className="py-1.5 pr-3 font-medium">指标</th>
              <th className="py-1.5 pr-3 font-medium">当前值</th>
              <th className="py-1.5 pr-3 font-medium">有效样本数</th>
              <th className="py-1.5 pr-3 font-medium">≤ 当前个数</th>
              <th className="py-1.5 font-medium">分位</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border/60">
            <tr>
              <td className="py-1.5 pr-3">PE</td>
              <td className="py-1.5 pr-3 font-mono tabular-nums">{pe.toFixed(1)}</td>
              <td className="py-1.5 pr-3 font-mono tabular-nums">{peResult?.n ?? "—"}</td>
              <td className="py-1.5 pr-3 font-mono tabular-nums">{peResult?.count ?? "—"}</td>
              <td className="py-1.5 font-mono tabular-nums">
                {peResult ? `${peResult.percentile.toFixed(1)}%` : "—"}
              </td>
            </tr>
            <tr>
              <td className="py-1.5 pr-3">PB</td>
              <td className="py-1.5 pr-3 font-mono tabular-nums">{pb.toFixed(1)}</td>
              <td className="py-1.5 pr-3 font-mono tabular-nums">{pbResult?.n ?? "—"}</td>
              <td className="py-1.5 pr-3 font-mono tabular-nums">{pbResult?.count ?? "—"}</td>
              <td className="py-1.5 font-mono tabular-nums">
                {pbResult ? `${pbResult.percentile.toFixed(1)}%` : "—"}
              </td>
            </tr>
          </tbody>
        </table>
      }
    >
      <div className="grid gap-4 lg:grid-cols-[1.1fr_0.9fr]">
        <div>
          <ChartFrame
            option={option}
            label="PE 与 PB 正样本经验分位横向柱状图，横轴为 0 到 100%"
            height={170}
          />
          <div className="mt-3 grid gap-2 sm:grid-cols-2">
            <RangeControl
              id={`${uid}-pe`}
              label="当前 PE（算例）"
              value={pe}
              min={14}
              max={32}
              step={0.1}
              display={pe.toFixed(1)}
              onChange={setPe}
            />
            <RangeControl
              id={`${uid}-pb`}
              label="当前 PB（算例）"
              value={pb}
              min={1.8}
              max={4.2}
              step={0.1}
              display={pb.toFixed(1)}
              onChange={setPb}
            />
          </div>
          <label
            htmlFor={`${uid}-basis`}
            className="mt-3 inline-flex items-center gap-2 text-xs text-foreground"
          >
            <input
              id={`${uid}-basis`}
              type="checkbox"
              checked={sameBasis}
              onChange={(event) => setSameBasis(event.target.checked)}
              className="size-4 accent-[var(--primary)]"
            />
            PE 与 PB 同口径
          </label>
        </div>
        <div className="grid content-start gap-2">
          <Metric
            label="PE 正样本分位"
            value={peResult ? `${peResult.percentile.toFixed(1)}%` : "—"}
            hint={peResult ? `${peResult.count}/${peResult.n} 个正样本 ≤ 当前` : "当前值需为正"}
          />
          <Metric
            label="PB 正样本分位"
            value={pbResult ? `${pbResult.percentile.toFixed(1)}%` : "—"}
            hint={pbResult ? `${pbResult.count}/${pbResult.n} 个正样本 ≤ 当前` : "当前值需为正"}
          />
          <Metric
            label="隐含 ROE"
            value={roe != null ? `${(roe * 100).toFixed(2)}%` : "不计算"}
            hint={
              sameBasis ? (
                <>
                  <M
                    ml="<mfrac><mi>PB</mi><mi>PE</mi></mfrac>"
                    label="PB 除以 PE"
                  />{" "}
                  仅同口径成立，不是增长率
                </>
              ) : (
                "PE/PB 不同口径，不能相除"
              )
            }
            tone="primary"
          />
        </div>
      </div>
    </DemoFrame>
  );
}

/* -------------------------------------------------------------------------- */
/* 2. 风险平价                                                                  */
/* -------------------------------------------------------------------------- */

export function RiskParityDemo() {
  const uid = useId();
  const palette = useDemoPalette();
  const reduced = useReducedMotion();
  const [sigmaA, setSigmaA] = useState(20);
  const [sigmaB, setSigmaB] = useState(10);
  const [rho, setRho] = useState(0.2);
  const [weightA, setWeightA] = useState(50);

  const sA = sigmaA / 100;
  const sB = sigmaB / 100;
  const wA = weightA / 100;
  const wB = 1 - wA;

  const erc = useMemo(() => twoAssetErcWeights(sA, sB), [sA, sB]);
  const rc = useMemo(
    () => riskContributionShares2(wA, sA, sB, rho),
    [wA, sA, sB, rho],
  );
  const portVol = useMemo(() => {
    const variance =
      wA * wA * sA * sA + wB * wB * sB * sB + 2 * wA * wB * rho * sA * sB;
    return Math.sqrt(Math.max(variance, 0)) * 100;
  }, [wA, wB, sA, sB, rho]);

  const option = useMemo<Record<string, unknown>>(
    () => ({
      animation: !reduced,
      legend: {
        top: 0,
        textStyle: { color: palette.subtext, fontSize: 11 },
        itemWidth: 10,
        itemHeight: 6,
      },
      grid: { left: 8, right: 16, top: 34, bottom: 26, containLabel: true },
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "shadow" },
        backgroundColor: palette.tooltipBg,
        borderColor: palette.tooltipBorder,
        textStyle: { color: palette.text, fontSize: 12 },
      },
      xAxis: {
        type: "value",
        min: 0,
        max: 100,
        name: "百分比（%）",
        nameLocation: "middle",
        nameGap: 24,
        nameTextStyle: { color: palette.subtext, fontSize: 11 },
        axisLabel: { color: palette.subtext, fontSize: 11, formatter: "{value}%" },
        splitLine: { lineStyle: { color: palette.grid } },
      },
      yAxis: {
        type: "category",
        data: ["资产 A", "资产 B"],
        axisLabel: { color: palette.text, fontSize: 12 },
        axisLine: { lineStyle: { color: palette.axis } },
        axisTick: { show: false },
      },
      series: [
        {
          name: "权重（%）",
          type: "bar",
          barWidth: 14,
          data: [weightA, 100 - weightA],
          itemStyle: { color: palette.secondary, borderRadius: [0, 5, 5, 0] },
        },
        {
          name: "风险贡献（%）",
          type: "bar",
          barWidth: 14,
          data: rc
            ? [Number((rc[0] * 100).toFixed(1)), Number((rc[1] * 100).toFixed(1))]
            : [null, null],
          itemStyle: { color: palette.primary, borderRadius: [0, 5, 5, 0] },
        },
      ],
    }),
    [palette, reduced, rc, weightA],
  );

  const ercAText = erc ? fixed(erc[0] * 100, 1, "%") : "—";
  const ercBText = erc ? fixed(erc[1] * 100, 1, "%") : "—";

  return (
    <DemoFrame
      title="权重不等于风险贡献"
      caption="两资产长仓算例；年化波动与相关系数为输入假设，不是历史估计。ERC 目标权重为逆波动率归一，两资产下交叉项相消；默认偏离阈值 5.00 个百分点（5.00pp）与以下参数无关。"
      details={
        <table className="w-full min-w-[420px] border-collapse text-left">
          <thead>
            <tr className="border-b border-border text-foreground">
              <th className="py-1.5 pr-3 font-medium">资产</th>
              <th className="py-1.5 pr-3 font-medium">当前权重</th>
              <th className="py-1.5 pr-3 font-medium">当前风险贡献</th>
              <th className="py-1.5 font-medium">ERC 目标权重</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border/60">
            <tr>
              <td className="py-1.5 pr-3">资产 A</td>
              <td className="py-1.5 pr-3 font-mono tabular-nums">{weightA}%</td>
              <td className="py-1.5 pr-3 font-mono tabular-nums">
                {rc ? `${(rc[0] * 100).toFixed(1)}%` : "—"}
              </td>
              <td className="py-1.5 font-mono tabular-nums">{ercAText}</td>
            </tr>
            <tr>
              <td className="py-1.5 pr-3">资产 B</td>
              <td className="py-1.5 pr-3 font-mono tabular-nums">{100 - weightA}%</td>
              <td className="py-1.5 pr-3 font-mono tabular-nums">
                {rc ? `${(rc[1] * 100).toFixed(1)}%` : "—"}
              </td>
              <td className="py-1.5 font-mono tabular-nums">{ercBText}</td>
            </tr>
          </tbody>
        </table>
      }
    >
      <div className="grid gap-4 lg:grid-cols-[1.1fr_0.9fr]">
        <div>
          <ChartFrame
            option={option}
            label="资产 A 与 B 的当前权重和风险贡献百分比横向柱状图，横轴为 0 到 100%"
            height={180}
          />
          <div className="mt-3 grid gap-2 sm:grid-cols-2">
            <RangeControl
              id={`${uid}-sigma-a`}
              label="资产 A 年化波动"
              value={sigmaA}
              min={8}
              max={40}
              step={1}
              display={`${sigmaA.toFixed(0)}%`}
              onChange={setSigmaA}
            />
            <RangeControl
              id={`${uid}-sigma-b`}
              label="资产 B 年化波动"
              value={sigmaB}
              min={8}
              max={40}
              step={1}
              display={`${sigmaB.toFixed(0)}%`}
              onChange={setSigmaB}
            />
            <RangeControl
              id={`${uid}-rho`}
              label="相关系数 ρ"
              value={rho}
              min={-0.5}
              max={0.9}
              step={0.05}
              display={rho.toFixed(2)}
              onChange={setRho}
            />
            <RangeControl
              id={`${uid}-weight-a`}
              label="资产 A 当前权重"
              value={weightA}
              min={0}
              max={100}
              step={1}
              display={`${weightA}%`}
              onChange={setWeightA}
            />
          </div>
        </div>
        <div className="grid content-start gap-2">
          <Metric
            label="ERC 目标权重（A / B）"
            value={`${ercAText} / ${ercBText}`}
            hint={
              <>
                两资产：{" "}
                <M
                  ml="<mfrac><msub><mi>σ</mi><mi>B</mi></msub><mrow><msub><mi>σ</mi><mi>A</mi></msub><mo>+</mo><msub><mi>σ</mi><mi>B</mi></msub></mrow></mfrac>"
                  label="资产 A 的 ERC 权重等于 sigma_B 除以 sigma_A 加 sigma_B"
                />{" "}
                与 ρ 无关
              </>
            }
            tone="primary"
          />
          <Metric
            label="当前风险贡献（A / B）"
            value={rc ? `${(rc[0] * 100).toFixed(1)}% / ${(rc[1] * 100).toFixed(1)}%` : "—"}
            hint="RC_i = w_i(Σw)_i / wᵀΣw，合计 100%"
          />
          <Metric
            label="组合年化波动（算例）"
            value={fixed(portVol, 2, "%")}
            hint="由输入波动与 ρ 计算，不含交易成本"
          />
        </div>
      </div>
    </DemoFrame>
  );
}

/* -------------------------------------------------------------------------- */
/* 3. 股指期货                                                                  */
/* -------------------------------------------------------------------------- */

export function CffexDemo() {
  const uid = useId();
  const palette = useDemoPalette();
  const reduced = useReducedMotion();
  const [spot, setSpot] = useState(4000);
  const [nearOffset, setNearOffset] = useState(60);
  const [farOffset, setFarOffset] = useState(120);
  const [days, setDays] = useState(30);

  const near = spot + nearOffset;
  const far = spot + farOffset;
  const basis = useMemo(() => computeBasis(spot, near), [spot, near]);
  const premium = useMemo(() => computePremiumPct(near, spot), [near, spot]);
  const ann = useMemo(() => computeAnnualizedPct(premium, days), [premium, days]);
  const roll = useMemo(() => computeRollCost(near, far, spot), [near, far, spot]);

  const option = useMemo<Record<string, unknown>>(
    () => ({
      animation: !reduced,
      grid: { left: 8, right: 16, top: 26, bottom: 18, containLabel: true },
      tooltip: {
        trigger: "axis",
        backgroundColor: palette.tooltipBg,
        borderColor: palette.tooltipBorder,
        textStyle: { color: palette.text, fontSize: 12 },
      },
      xAxis: {
        type: "category",
        data: ["现货 S", "近月 F", "远月 F"],
        axisLabel: { color: palette.text, fontSize: 11 },
        axisLine: { lineStyle: { color: palette.axis } },
        axisTick: { show: false },
      },
      yAxis: {
        type: "value",
        scale: true,
        name: "点位",
        nameTextStyle: { color: palette.subtext, fontSize: 11 },
        axisLabel: { color: palette.subtext, fontSize: 11 },
        splitLine: { lineStyle: { color: palette.grid } },
        axisLine: { lineStyle: { color: palette.axis } },
      },
      series: [
        {
          name: "点位",
          type: "line",
          data: [spot, near, far],
          symbol: "circle",
          symbolSize: 7,
          lineStyle: { color: palette.primary, width: 2 },
          itemStyle: { color: palette.primary },
          label: {
            show: true,
            position: "top",
            color: palette.text,
            fontSize: 11,
            formatter: "{c}",
          },
        },
      ],
    }),
    [palette, reduced, spot, near, far],
  );

  // 升贴水状态由升贴水率（F/S − 1）决定；基差按 S − F 口径（正=贴水）。
  const basisTone = premium != null && premium > 0 ? "up" : premium != null && premium < 0 ? "down" : "default";
  const basisState = premium == null ? "—" : premium > 0 ? "升水" : premium < 0 ? "贴水" : "平水";

  return (
    <DemoFrame
      title="期限结构与展期成本"
      caption="算例参数，不是实时行情。年化采用 ACT/365；到期天数 ≤ 0 或未知时不年化；展期成本按现货归一，便于与升贴水率同屏比较。"
      details={
        <table className="w-full min-w-[420px] border-collapse text-left">
          <thead>
            <tr className="border-b border-border text-foreground">
              <th className="py-1.5 pr-3 font-medium">项目</th>
              <th className="py-1.5 font-medium">算例值</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border/60">
            <tr>
              <td className="py-1.5 pr-3">现货 S / 近月 F / 远月 F</td>
              <td className="py-1.5 font-mono tabular-nums">
                {spot} / {near} / {far} 点
              </td>
            </tr>
            <tr>
              <td className="py-1.5 pr-3">近月基差 S − F</td>
              <td className="py-1.5 font-mono tabular-nums">
                {basis != null ? `${signed(basis, 0, " 点")}（${basisState}）` : "—"}
              </td>
            </tr>
            <tr>
              <td className="py-1.5 pr-3">升贴水率</td>
              <td className="py-1.5 font-mono tabular-nums">
                {premium != null ? signed(premium, 2, "%") : "—"}
              </td>
            </tr>
            <tr>
              <td className="py-1.5 pr-3">年化升贴水（{days} 天）</td>
              <td className="py-1.5 font-mono tabular-nums">
                {ann != null ? signed(ann, 2, "%/年") : "—"}
              </td>
            </tr>
            <tr>
              <td className="py-1.5 pr-3">多头 / 空头展期成本</td>
              <td className="py-1.5 font-mono tabular-nums">
                {roll.longCostPct != null ? signed(roll.longCostPct, 2, "%") : "—"} /{" "}
                {roll.shortCostPct != null ? signed(roll.shortCostPct, 2, "%") : "—"}
              </td>
            </tr>
          </tbody>
        </table>
      }
    >
      <div className="grid gap-4 lg:grid-cols-[1.1fr_0.9fr]">
        <div>
          <ChartFrame
            option={option}
            label="现货、近月期货与远月期货点位折线图，纵轴单位为点"
            height={180}
          />
          <div className="mt-3 grid gap-2 sm:grid-cols-2">
            <RangeControl
              id={`${uid}-spot`}
              label="现货 S（算例）"
              value={spot}
              min={3000}
              max={6000}
              step={10}
              display={`${spot.toFixed(0)} 点`}
              onChange={setSpot}
            />
            <RangeControl
              id={`${uid}-near-offset`}
              label="近月相对现货（点）"
              value={nearOffset}
              min={-150}
              max={150}
              step={5}
              display={signed(nearOffset, 0, " 点")}
              onChange={setNearOffset}
            />
            <RangeControl
              id={`${uid}-far-offset`}
              label="远月相对现货（点）"
              value={farOffset}
              min={-150}
              max={300}
              step={5}
              display={signed(farOffset, 0, " 点")}
              onChange={setFarOffset}
            />
            <RangeControl
              id={`${uid}-days`}
              label="到期天数（自然日）"
              value={days}
              min={10}
              max={90}
              step={1}
              display={`${days} 天`}
              onChange={setDays}
            />
          </div>
        </div>
        <div className="grid content-start gap-2">
          <Metric
            label="近月基差 S − F"
            value={basis != null ? signed(basis, 0, " 点") : "—"}
            hint={basisState}
            tone={basisTone}
          />
          <Metric
            label="升贴水率（正=升水）"
            value={premium != null ? signed(premium, 2, "%") : "—"}
            hint="(F / S − 1) × 100%"
          />
          <Metric
            label="年化升贴水（ACT/365）"
            value={ann != null ? signed(ann, 2, "%/年") : "—"}
            hint="到期天数 ≤ 0 不年化"
          />
          <div className="grid grid-cols-2 gap-2">
            <Metric
              label="多头展期成本"
              value={roll.longCostPct != null ? signed(roll.longCostPct, 2, "%") : "—"}
              hint="(远−近) / 现货；正=成本，负=收益"
              tone={roll.longCostPct == null ? "default" : roll.longCostPct > 0 ? "down" : roll.longCostPct < 0 ? "up" : "default"}
            />
            <Metric
              label="空头展期成本"
              value={roll.shortCostPct != null ? signed(roll.shortCostPct, 2, "%") : "—"}
              hint="取反；正=成本，负=收益"
              tone={roll.shortCostPct == null ? "default" : roll.shortCostPct > 0 ? "down" : roll.shortCostPct < 0 ? "up" : "default"}
            />
          </div>
        </div>
      </div>
    </DemoFrame>
  );
}

/* -------------------------------------------------------------------------- */
/* 4. 加密货币                                                                  */
/* -------------------------------------------------------------------------- */

const FACTOR_SAMPLE = [0.2, 0.8, -0.1, 0.5, 0.9, 0.3] as const;
const DEFAULT_FORWARD_RETURNS = [2.4, 5.0, -1.2, 3.1, 6.2, 1.6] as const;

export function CryptoDemo() {
  const palette = useDemoPalette();
  const reduced = useReducedMotion();
  const [forwardReturns, setForwardReturns] = useState<number[]>([...DEFAULT_FORWARD_RETURNS]);

  const ic = useMemo(
    () => spearmanRankCorrelation(FACTOR_SAMPLE, forwardReturns),
    [forwardReturns],
  );

  const option = useMemo<Record<string, unknown>>(
    () => ({
      animation: !reduced,
      grid: { left: 8, right: 18, top: 28, bottom: 28, containLabel: true },
      tooltip: {
        trigger: "item",
        backgroundColor: palette.tooltipBg,
        borderColor: palette.tooltipBorder,
        textStyle: { color: palette.text, fontSize: 12 },
      },
      xAxis: {
        type: "value",
        scale: true,
        name: "因子值（算例）",
        nameLocation: "middle",
        nameGap: 24,
        nameTextStyle: { color: palette.subtext, fontSize: 11 },
        axisLabel: { color: palette.subtext, fontSize: 11 },
        splitLine: { lineStyle: { color: palette.grid } },
      },
      yAxis: {
        type: "value",
        scale: true,
        name: "未来 h 日收益（%）",
        nameTextStyle: { color: palette.subtext, fontSize: 11 },
        axisLabel: { color: palette.subtext, fontSize: 11 },
        splitLine: { lineStyle: { color: palette.grid } },
      },
      series: [
        {
          type: "scatter",
          symbolSize: 11,
          data: FACTOR_SAMPLE.map((x, index) => ({
            name: `Q${index + 1}`,
            value: [x, forwardReturns[index] ?? 0],
          })),
          itemStyle: { color: palette.primary, borderColor: palette.tooltipBg, borderWidth: 1 },
          label: {
            show: true,
            position: "top",
            color: palette.text,
            fontSize: 10,
            formatter: "{b}",
          },
        },
      ],
    }),
    [palette, reduced, forwardReturns],
  );

  const updateReturn = (index: number, raw: string) => {
    const next = Number(raw);
    setForwardReturns((previous) =>
      previous.map((value, currentIndex) =>
        currentIndex === index ? (Number.isFinite(next) ? next : 0) : value,
      ),
    );
  };

  return (
    <DemoFrame
      title="非重叠样本的 Spearman IC / ICIR"
      caption="教学算例，非 BTC/ETH 实盘。每个点是一个非重叠样本（相邻样本间隔 ≥ 前瞻期限 h，h ∈ {3,7,14,30} 日）；若收益标签窗口重叠，同一段行情会被重复计入，不能当作独立样本。ICIR 按标签成熟日所在半年度分块计算。IC/ICIR 是历史描述，不构成样本外承诺或收益预测。"
      details={
        <table className="w-full min-w-[380px] border-collapse text-left">
          <thead>
            <tr className="border-b border-border text-foreground">
              <th className="py-1.5 pr-3 font-medium">样本</th>
              <th className="py-1.5 pr-3 font-medium">因子值（算例）</th>
              <th className="py-1.5 font-medium">未来 h 日收益（%）</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border/60">
            {FACTOR_SAMPLE.map((factor, index) => (
              <tr key={index}>
                <td className="py-1.5 pr-3">Q{index + 1}</td>
                <td className="py-1.5 pr-3 font-mono tabular-nums">{factor.toFixed(1)}</td>
                <td className="py-1.5 font-mono tabular-nums">
                  {(forwardReturns[index] ?? 0).toFixed(1)}%
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      }
    >
      <div className="grid gap-4 lg:grid-cols-[1.1fr_0.9fr]">
        <div>
          <ChartFrame
            option={option}
            label="六个非重叠样本的因子值与未来 h 日收益散点图，纵轴单位为百分比"
            height={190}
          />
          <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-3">
            {forwardReturns.map((value, index) => (
              <label
                key={index}
                className="flex items-center gap-2 rounded-lg border border-border/70 bg-background/60 px-2.5 py-1.5 text-[11px]"
              >
                <span className="text-muted-foreground">Q{index + 1}</span>
                <input
                  type="number"
                  step={0.1}
                  value={value}
                  aria-label={`第 ${index + 1} 个非重叠样本的未来 h 日收益（%）`}
                  onChange={(event) => updateReturn(index, event.target.value)}
                  className="min-w-0 flex-1 bg-transparent text-right font-mono text-xs tabular-nums text-foreground outline-none"
                />
                <span className="text-muted-foreground">%</span>
              </label>
            ))}
          </div>
          <button
            type="button"
            onClick={() => setForwardReturns([...DEFAULT_FORWARD_RETURNS])}
            className="mt-2 rounded-lg border border-border bg-background px-2.5 py-1 text-[11px] font-medium text-muted-foreground transition-colors hover:text-foreground"
          >
            重置算例
          </button>
        </div>
        <div className="grid content-start gap-2">
          <Metric
            label="Spearman IC（6 个非重叠样本）"
            value={ic != null ? fixed(ic, 3) : "—"}
            hint="秩相关，取值 [-1, 1]"
            tone="primary"
          />
          <Metric
            label="非重叠样本数"
            value="6"
            hint="相邻样本间隔 ≥ h；不把重叠标签计为独立样本"
          />
          <Metric
            label="ICIR"
            value="见公式"
            hint="按半年度分块的块 IC 均值 / 标准差；需 ≥2 个块"
          />
          <div className="rounded-xl border border-border/70 bg-background/60 p-3 text-[11px] leading-relaxed text-muted-foreground">
            <span className="font-medium text-foreground">总 OI 口径：</span>
            全市场 OI（BINANCE_TOTAL）来自 5 分钟快照日终口径；BTC/ETH 单币 OI 与大户多空比来自 Binance Vision 日频 metrics（complete=true）；不补零、不前向填充。
          </div>
        </div>
      </div>
    </DemoFrame>
  );
}

/* -------------------------------------------------------------------------- */
/* 5. 场外衍生品定价                                                            */
/* -------------------------------------------------------------------------- */

const AIRBAG_S0 = 100;
const AIRBAG_STRIKE = 100;
const AIRBAG_BARRIER = 70;
const AIRBAG_NOTIONAL = 100;

function airbagExamplePayoff(terminal: number, touched: boolean): number {
  return (
    airbagPayoff({
      terminal,
      s0: AIRBAG_S0,
      strike: AIRBAG_STRIKE,
      callParti: 1,
      resetCallParti: 1,
      knockinParti: 1,
      notional: AIRBAG_NOTIONAL,
      touched,
      discount: 1,
    }) ?? Number.NaN
  );
}

export function OtcDemo() {
  const uid = useId();
  const palette = useDemoPalette();
  const reduced = useReducedMotion();
  const [terminal, setTerminal] = useState(100);
  const [touched, setTouched] = useState(false);

  const effectiveTouched = touched || terminal <= AIRBAG_BARRIER;
  const currentPayoff = airbagExamplePayoff(terminal, effectiveTouched);

  const option = useMemo<Record<string, unknown>>(() => {
    const xs = Array.from({ length: 21 }, (_, index) => 50 + index * 5);
    const touchedCurve = xs.map((x) => [x, airbagExamplePayoff(x, true)]);
    const untouchedCurve = xs.map((x) => [
      x,
      x < AIRBAG_BARRIER ? null : airbagExamplePayoff(x, false),
    ]);
    return {
      animation: !reduced,
      legend: {
        top: 0,
        textStyle: { color: palette.subtext, fontSize: 11 },
        itemWidth: 12,
        itemHeight: 6,
      },
      grid: { left: 8, right: 18, top: 36, bottom: 28, containLabel: true },
      tooltip: {
        trigger: "axis",
        backgroundColor: palette.tooltipBg,
        borderColor: palette.tooltipBorder,
        textStyle: { color: palette.text, fontSize: 12 },
      },
      xAxis: {
        type: "value",
        min: 50,
        max: 150,
        name: "到期标的价格（点）",
        nameLocation: "middle",
        nameGap: 24,
        nameTextStyle: { color: palette.subtext, fontSize: 11 },
        axisLabel: { color: palette.subtext, fontSize: 11 },
        splitLine: { lineStyle: { color: palette.grid } },
      },
      yAxis: {
        type: "value",
        name: "支付（每 100 名义）",
        nameTextStyle: { color: palette.subtext, fontSize: 11 },
        axisLabel: { color: palette.subtext, fontSize: 11 },
        splitLine: { lineStyle: { color: palette.grid } },
      },
      series: [
        {
          name: "未敲入",
          type: "line",
          showSymbol: false,
          connectNulls: false,
          data: untouchedCurve,
          lineStyle: { color: palette.primary, width: 2 },
          itemStyle: { color: palette.primary },
        },
        {
          name: "曾敲入",
          type: "line",
          showSymbol: false,
          connectNulls: false,
          data: touchedCurve,
          lineStyle: { color: palette.warning, width: 2, type: "dashed" },
          itemStyle: { color: palette.warning },
        },
        {
          name: "当前算例",
          type: "scatter",
          symbolSize: 10,
          data: [[terminal, currentPayoff]],
          itemStyle: { color: palette.text },
        },
      ],
    };
  }, [palette, reduced, terminal, currentPayoff]);

  const branch = effectiveTouched
    ? terminal >= AIRBAG_STRIKE
      ? "曾敲入且不低于行权价：reset 参与率"
      : "曾敲入且低于行权价：knock-in 参与率"
    : terminal >= AIRBAG_STRIKE
      ? "未敲入且不低于行权价：call 参与率"
      : "未敲入且低于行权价：支付 0";

  return (
    <DemoFrame
      title="气囊到期支付算例"
      caption="条款为教学算例：S0 = K = 100，障碍 = 70，参与率均为 1，名义 = 100，折现 = 1；非报价。实际定价需走 MC / 解析 / 数值积分，并受下文引擎能力限制。"
      details={
        <table className="w-full min-w-[420px] border-collapse text-left">
          <thead>
            <tr className="border-b border-border text-foreground">
              <th className="py-1.5 pr-3 font-medium">状态</th>
              <th className="py-1.5 pr-3 font-medium">到期价（点）</th>
              <th className="py-1.5 font-medium">支付（每 100 名义）</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border/60">
            <tr>
              <td className="py-1.5 pr-3">未敲入</td>
              <td className="py-1.5 pr-3 font-mono tabular-nums">{terminal}</td>
              <td className="py-1.5 font-mono tabular-nums">
                {terminal < AIRBAG_BARRIER
                  ? "不适用（到期价 ≤ 障碍必曾敲入）"
                  : signed(airbagExamplePayoff(terminal, false), 2, " 元")}
              </td>
            </tr>
            <tr>
              <td className="py-1.5 pr-3">曾敲入</td>
              <td className="py-1.5 pr-3 font-mono tabular-nums">{terminal}</td>
              <td className="py-1.5 font-mono tabular-nums">
                {signed(airbagExamplePayoff(terminal, true), 2, " 元")}
              </td>
            </tr>
          </tbody>
        </table>
      }
    >
      <div className="grid gap-4 lg:grid-cols-[1.1fr_0.9fr]">
        <div>
          <ChartFrame
            option={option}
            label="气囊到期支付曲线：未敲入与曾敲入两条分段线，横轴为到期标的价格，纵轴为每 100 名义支付"
            height={210}
          />
          <div className="mt-3">
            <RangeControl
              id={`${uid}-terminal`}
              label="到期标的价格（算例）"
              value={terminal}
              min={50}
              max={150}
              step={1}
              display={`${terminal.toFixed(0)} 点`}
              onChange={setTerminal}
            />
          </div>
          <label
            htmlFor={`${uid}-touched`}
            className="mt-3 inline-flex items-center gap-2 text-xs text-foreground"
          >
            <input
              id={`${uid}-touched`}
              type="checkbox"
              checked={effectiveTouched}
              disabled={terminal <= AIRBAG_BARRIER}
              onChange={(event) => setTouched(event.target.checked)}
              className="size-4 accent-[var(--primary)]"
            />
            曾敲入障碍（{AIRBAG_BARRIER}）
          </label>
          {terminal <= AIRBAG_BARRIER ? (
            <p className="mt-1 text-[11px] text-muted-foreground">
              到期价 ≤ 障碍，必然曾敲入，自动计入敲入分支。
            </p>
          ) : null}
        </div>
        <div className="grid content-start gap-2">
          <Metric
            label="当前到期支付"
            value={Number.isFinite(currentPayoff) ? signed(currentPayoff, 2, " 元") : "—"}
            hint="每 100 名义；非折现"
            tone={currentPayoff < 0 ? "down" : currentPayoff > 0 ? "up" : "default"}
          />
          <Metric
            label="状态"
            value={effectiveTouched ? "曾敲入" : "未敲入"}
            hint={branch}
            tone={effectiveTouched ? "primary" : "default"}
          />
          <div className="rounded-xl border border-border/70 bg-background/60 p-3 text-[11px] leading-relaxed text-muted-foreground">
            <span className="font-medium text-foreground">双时钟：</span>
            票息/应计默认 ACT/365；折现与路径默认 BUS/252；观察日按交易日历 following 顺延，历史触碰只看到估值截止日。
          </div>
        </div>
      </div>
    </DemoFrame>
  );
}
