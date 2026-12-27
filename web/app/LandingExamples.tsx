"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Check, Copy, RotateCcw } from "lucide-react";

const INPUT_CLASS =
  "h-9 w-full rounded-lg border border-border bg-background px-3 font-mono text-sm tabular-nums text-foreground transition-colors placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background";

function NumField({
  label,
  unit,
  value,
  onChange,
}: {
  label: string;
  unit?: string;
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <label className="block space-y-1.5">
      <span className="flex items-center justify-between gap-2 text-[11px] font-medium text-muted-foreground">
        <span>{label}</span>
        {unit ? <span className="font-normal opacity-70">{unit}</span> : null}
      </span>
      <input
        className={INPUT_CLASS}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        inputMode="decimal"
        autoComplete="off"
        spellCheck={false}
      />
    </label>
  );
}

const parsePositive = (value: string): number | null => {
  const normalized = value.replace(/,/g, "").trim();
  if (!normalized) return null;
  const parsed = Number(normalized);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
};

const fmtNum = (value: number | null, digits = 2) =>
  value === null || !Number.isFinite(value)
    ? "—"
    : value.toLocaleString("zh-CN", {
        minimumFractionDigits: digits,
        maximumFractionDigits: digits,
      });

const fmtPct = (value: number | null) =>
  value === null || !Number.isFinite(value)
    ? "—"
    : `${value > 0 ? "+" : ""}${value.toFixed(2)}%`;

const toneClass = (value: number | null) =>
  value === null
    ? "text-muted-foreground"
    : value > 0
      ? "text-up"
      : value < 0
        ? "text-down"
        : "text-foreground";

type BasisInputs = {
  spot: string;
  near: string;
  far: string;
  nearDays: string;
  farDays: string;
};

const BASIS_DEFAULT: BasisInputs = {
  spot: "4000",
  near: "3980",
  far: "3940",
  nearDays: "30",
  farDays: "120",
};

function BasisChart({
  spot,
  near,
  far,
  nearDays,
  farDays,
}: {
  spot: number;
  near: number;
  far: number;
  nearDays: number;
  farDays: number;
}) {
  const W = 360;
  const H = 190;
  const left = 52;
  const right = 344;
  const top = 22;
  const bottom = 142;
  const values = [spot, near, far];
  const minValue = Math.min(...values);
  const maxValue = Math.max(...values);
  const pad =
    maxValue === minValue
      ? Math.max(maxValue * 0.01, 1)
      : (maxValue - minValue) * 0.18;
  const yMin = minValue - pad;
  const yMax = maxValue + pad;
  const y = (value: number) =>
    top + ((yMax - value) / (yMax - yMin)) * (bottom - top);
  const xs = [left, (left + right) / 2, right];
  const points = [
    { x: xs[0], y: y(spot), label: "现货", sub: "0 天" },
    { x: xs[1], y: y(near), label: "近月", sub: `${nearDays} 天` },
    { x: xs[2], y: y(far), label: "远月", sub: `${farDays} 天` },
  ];
  const linePath = points
    .map((point, index) => `${index === 0 ? "M" : "L"} ${point.x.toFixed(1)} ${point.y.toFixed(1)}`)
    .join(" ");
  const areaPath = `${linePath} L ${right} ${bottom} L ${left} ${bottom} Z`;
  const ticks = [0, 0.5, 1].map((ratio) => ({
    y: top + ratio * (bottom - top),
    value: yMax - ratio * (yMax - yMin),
  }));

  return (
    <svg
      viewBox={`0 0 ${W} ${H}`}
      className="h-auto w-full font-mono"
      role="img"
      aria-label={`算例期限结构：现货 ${fmtNum(spot)}，近月 ${fmtNum(near)}（${nearDays} 天），远月 ${fmtNum(far)}（${farDays} 天）`}
    >
      <text x={left} y={12} fontSize={10} fill="var(--muted-foreground)">
        点位
      </text>
      {ticks.map((tick) => (
        <g key={tick.y}>
          <line
            x1={left}
            x2={right}
            y1={tick.y}
            y2={tick.y}
            stroke="var(--border)"
            strokeDasharray="2 4"
          />
          <text
            x={left - 8}
            y={tick.y + 3}
            textAnchor="end"
            fontSize={10}
            fill="var(--muted-foreground)"
          >
            {Math.round(tick.value)}
          </text>
        </g>
      ))}
      <line x1={left} x2={left} y1={top} y2={bottom} stroke="var(--border)" />
      <line x1={left} x2={right} y1={bottom} y2={bottom} stroke="var(--border)" />
      <path d={areaPath} fill="var(--primary)" opacity={0.08} />
      <path
        d={linePath}
        fill="none"
        stroke="var(--primary)"
        strokeWidth={2}
        vectorEffect="non-scaling-stroke"
      />
      {points.map((point) => (
        <g key={point.label}>
          <circle
            cx={point.x}
            cy={point.y}
            r={3.5}
            fill="var(--primary)"
            stroke="var(--card)"
            strokeWidth={2}
          />
          <text
            x={point.x}
            y={bottom + 20}
            textAnchor="middle"
            fontSize={10}
            fill="var(--foreground)"
          >
            {point.label}
          </text>
          <text
            x={point.x}
            y={bottom + 35}
            textAnchor="middle"
            fontSize={10}
            fill="var(--muted-foreground)"
          >
            {point.sub}
          </text>
        </g>
      ))}
    </svg>
  );
}

