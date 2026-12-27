import type { Metadata } from "next";
import { Suspense } from "react";
import { connection } from "next/server";
import { MacroClient } from "./MacroClient";
import { getMacroDashboardData } from "@/lib/macro-data";
import {
  createEmptyMacroModel,
  utcDateString,
  type MacroDashboardModel,
} from "@/lib/macro-analysis";

export const metadata: Metadata = {
  title: "宏观利率与流动性 — 期限结构、中美利差与信用",
  description:
    "宏观利率看板：中美期限结构曲线、期限利差、10Y 中美比较、实际利率与盈亏平衡通胀、信用风险与美元流动性。",
  alternates: { canonical: "/macro" },
  openGraph: {
    title: "宏观利率与流动性 | Balanced Portfolio",
    description:
      "期限结构、中美利差、实际利率、信用溢价与美元流动性的描述性看板。",
    url: "/macro",
  },
};

async function MacroContent() {
  await connection();

  let data: MacroDashboardModel;
  try {
    data = await getMacroDashboardData();
  } catch {
    data = createEmptyMacroModel({
      ok: false,
      notice: "宏观数据暂不可用，请稍后重试。",
      today: utcDateString(),
      generatedAt: new Date().toISOString(),
    });
  }

  return <MacroClient data={data} />;
}

function MacroSkeleton() {
  return (
    <div
      className="mx-auto w-full max-w-[1520px] px-4 pb-16 pt-5 sm:px-6 lg:px-8"
      role="status"
      aria-busy="true"
    >
      <span className="sr-only">正在加载宏观利率数据</span>
      <div className="flex gap-6">
        <div className="hidden w-44 shrink-0 lg:block">
          <div className="h-48 animate-pulse rounded-lg bg-muted/40" />
        </div>
        <div className="min-w-0 flex-1 space-y-4">
          <div className="h-14 animate-pulse rounded-2xl border border-border bg-muted/40" />
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-5">
            {Array.from({ length: 5 }).map((_, index) => (
              <div
                key={index}
                className="h-[88px] animate-pulse rounded-xl border border-border bg-muted/40"
              />
            ))}
          </div>
          <div className="h-[420px] animate-pulse rounded-2xl border border-border bg-muted/40" />
          <div className="h-[360px] animate-pulse rounded-2xl border border-border bg-muted/40" />
        </div>
      </div>
    </div>
  );
}

export default function MacroPage() {
  return (
    <div className="min-h-screen bg-background text-foreground">
      <div className="mx-auto w-full max-w-[1520px] px-4 pt-7 sm:px-6 sm:pt-9 lg:px-8">
        <header className="flex flex-wrap items-end justify-between gap-4 border-b border-border pb-4">
          <div className="min-w-0">
            <p className="text-[11px] font-medium uppercase tracking-[0.18em] text-muted-foreground">
              Rates &amp; Liquidity
            </p>
            <h1 className="mt-1 text-2xl font-semibold tracking-tight sm:text-3xl">
              宏观利率与流动性
            </h1>
            <p className="mt-1 max-w-2xl text-sm leading-relaxed text-muted-foreground">
              期限结构、中美利差、实际利率、信用溢价与美元流动性
            </p>
          </div>
          <p className="text-xs text-muted-foreground">
            描述性指标 · 非预测
          </p>
        </header>
      </div>
      <Suspense fallback={<MacroSkeleton />}>
        <MacroContent />
      </Suspense>
    </div>
  );
}
