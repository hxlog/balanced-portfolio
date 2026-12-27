import type { Metadata } from "next";
import { Suspense } from "react";
import { connection } from "next/server";
import { queryDataDictionary } from "@/lib/bff/queries-ops";

export const metadata: Metadata = {
  title: "数据字典 — 数据集、字段口径与血缘",
  description:
    "Balanced Portfolio 公开数据字典：A 股、指数估值、公募基金与 ETF、股指期货、加密合约与场外交易日历的数据范围、更新节奏、来源、复权口径与字段定义。",
  alternates: { canonical: "/data-dictionary" },
  openGraph: {
    title: "数据字典 | Balanced Portfolio",
    description: "数据集范围、更新节奏、来源、复权口径、字段定义与血缘。",
    url: "/data-dictionary",
  },
};

type Dictionary = Awaited<ReturnType<typeof queryDataDictionary>>;

function DictionaryView({ dict }: { dict: Dictionary }) {
  const counts = dict.counts;
  const statCards = [
    { label: "在 A 股个股", value: counts.stocks.toLocaleString("zh-CN") },
    { label: "活跃跟踪指数", value: counts.indices_active.toLocaleString("zh-CN") },
    { label: "场内 ETF", value: counts.etfs.toLocaleString("zh-CN") },
    { label: "公募基金", value: counts.funds.toLocaleString("zh-CN") },
    { label: "交易日历覆盖至", value: counts.calendar_max ?? "—" },
  ];

  return (
    <div className="space-y-6">
      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
        {statCards.map((card) => (
          <div key={card.label} className="rounded-xl border border-border bg-card px-4 py-3">
            <dt className="text-xs text-muted-foreground">{card.label}</dt>
            <dd className="mt-1 font-mono text-xl font-semibold tabular-nums">{card.value}</dd>
          </div>
        ))}
      </dl>

      {dict.domains.map((domain) => (
        <section
          key={domain.id}
          id={domain.id}
          className="scroll-mt-24 rounded-xl border border-border bg-card p-4 sm:p-5"
        >
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="min-w-0">
              <h2 className="text-base font-medium tracking-tight">{domain.name}</h2>
              <p className="mt-1 text-xs text-muted-foreground">
                {domain.coverage} · {domain.schedule}
              </p>
            </div>
            <div className="flex flex-wrap gap-1.5">
              {domain.adjust_modes.map((mode) => (
                <span
                  key={mode}
                  className="inline-flex items-center rounded-full border border-border bg-muted/40 px-2 py-0.5 text-[11px] text-muted-foreground"
                >
                  {mode}
                </span>
              ))}
            </div>
          </div>

          <p className="mt-3 text-xs text-muted-foreground">
            <span className="text-foreground">来源：</span>
            {domain.sources}
          </p>

          <div className="mt-3 overflow-x-auto">
            <table className="w-full min-w-[560px] border-collapse text-sm">
              <thead>
                <tr className="border-b border-border text-xs text-muted-foreground">
                  <th className="py-2 pr-3 text-left font-medium">字段</th>
                  <th className="px-3 py-2 text-left font-medium">类型</th>
                  <th className="px-3 py-2 text-left font-medium">单位</th>
                  <th className="px-3 py-2 text-left font-medium">说明</th>
                </tr>
              </thead>
              <tbody>
                {domain.fields.map((field) => (
                  <tr key={field.name} className="border-b border-border/50 last:border-0">
                    <td className="py-2 pr-3 font-mono text-xs">{field.name}</td>
                    <td className="px-3 py-2 font-mono text-xs text-muted-foreground">{field.type}</td>
                    <td className="px-3 py-2 text-xs text-muted-foreground">{field.unit}</td>
                    <td className="px-3 py-2 text-xs text-foreground">{field.desc}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      ))}

      {dict.lineage.length > 0 ? (
        <section
          id="lineage"
          className="scroll-mt-24 rounded-xl border border-border bg-card p-4 sm:p-5"
        >
          <div className="mb-3 flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
            <h2 className="text-base font-medium tracking-tight">数据血缘</h2>
            <span className="text-xs text-muted-foreground">bp_dataset_lineage</span>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[720px] border-collapse text-sm">
              <thead>
                <tr className="border-b border-border text-xs text-muted-foreground">
                  <th className="py-2 pr-3 text-left font-medium">数据集</th>
                  <th className="px-3 py-2 text-left font-medium">源表</th>
                  <th className="px-3 py-2 text-left font-medium">目标表</th>
                  <th className="px-3 py-2 text-left font-medium">关系</th>
                  <th className="px-3 py-2 text-left font-medium">方法版本</th>
                  <th className="px-3 py-2 text-left font-medium">备注</th>
                </tr>
              </thead>
              <tbody>
                {dict.lineage.map((row, index) => (
                  <tr key={row.dataset + ":" + row.source_table + ":" + index} className="border-b border-border/50 last:border-0">
                    <td className="py-2 pr-3 font-mono text-xs">{row.dataset}</td>
                    <td className="px-3 py-2 font-mono text-xs">
                      {row.source_schema}.{row.source_table}
                    </td>
                    <td className="px-3 py-2 font-mono text-xs">
                      {row.target_table ? row.target_schema + "." + row.target_table : "—"}
                    </td>
                    <td className="px-3 py-2 font-mono text-xs">{row.relation_kind}</td>
                    <td className="px-3 py-2 font-mono text-xs">{row.method_version}</td>
                    <td className="px-3 py-2 text-xs text-muted-foreground">{row.notes ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      ) : null}

      <p className="text-[11.5px] leading-relaxed text-muted-foreground">
        口径以服务端数据仓库为准；字段说明、复权口径与更新节奏如有调整会随部署更新。仅用于学习与研究，不构成投资建议。
      </p>
    </div>
  );
}

async function DictionaryContent() {
  await connection();
  let dict: Dictionary | null = null;
  try {
    dict = await queryDataDictionary();
  } catch {
    dict = null;
  }
  if (!dict) {
    return (
      <div className="rounded-xl border border-border bg-card p-6 text-sm text-muted-foreground">
        数据字典暂时不可用，请稍后重试。
      </div>
    );
  }
  return <DictionaryView dict={dict} />;
}

function DictionarySkeleton() {
  return (
    <div className="space-y-4" role="status" aria-busy="true">
      <span className="sr-only">正在加载数据字典</span>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
        {Array.from({ length: 5 }).map((_, index) => (
          <div key={index} className="h-[74px] animate-pulse rounded-xl border border-border bg-muted/40" />
        ))}
      </div>
      {Array.from({ length: 3 }).map((_, index) => (
        <div key={index} className="h-56 animate-pulse rounded-xl border border-border bg-muted/40" />
      ))}
    </div>
  );
}

export default function DataDictionaryPage() {
  return (
    <div className="min-h-screen bg-background text-foreground">
      <div className="mx-auto w-full max-w-[1440px] px-4 pt-7 pb-16 sm:px-6 sm:pt-9 lg:px-8">
        <header className="flex flex-wrap items-end justify-between gap-4 border-b border-border pb-4">
          <div className="min-w-0">
            <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">数据字典</h1>
            <p className="mt-1.5 max-w-2xl text-sm text-muted-foreground">
              数据集范围、更新节奏、来源、复权口径与字段定义；公开只读。
            </p>
          </div>
          <span className="rounded-full border border-border bg-muted px-2.5 py-0.5 text-xs text-muted-foreground">
            公开只读
          </span>
        </header>
        <div className="mt-6">
          <Suspense fallback={<DictionarySkeleton />}>
            <DictionaryContent />
          </Suspense>
        </div>
      </div>
    </div>
  );
}