export function BasisCalculator() {
  const [inputs, setInputs] = useState<BasisInputs>(BASIS_DEFAULT);
  const update = (key: keyof BasisInputs, value: string) =>
    setInputs((previous) => ({ ...previous, [key]: value }));

  const spot = parsePositive(inputs.spot);
  const near = parsePositive(inputs.near);
  const far = parsePositive(inputs.far);
  const nearDays = parsePositive(inputs.nearDays);
  const farDays = parsePositive(inputs.farDays);

  const nearBasis = spot !== null && near !== null ? near - spot : null;
  const farBasis = spot !== null && far !== null ? far - spot : null;
  const nearPct = nearBasis !== null && spot !== null ? (nearBasis / spot) * 100 : null;
  const farPct = farBasis !== null && spot !== null ? (farBasis / spot) * 100 : null;
  const nearAnnual = nearPct !== null && nearDays !== null ? nearPct * (365 / nearDays) : null;
  const farAnnual = farPct !== null && farDays !== null ? farPct * (365 / farDays) : null;
  const rollSpread = near !== null && far !== null ? far - near : null;
  const rollPct =
    rollSpread !== null && near !== null ? (rollSpread / near) * 100 : null;
  const dayGap = nearDays !== null && farDays !== null ? farDays - nearDays : null;
  const rollAnnual =
    rollPct !== null && dayGap !== null && dayGap > 0
      ? rollPct * (365 / dayGap)
      : null;

  const canChart =
    spot !== null &&
    near !== null &&
    far !== null &&
    nearDays !== null &&
    farDays !== null &&
    farDays > nearDays;

  const stats = [
    {
      label: "近月基差",
      value: nearBasis,
      unit: "点",
      sub: `${fmtPct(nearPct)} · 年化 ${fmtPct(nearAnnual)}`,
    },
    {
      label: "远月基差",
      value: farBasis,
      unit: "点",
      sub: `${fmtPct(farPct)} · 年化 ${fmtPct(farAnnual)}`,
    },
    {
      label: "展期价差",
      value: rollSpread,
      unit: "点",
      sub: `${fmtPct(rollPct)} · 年化 ${fmtPct(rollAnnual)}`,
    },
    {
      label: "远月年化基差",
      value: farAnnual,
      unit: "%",
      sub: `剩余 ${fmtNum(farDays, 0)} 天`,
    },
  ];

  return (
    <div className="relative overflow-hidden rounded-2xl border border-border bg-card p-6 sm:p-8">
      <div
        className="pointer-events-none absolute -right-16 -top-16 h-48 w-48 rounded-full bg-primary/10 blur-3xl"
        aria-hidden="true"
      />
      <div className="relative flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-lg font-medium">基差与展期算例</h3>
          <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
            改现货、近远月与剩余天数，看基差、年化与展期价差。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <span className="rounded-full bg-primary/10 px-2.5 py-1 text-[11px] font-medium text-primary">
            算例 · 非实时行情
          </span>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="h-8 rounded-full px-2.5"
            onClick={() => setInputs(BASIS_DEFAULT)}
          >
            <RotateCcw className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
            恢复
          </Button>
        </div>
      </div>

      <div className="relative mt-5 grid grid-cols-2 gap-3 sm:grid-cols-5">
        <NumField label="现货" unit="点" value={inputs.spot} onChange={(value) => update("spot", value)} />
        <NumField label="近月" unit="点" value={inputs.near} onChange={(value) => update("near", value)} />
        <NumField label="远月" unit="点" value={inputs.far} onChange={(value) => update("far", value)} />
        <NumField label="近月天数" unit="天" value={inputs.nearDays} onChange={(value) => update("nearDays", value)} />
        <NumField label="远月天数" unit="天" value={inputs.farDays} onChange={(value) => update("farDays", value)} />
      </div>

      <div className="relative mt-5 grid grid-cols-2 gap-3">
        {stats.map((stat) => (
          <div
            key={stat.label}
            className="rounded-xl border border-border/60 bg-bg-subtle/40 px-4 py-3"
          >
            <div className="text-[11px] text-muted-foreground">{stat.label}</div>
            <div className={`mt-1 font-mono text-lg font-semibold tabular-nums ${toneClass(stat.value)}`}>
              {fmtNum(stat.value)}
              <span className="ml-1 text-xs font-normal text-muted-foreground">{stat.unit}</span>
            </div>
            <div className="mt-0.5 text-[11px] tabular-nums text-muted-foreground">{stat.sub}</div>
          </div>
        ))}
      </div>

      <div className="relative mt-5 rounded-xl border border-border/60 bg-bg-subtle/30 p-2 sm:p-3">
        {canChart ? (
          <BasisChart
            spot={spot}
            near={near}
            far={far}
            nearDays={nearDays}
            farDays={farDays}
          />
        ) : (
          <div className="flex h-44 items-center justify-center px-4 text-center text-xs text-muted-foreground">
            请输入有效正数，且远月剩余天数大于近月后显示期限结构。
          </div>
        )}
      </div>

      <p className="relative mt-3 text-[11px] leading-relaxed text-muted-foreground">
        基差 = 期货 − 现货；年化 = 基差 ÷ 现货 × 365 ÷ 剩余天数；展期价差 = 远月 − 近月。四合约口径为当月、次月、当季、次季，本算例用近月与远月两点演示。默认值为算例，不代表实时行情。
      </p>
    </div>
  );
}

