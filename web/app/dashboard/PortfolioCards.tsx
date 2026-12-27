"use client";

/**
 * 四象限 Dashboard 的组合卡片区：我的方案在前、其他组合居中、示例置尾。
 *
 * 数据来源：
 * - 名称 / 方法 / 是否示例 / 状态：`/api/portfolios`（PortfolioInfo）
 * - 指标 / 净值缩略线：`/api/bff/dashboard/summary` 的 portfolioSummaries（按 portfolio_id 合并）
 *
 * 缺失指标一律显示「—」，不用 0 填充；点击卡片等价于切换 `?id=`。
 */
import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";
import { methodLabel, type PortfolioInfo } from "@/lib/api";

export interface PortfolioSummary {
  portfolio_id: number;
  name: string;
  method: string;
  is_demo: boolean;
  status: string;
  metrics: Record<string, unknown> | null;
  nav_sparkline?: Array<{ trade_date: string; nav: number; benchmark_nav?: number | null }>;
  top_weights?: Array<{ key: string; weight: number }>;
}

function finite(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim() !== "") {
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

function signedPct(value: unknown, digits = 2): string {
  const n = finite(value);
  if (n == null) return "—";
  const text = Math.abs(n * 100).toFixed(digits) + "%";
  return (n < 0 ? "−" : n > 0 ? "+" : "") + text;
}

function ratio(value: unknown, digits = 2): string {
  const n = finite(value);
  return n == null ? "—" : n.toFixed(digits);
}

function Sparkline({ points }: { points: Array<{ nav: number }> }) {
  const values = points
    .map((p) => finite(p?.nav))
    .filter((v): v is number => v != null);
  if (values.length < 2) {
    return (
      <div className="flex h-8 items-center text-[11px] text-muted-foreground">暂无净值</div>
    );
  }
  const min = Math.min(...values);
  const max = Math.max(...values);
  const W = 240;
  const H = 36;
  const span = max - min || 1;
  const pts = values
    .map((v, i) => {
      const x = (i / (values.length - 1)) * W;
      const y = H - 2 - ((v - min) / span) * (H - 4);
      return x.toFixed(1) + "," + y.toFixed(1);
    })
    .join(" ");
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="h-8 w-full" preserveAspectRatio="none" aria-hidden="true">
      <polyline points={pts} fill="none" stroke="var(--chart-1)" strokeWidth="1.5" strokeLinejoin="round" />
    </svg>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-0">
      <dt className="truncate text-[11px] text-muted-foreground">{label}</dt>
      <dd className="mt-0.5 truncate font-mono text-[12px] tabular-nums text-foreground">{value}</dd>
    </div>
  );
}

export function PortfolioCardGrid({
  portfolios,
  summaries,
  activeId,
  onSelect,
}: {
  portfolios: PortfolioInfo[];
  summaries: Record<number, PortfolioSummary>;
  activeId: number;
  onSelect: (id: string) => void;
}) {
  if (portfolios.length === 0) {
    return <p className="text-sm text-muted-foreground">暂无组合。</p>;
  }
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
      {portfolios.map((p) => {
        const summary = summaries[p.portfolio_id];
        const metrics = (summary?.metrics ?? null) as Record<string, unknown> | null;
        const periods = (metrics?.period_returns ?? null) as Record<string, unknown> | null;
        const active = p.portfolio_id === activeId;
        const sparkline = summary?.nav_sparkline ?? [];
        return (
          <button
            key={p.portfolio_id}
            type="button"
            aria-pressed={active}
            onClick={() => onSelect(String(p.portfolio_id))}
            className={cn(
              "flex min-w-0 flex-col gap-2 rounded-xl border bg-card p-4 text-left transition-colors",
              "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background",
              active
                ? "border-primary/60 ring-1 ring-primary/25"
                : "border-border hover:border-foreground/20",
            )}
          >
            <div className="flex min-w-0 items-center gap-2">
              <span className="truncate text-sm font-medium">{p.name}</span>
              {p.is_demo ? (
                <Badge
                  variant="outline"
                  className="shrink-0 border-primary/35 bg-primary/5 px-1.5 text-[11px] font-normal text-primary"
                >
                  示例 · 只读
                </Badge>
              ) : null}
              {p.status === "running" ? (
                <Badge variant="outline" className="shrink-0 px-1.5 text-[11px] font-normal">
                  计算中
                </Badge>
              ) : null}
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <Badge variant="outline" className="px-1.5 text-[11px] font-normal">
                {methodLabel(p.method)}
              </Badge>
              {p.params_stale ? (
                <Badge variant="outline" className="px-1.5 text-[11px] font-normal text-warning">
                  参数已调整
                </Badge>
              ) : null}
            </div>
            <Sparkline points={sparkline} />
            <dl className="grid grid-cols-5 gap-1.5 border-t border-border pt-2">
              <Metric label="年化" value={signedPct(metrics?.annualized_return)} />
              <Metric label="最大回撤" value={signedPct(metrics?.max_drawdown)} />
              <Metric label="夏普" value={ratio(metrics?.sharpe)} />
              <Metric label="近 1 年" value={signedPct(periods?.["1y"] ?? metrics?.return_1y)} />
              <Metric label="今年以来" value={signedPct(periods?.ytd ?? metrics?.ytd_return)} />
            </dl>
          </button>
        );
      })}
    </div>
  );
}
