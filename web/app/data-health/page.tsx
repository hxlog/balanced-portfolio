import type { Metadata } from "next";
import { Suspense } from "react";
import { connection } from "next/server";
import { queryDataHealthSummary } from "@/lib/bff/queries-ops";
import { cn } from "@/lib/utils";

export const metadata: Metadata = {
  title: "数据健康 — 新鲜度、缺口与数据源状态",
  description:
    "公开只读的数据健康看板：各数据集更新至哪一天、指数行情健康分布、ETL 数据集进度与待补缺口、近 7 天数据源健康、未解决问题与每日审计。",
  alternates: { canonical: "/data-health" },
  openGraph: {
    title: "数据健康 | Balanced Portfolio",
    description: "数据新鲜度、缺口与数据源状态的公开只读看板。",
    url: "/data-health",
  },
};

type Summary = Awaited<ReturnType<typeof queryDataHealthSummary>>;

const FRESHNESS_TONE: Record<string, string> = {
  ok: "border-success/30 bg-success/10 text-success",
  lagging: "border-warning/30 bg-warning/10 text-warning",
  stale: "border-destructive/30 bg-destructive/10 text-destructive",
};

function ToneBadge({ status, tone }: { status: string; tone?: Record<string, string> }) {
  const cls =
    (tone && tone[status]) ??
    (status === "ok" || status === "pass"
      ? FRESHNESS_TONE.ok
      : status === "warn" || status === "warning" || status === "lagging"
        ? FRESHNESS_TONE.lagging
        : status === "fail" || status === "error" || status === "stale"
          ? FRESHNESS_TONE.stale
          : "border-border bg-muted text-muted-foreground");
  return (
    <span
      className={cn(
        "inline-flex items-center rounded-full border px-2 py-0.5 text-[11px] font-medium",
        cls,
      )}
    >
      {status}
    </span>
  );
}

function Section({
  id,
  title,
  hint,
  children,
}: {
  id: string;
  title: string;
  hint?: string;
  children: React.ReactNode;
}) {
  return (
    <section id={id} className="scroll-mt-24 rounded-xl border border-border bg-card p-4 sm:p-5">
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <h2 className="text-base font-medium tracking-tight">{title}</h2>
        {hint ? <span className="text-xs text-muted-foreground">{hint}</span> : null}
      </div>
      {children}
    </section>
  );
}