type StructureKey = "snowball" | "phoenix" | "airbag" | "barrier";

interface StructureConfig {
  label: string;
  scenario: string;
  description: string;
  formula: string;
  barrier: number;
  barrierLabel: string;
  payoff: (spotPercent: number) => number;
}

const STRUCTURES: Record<StructureKey, StructureConfig> = {
  snowball: {
    label: "雪球",
    scenario: "已敲入 · 未敲出 · 不含票息",
    description:
      "到期价低于期初时，本金跟随跌幅；高于或等于期初时回到 100。若未敲入，本金为 100；票息与提前敲出路径不在图中。",
    formula: "S_T < 100 → S_T；S_T ≥ 100 → 100",
    barrier: 75,
    barrierLabel: "敲入线 75%（示例）",
    payoff: (spotPercent) => (spotPercent < 100 ? spotPercent : 100),
  },
  phoenix: {
    label: "凤凰",
    scenario: "已敲入 · 未敲出 · 不含期间票息",
    description:
      "期间派息看观察日价格是否达到派息线；到期本金在已敲入且低于期初时承担跌幅。图中只画到期本金路径。",
    formula: "到期本金：S_T < 100 → S_T；S_T ≥ 100 → 100",
    barrier: 80,
    barrierLabel: "派息线 80%（示例）",
    payoff: (spotPercent) => (spotPercent < 100 ? spotPercent : 100),
  },
  airbag: {
    label: "气囊",
    scenario: "示例条款 · 不含票息",
    description:
      "到期价在 80–100 之间时，下行由气囊保护回到 100；高于 100 参与上涨；低于 80 承担下跌。",
    formula: "S_T < 80 → S_T；80 ≤ S_T ≤ 100 → 100；S_T > 100 → S_T",
    barrier: 80,
    barrierLabel: "敲入线 80%（示例）",
    payoff: (spotPercent) =>
      spotPercent < 80 ? spotPercent : spotPercent <= 100 ? 100 : spotPercent,
  },
  barrier: {
    label: "障碍",
    scenario: "向上敲出 · 不含票息",
    description:
      "到期价低于 100 时保本；100–120 之间参与上涨；达到或超过 120 触发敲出，到期回到 100。",
    formula: "S_T < 100 → 100；100 ≤ S_T < 120 → S_T；S_T ≥ 120 → 100",
    barrier: 120,
    barrierLabel: "敲出线 120%（示例）",
    payoff: (spotPercent) =>
      spotPercent < 100 ? 100 : spotPercent < 120 ? spotPercent : 100,
  },
};

const STRUCTURE_KEYS: StructureKey[] = ["snowball", "phoenix", "airbag", "barrier"];

function StructureChart({ config }: { config: StructureConfig }) {
  const W = 360;
  const H = 196;
  const left = 46;
  const right = 344;
  const top = 20;
  const bottom = 142;
  const xMin = 60;
  const xMax = 130;
  const yMin = 60;
  const yMax = 135;
  const x = (spotPercent: number) =>
    left + ((spotPercent - xMin) / (xMax - xMin)) * (right - left);
  const y = (value: number) =>
    top + ((yMax - value) / (yMax - yMin)) * (bottom - top);
  const samples: string[] = [];
  for (let spotPercent = xMin; spotPercent <= xMax; spotPercent += 1) {
    samples.push(
      `${samples.length === 0 ? "M" : "L"} ${x(spotPercent).toFixed(1)} ${y(config.payoff(spotPercent)).toFixed(1)}`,
    );
  }
  const curve = samples.join(" ");
  const yTicks = [60, 80, 100, 120];
  const xTicks = [60, 80, 100, 120];
  const barrierX = x(config.barrier);

  return (
    <svg
      viewBox={`0 0 ${W} ${H}`}
      className="h-auto w-full font-mono"
      role="img"
      aria-label={`${config.label}到期支付示意，${config.formula}`}
    >
      <text x={left} y={11} fontSize={10} fill="var(--muted-foreground)">
        到期价值（% 本金）
      </text>
      {yTicks.map((tick) => (
        <g key={tick}>
          <line
            x1={left}
            x2={right}
            y1={y(tick)}
            y2={y(tick)}
            stroke="var(--border)"
            strokeDasharray="2 4"
          />
          <text
            x={left - 8}
            y={y(tick) + 3}
            textAnchor="end"
            fontSize={10}
            fill="var(--muted-foreground)"
          >
            {tick}
          </text>
        </g>
      ))}
      {xTicks.map((tick) => (
        <g key={tick}>
          <line x1={x(tick)} x2={x(tick)} y1={bottom} y2={bottom + 4} stroke="var(--border)" />
          <text
            x={x(tick)}
            y={bottom + 18}
            textAnchor="middle"
            fontSize={10}
            fill="var(--muted-foreground)"
          >
            {tick}
          </text>
        </g>
      ))}
      <line x1={left} x2={left} y1={top} y2={bottom} stroke="var(--border)" />
      <line x1={left} x2={right} y1={bottom} y2={bottom} stroke="var(--border)" />
      <line
        x1={barrierX}
        x2={barrierX}
        y1={top}
        y2={bottom}
        stroke="var(--warning)"
        strokeDasharray="4 4"
        strokeWidth={1.25}
      />
      <text
        x={config.barrier > 110 ? barrierX - 5 : barrierX + 5}
        y={top + 10}
        textAnchor={config.barrier > 110 ? "end" : "start"}
        fontSize={10}
        fill="var(--warning)"
      >
        {config.barrierLabel}
      </text>
      <path
        d={curve}
        fill="none"
        stroke="var(--primary)"
        strokeWidth={2}
        strokeLinejoin="round"
        vectorEffect="non-scaling-stroke"
      />
      <text
        x={(left + right) / 2}
        y={H - 7}
        textAnchor="middle"
        fontSize={10}
        fill="var(--muted-foreground)"
      >
        到期标的价格（% 期初）
      </text>
    </svg>
  );
}