function DataHealthView({ summary }: { summary: Summary }) {
  const quoteHealth = summary.index_quote_health ?? {};
  const quoteKeys: Array<[string, string]> = [
    ["ok", "正常"],
    ["stale", "滞后"],
    ["missing", "缺行情"],
    ["dead", "断更/退役"],
  ];
  return (
    <div className="space-y-4">
      <Section id="freshness" title="数据集新鲜度" hint={"共 " + summary.freshness.length + " 类数据"}>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[640px] border-collapse text-sm">
            <thead>
              <tr className="border-b border-border text-xs text-muted-foreground">
                <th className="py-2 pr-3 text-left font-medium">数据集</th>
                <th className="px-3 py-2 text-left font-medium">说明</th>
                <th className="px-3 py-2 text-right font-medium">更新至</th>
                <th className="px-3 py-2 text-right font-medium">理论日期</th>
                <th className="px-3 py-2 text-left font-medium">状态</th>
                <th className="px-3 py-2 text-left font-medium">备注</th>
              </tr>
            </thead>
            <tbody>
              {summary.freshness.map((row) => (
                <tr key={row.dataset} className="border-b border-border/50 last:border-0">
                  <td className="py-2 pr-3 font-mono text-xs">{row.dataset}</td>
                  <td className="px-3 py-2 text-xs text-foreground">{row.label}</td>
                  <td className="px-3 py-2 text-right font-mono text-xs tabular-nums">{row.as_of ?? "—"}</td>
                  <td className="px-3 py-2 text-right font-mono text-xs tabular-nums">{row.expected_date ?? "—"}</td>
                  <td className="px-3 py-2"><ToneBadge status={row.status} /></td>
                  <td className="px-3 py-2 text-xs text-muted-foreground">{row.note ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Section>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Section id="index-health" title="指数行情健康" hint="按活跃跟踪指数的行情源状态">
          <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            {quoteKeys.map(([key, label]) => (
              <div key={key} className="rounded-lg border border-border/70 bg-muted/20 px-3 py-2.5">
                <dt className="text-xs text-muted-foreground">{label}</dt>
                <dd className="mt-0.5 font-mono text-xl font-semibold tabular-nums">
                  {quoteHealth[key] ?? 0}
                </dd>
              </div>
            ))}
          </dl>
        </Section>

        <Section id="dataset-state" title="ETL 数据集进度" hint="bp_etl_dataset_state（按数据集 × 口径）">
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-sm">
              <thead>
                <tr className="border-b border-border text-xs text-muted-foreground">
                  <th className="py-2 pr-3 text-left font-medium">数据集</th>
                  <th className="px-3 py-2 text-left font-medium">口径</th>
                  <th className="px-3 py-2 text-right font-medium">已同步至</th>
                </tr>
              </thead>
              <tbody>
                {summary.dataset_state.map((row) => (
                  <tr key={row.dataset + ":" + row.adjust} className="border-b border-border/50 last:border-0">
                    <td className="py-2 pr-3 font-mono text-xs">{row.dataset}</td>
                    <td className="px-3 py-2 text-xs text-muted-foreground">{row.adjust || "—"}</td>
                    <td className="px-3 py-2 text-right font-mono text-xs tabular-nums">
                      {row.last_success_date ?? "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Section>
      </div>

      <Section
        id="backlog"
        title="待补缺口（Backlog）"
        hint={"未完成补齐的缺口：" + summary.backlog.reduce((sum, row) => sum + row.pending, 0) + " 条"}
      >
        {summary.backlog.length === 0 ? (
          <p className="text-sm text-muted-foreground">当前没有待补缺口。</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[520px] border-collapse text-sm">
              <thead>
                <tr className="border-b border-border text-xs text-muted-foreground">
                  <th className="py-2 pr-3 text-left font-medium">数据集</th>
                  <th className="px-3 py-2 text-right font-medium">待补条数</th>
                  <th className="px-3 py-2 text-right font-medium">最早交易日</th>
                  <th className="px-3 py-2 text-right font-medium">最新交易日</th>
                  <th className="px-3 py-2 text-right font-medium">最大重试</th>
                </tr>
              </thead>
              <tbody>
                {summary.backlog.map((row) => (
                  <tr key={row.dataset} className="border-b border-border/50 last:border-0">
                    <td className="py-2 pr-3 font-mono text-xs">{row.dataset}</td>
                    <td className="px-3 py-2 text-right font-mono text-xs tabular-nums">{row.pending}</td>
                    <td className="px-3 py-2 text-right font-mono text-xs tabular-nums">{row.oldest_trade_date ?? "—"}</td>
                    <td className="px-3 py-2 text-right font-mono text-xs tabular-nums">{row.newest_trade_date ?? "—"}</td>
                    <td className="px-3 py-2 text-right font-mono text-xs tabular-nums">{row.max_attempts ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Section id="source-health" title="近 7 天数据源健康" hint="尝试 / 成功 / 失败 / 被限流">
          <div className="overflow-x-auto">
            <table className="w-full min-w-[460px] border-collapse text-sm">
              <thead>
                <tr className="border-b border-border text-xs text-muted-foreground">
                  <th className="py-2 pr-3 text-left font-medium">数据集 / 来源</th>
                  <th className="px-2 py-2 text-right font-medium">尝试</th>
                  <th className="px-2 py-2 text-right font-medium">成功</th>
                  <th className="px-2 py-2 text-right font-medium">失败</th>
                  <th className="px-2 py-2 text-right font-medium">被限</th>
                  <th className="px-3 py-2 text-right font-medium">成功率</th>
                </tr>
              </thead>
              <tbody>
                {summary.source_health_7d.map((row) => (
                  <tr key={row.dataset + ":" + row.source} className="border-b border-border/50 last:border-0">
                    <td className="py-2 pr-3 text-xs">
                      <span className="font-mono">{row.dataset}</span>
                      <span className="text-muted-foreground"> / {row.source}</span>
                    </td>
                    <td className="px-2 py-2 text-right font-mono text-xs tabular-nums">{row.attempts}</td>
                    <td className="px-2 py-2 text-right font-mono text-xs tabular-nums">{row.ok}</td>
                    <td className="px-2 py-2 text-right font-mono text-xs tabular-nums">{row.failed}</td>
                    <td className="px-2 py-2 text-right font-mono text-xs tabular-nums">{row.banned_count}</td>
                    <td className="px-3 py-2 text-right font-mono text-xs tabular-nums">
                      {row.success_rate == null ? "—" : row.success_rate.toFixed(1) + "%"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Section>

        <Section id="issues" title="未解决问题" hint={"按 数据集 × 类型 聚合"}>
          {summary.unresolved_issues.length === 0 ? (
            <p className="text-sm text-muted-foreground">当前没有未解决的数据质量问题。</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-sm">
                <thead>
                  <tr className="border-b border-border text-xs text-muted-foreground">
                    <th className="py-2 pr-3 text-left font-medium">数据集</th>
                    <th className="px-3 py-2 text-left font-medium">类型</th>
                    <th className="px-3 py-2 text-left font-medium">级别</th>
                    <th className="px-3 py-2 text-right font-medium">条数</th>
                  </tr>
                </thead>
                <tbody>
                  {summary.unresolved_issues.map((row, index) => (
                    <tr key={row.dataset + ":" + row.kind + ":" + index} className="border-b border-border/50 last:border-0">
                      <td className="py-2 pr-3 font-mono text-xs">{row.dataset}</td>
                      <td className="px-3 py-2 font-mono text-xs">{row.kind}</td>
                      <td className="px-3 py-2"><ToneBadge status={row.severity} /></td>
                      <td className="px-3 py-2 text-right font-mono text-xs tabular-nums">{row.count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Section>
      </div>

      <Section
        id="daily-audit"
        title="每日数据审计"
        hint={summary.daily_audit.stat_date ? "stat_date " + summary.daily_audit.stat_date : "暂无审计记录"}
      >
        {summary.daily_audit.checks.length === 0 ? (
          <p className="text-sm text-muted-foreground">暂无当日审计结果。</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[520px] border-collapse text-sm">
              <thead>
                <tr className="border-b border-border text-xs text-muted-foreground">
                  <th className="py-2 pr-3 text-left font-medium">数据集</th>
                  <th className="px-3 py-2 text-left font-medium">指标</th>
                  <th className="px-3 py-2 text-right font-medium">值</th>
                  <th className="px-3 py-2 text-right font-medium">阈值</th>
                  <th className="px-3 py-2 text-left font-medium">状态</th>
                </tr>
              </thead>
              <tbody>
                {summary.daily_audit.checks.map((row, index) => (
                  <tr key={row.dataset + ":" + row.metric + ":" + index} className="border-b border-border/50 last:border-0">
                    <td className="py-2 pr-3 font-mono text-xs">{row.dataset}</td>
                    <td className="px-3 py-2 font-mono text-xs">{row.metric}</td>
                    <td className="px-3 py-2 text-right font-mono text-xs tabular-nums">{row.value == null ? "—" : row.value.toFixed(2)}</td>
                    <td className="px-3 py-2 text-right font-mono text-xs tabular-nums">{row.threshold == null ? "—" : row.threshold.toFixed(2)}</td>
                    <td className="px-3 py-2"><ToneBadge status={row.status} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>

      <p className="text-[11.5px] leading-relaxed text-muted-foreground">
        公开只读：仅展示新鲜度、缺口与汇总健康数据，不包含数据库连接、账户或内部重试明细。数据来源
        bp_data_freshness / bp_etl_dataset_state / bp_etl_backlog / bp_etl_source_health /
        bp_etl_quality_issue / bp_data_audit_daily。
      </p>
    </div>
  );
}

async function DataHealthContent() {
  await connection();
  let summary: Summary | null = null;
  try {
    summary = await queryDataHealthSummary();
  } catch {
    summary = null;
  }
  if (!summary) {
    return (
      <div className="rounded-xl border border-border bg-card p-6 text-sm text-muted-foreground">
        数据健康数据暂不可用，请稍后重试。
      </div>
    );
  }
  return <DataHealthView summary={summary} />;
}

function DataHealthSkeleton() {
  return (
    <div className="space-y-4" role="status" aria-busy="true">
      <span className="sr-only">正在加载数据健康</span>
      <div className="h-64 animate-pulse rounded-xl border border-border bg-muted/40" />
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div className="h-48 animate-pulse rounded-xl border border-border bg-muted/40" />
        <div className="h-48 animate-pulse rounded-xl border border-border bg-muted/40" />
      </div>
    </div>
  );
}

export default function DataHealthPage() {
  return (
    <div className="min-h-screen bg-background text-foreground">
      <div className="mx-auto w-full max-w-[1440px] px-4 pt-7 pb-16 sm:px-6 sm:pt-9 lg:px-8">
        <header className="flex flex-wrap items-end justify-between gap-4 border-b border-border pb-4">
          <div className="min-w-0">
            <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">数据健康</h1>
            <p className="mt-1.5 max-w-2xl text-sm text-muted-foreground">
              各数据集更新至哪一天、缺口与数据源状态；公开只读，不含账户与连接信息。
            </p>
          </div>
          <span className="rounded-full border border-border bg-muted px-2.5 py-0.5 text-xs text-muted-foreground">
            公开只读
          </span>
        </header>
        <div className="mt-6">
          <Suspense fallback={<DataHealthSkeleton />}>
            <DataHealthContent />
          </Suspense>
        </div>
      </div>
    </div>
  );
}