export function StructurePayoffDemo() {
  const [active, setActive] = useState<StructureKey>("snowball");
  const config = STRUCTURES[active];

  return (
    <div className="relative overflow-hidden rounded-2xl border border-border bg-card p-6 sm:p-8">
      <div
        className="pointer-events-none absolute -right-16 -top-16 h-48 w-48 rounded-full bg-primary/10 blur-3xl"
        aria-hidden="true"
      />
      <div className="relative flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-lg font-medium">结构支付示意</h3>
          <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
            切换结构，查看归一化到期支付形态。
          </p>
        </div>
        <span className="rounded-full bg-primary/10 px-2.5 py-1 text-[11px] font-medium text-primary">
          算例 · 示例条款
        </span>
      </div>

      <div className="relative mt-5 flex flex-wrap gap-2" role="group" aria-label="选择场外结构">
        {STRUCTURE_KEYS.map((key) => {
          const item = STRUCTURES[key];
          const selected = key === active;
          return (
            <button
              key={key}
              type="button"
              aria-pressed={selected}
              onClick={() => setActive(key)}
              className={`rounded-full border px-3.5 py-1.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background ${
                selected
                  ? "border-primary bg-primary text-primary-foreground"
                  : "border-border bg-background text-muted-foreground hover:bg-accent hover:text-foreground"
              }`}
            >
              {item.label}
            </button>
          );
        })}
      </div>

      <div className="relative mt-4 rounded-xl border border-border/60 bg-bg-subtle/30 p-2 sm:p-3">
        <StructureChart config={config} />
      </div>

      <div className="relative mt-3 flex flex-wrap items-center gap-x-4 gap-y-2 text-[11px] text-muted-foreground">
        <span className="inline-flex items-center gap-2">
          <span className="h-0.5 w-4 rounded-full bg-primary" aria-hidden="true" />
          到期价值
        </span>
        <span className="inline-flex items-center gap-2">
          <span className="h-px w-4 border-t border-dashed border-warning" aria-hidden="true" />
          {config.barrierLabel}
        </span>
        <span>{config.scenario}</span>
      </div>

      <div className="relative mt-4 rounded-xl border border-border/60 bg-bg-subtle/40 p-4">
        <div className="text-sm font-medium">{config.label}</div>
        <p className="mt-1.5 text-xs leading-relaxed text-muted-foreground">{config.description}</p>
        <p className="mt-2 font-mono text-[11px] leading-relaxed text-foreground/80">
          {config.formula}
        </p>
      </div>

      <p className="relative mt-3 text-[11px] leading-relaxed text-muted-foreground">
        仅展示简化到期形态；票息、提前敲出、路径依赖与费用未计，不代表实际报价或收益。
      </p>
    </div>
  );
}

const MCP_URL = "https://xushilu.com/mcp";
type CopyStatus = "idle" | "copied" | "error";

export function McpCopyButton() {
  const [status, setStatus] = useState<CopyStatus>("idle");

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(MCP_URL);
      setStatus("copied");
      window.setTimeout(() => setStatus("idle"), 2400);
    } catch {
      setStatus("error");
    }
  };

  return (
    <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
      <code className="min-w-0 flex-1 break-all rounded-lg border border-border bg-bg-subtle px-3 py-2 font-mono text-xs text-foreground sm:text-sm">
        {MCP_URL}
      </code>
      <Button
        type="button"
        className="shrink-0 rounded-full"
        onClick={() => void copy()}
      >
        {status === "copied" ? (
          <Check className="mr-1.5 h-4 w-4" aria-hidden="true" />
        ) : (
          <Copy className="mr-1.5 h-4 w-4" aria-hidden="true" />
        )}
        <span>{status === "copied" ? "已复制" : status === "error" ? "复制失败" : "复制 URL"}</span>
      </Button>
      <span className="sr-only" role="status" aria-live="polite">
        {status === "copied"
          ? "已复制 MCP URL"
          : status === "error"
            ? "复制失败，请手动选择 URL"
            : ""}
      </span>
    </div>
  );
}
