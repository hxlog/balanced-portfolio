import { Suspense } from "react";
import { connection } from "next/server";
import type { Metadata } from "next";
import { getCachedCryptoCorrelation } from "@/lib/cached-data";
import { getDuoHistory } from "@/lib/duo-history";
import {
  loadCryptoIcPublished,
  loadCryptoOiDaily,
  type CryptoIcPublished,
  type CryptoOiDay,
} from "@/lib/crypto-oi-ic";
import type { CryptoCorrelationResponse } from "@/lib/api";
import { ChartSkeleton, TableSkeleton } from "@/components/ui/loading";
import { Skeleton } from "@/components/ui/skeleton";
import DuoBoard from "./DuoBoard";
import { CorrelationBoard, CryptoToc } from "./CorrelationBoard";

export const metadata: Metadata = {
  title: "加密货币看板 — BTC/ETH 合约、因子与 BTC 相关性",
  description:
    "BTC/ETH 合约市场与因子分析（OI、资金费率、大户多空比、未来收益 IC），以及 BTC 与黄金、标普500、纳斯达克100的滚动相关性和 DXY 事后位移对照。",
  alternates: { canonical: "/crypto" },
  openGraph: {
    title: "加密货币看板 | Balanced Portfolio",
    description:
      "BTC/ETH 合约与因子分析，以及 BTC 宏观滚动相关性和 DXY 事后位移对照。",
    url: "/crypto",
  },
};

const TOC_ITEMS = [
  { id: "duo-market", label: "合约市场" },
  { id: "duo-oi", label: "全市场持仓 OI" },
  { id: "duo-factors", label: "因子 IC / ICIR" },
  { id: "corr-rolling", label: "滚动相关性" },
  { id: "dxy-leadlag", label: "DXY 事后位移对照" },
];

function DuoBoardSkeleton() {
  return (
    <div className="space-y-10" role="status">
      <span className="sr-only">正在加载 BTC / ETH 合约与因子数据</span>
      <div aria-hidden="true" className="space-y-4">
        <div className="flex items-center justify-between gap-3">
          <Skeleton className="h-7 w-44" />
          <Skeleton className="h-8 w-32 rounded-full" />
        </div>
        <div className="grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-4">
          {Array.from({ length: 4 }).map((_, index) => (
            <Skeleton key={index} className="h-28 rounded-xl" />
          ))}
        </div>
        <div className="grid gap-4 xl:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
          <Skeleton className="h-[360px] rounded-xl" />
          <Skeleton className="h-[360px] rounded-xl" />
        </div>
      </div>
      <div aria-hidden="true" className="space-y-4">
        <div className="flex items-center justify-between gap-3">
          <Skeleton className="h-7 w-40" />
          <Skeleton className="h-8 w-48 rounded-full" />
        </div>
        <Skeleton className="h-[420px] rounded-xl" />
        <Skeleton className="h-36 rounded-xl" />
      </div>
    </div>
  );
}

function CorrelationSectionSkeleton() {
  return (
    <div className="space-y-6" role="status">
      <span className="sr-only">正在加载 BTC 宏观相关性数据</span>
      <div aria-hidden="true" className="space-y-6">
        <div className="flex flex-col gap-3 rounded-xl border border-border/60 bg-card/40 px-4 py-3 lg:flex-row lg:items-center lg:justify-between">
          <Skeleton className="h-6 w-56 max-w-full rounded-full" />
          <div className="flex flex-wrap gap-2">
            <Skeleton className="h-9 w-64 max-w-full" />
            <Skeleton className="h-9 w-64 max-w-full" />
          </div>
        </div>
        <div className="grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-4">
          {Array.from({ length: 4 }).map((_, index) => (
            <Skeleton key={index} className="h-[104px] rounded-xl" />
          ))}
        </div>
        <div className="grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-4">
          {Array.from({ length: 4 }).map((_, index) => (
            <Skeleton key={index} className="h-[112px] rounded-xl" />
          ))}
        </div>
        <div className="overflow-hidden rounded-xl border border-border bg-card">
          <div className="border-b border-border/40 px-5 py-4">
            <Skeleton className="h-6 w-72 max-w-full" />
          </div>
          <div className="px-3 pb-2 pt-4">
            <ChartSkeleton height={420} />
          </div>
        </div>
        <div className="overflow-hidden rounded-xl border border-border bg-card">
          <div className="border-b border-border/40 px-5 py-4">
            <Skeleton className="h-5 w-40" />
          </div>
          <div className="py-2">
            <TableSkeleton rows={4} columns={5} firstColWidth="w-24" />
          </div>
        </div>
        <div className="overflow-hidden rounded-xl border border-border bg-card">
          <div className="border-b border-border/40 px-5 py-4">
            <Skeleton className="h-6 w-60 max-w-full" />
          </div>
          <div className="px-3 pb-2 pt-4">
            <ChartSkeleton height={420} />
          </div>
        </div>
      </div>
    </div>
  );
}

function DuoUnavailable() {
  return (
    <div
      role="alert"
      className="rounded-xl border border-border bg-card/40 p-6"
    >
      <p className="text-sm font-medium text-foreground">
        BTC / ETH 合约与因子数据暂不可用
      </p>
      <p className="mt-1 text-xs leading-5 text-muted-foreground">
        服务端读取未完成，请稍后重试；下方 BTC 宏观相关性不受影响。
      </p>
      <a
        href="/crypto"
        className="mt-4 inline-flex min-h-10 items-center rounded-lg border border-border px-3 text-xs font-medium text-foreground transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500/40 motion-reduce:transition-none"
      >
        重新加载
      </a>
    </div>
  );
}

async function DuoSection() {
  await connection();
  try {
    const [data, oiRes, icRes] = await Promise.all([
      getDuoHistory(),
      loadCryptoOiDaily()
        .then((rows) => ({ ok: true as const, rows }))
        .catch((error) => {
          console.error("crypto OI SSR fetch failed:", error);
          return { ok: false as const, rows: [] as CryptoOiDay[] };
        }),
      loadCryptoIcPublished()
        .then((ic) => ({ ok: true as const, ic }))
        .catch((error) => {
          console.error("crypto IC SSR fetch failed:", error);
          return { ok: false as const, ic: { as_of: null, rows: [] } as CryptoIcPublished };
        }),
    ]);
    return (
      <DuoBoard
        data={data}
        oiDaily={oiRes.rows}
        icPublished={icRes.ic}
        oiStatus={oiRes.ok ? "ok" : "error"}
        icStatus={icRes.ok ? "ok" : "error"}
      />
    );
  } catch (error) {
    console.error("crypto duo SSR fetch failed:", error);
    return <DuoUnavailable />;
  }
}

async function CryptoCorrelationSection() {
  await connection();
  let data: CryptoCorrelationResponse | null = null;
  try {
    data = await getCachedCryptoCorrelation();
  } catch (error) {
    console.error("crypto SSR fetch failed:", error);
  }
  return <CorrelationBoard data={data} />;
}

export default function CryptoPage() {
  return (
    <div className="min-h-screen bg-background text-foreground">
      <div className="mx-auto w-full max-w-[1600px] px-4 pb-16 pt-6 sm:px-6 sm:pt-8 lg:px-8">
        <header className="flex flex-col gap-4 border-b border-border pb-5 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <div className="mb-2 flex items-center gap-2 text-[11px] font-medium uppercase tracking-[0.16em] text-sky-600 dark:text-sky-400">
              <span
                className="h-1.5 w-1.5 rounded-full bg-sky-500"
                aria-hidden="true"
              />
              Crypto Desk · BTC / ETH
            </div>
            <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">
              加密货币看板
            </h1>
            <p className="mt-1.5 max-w-2xl text-sm leading-6 text-muted-foreground">
              BTC / ETH 合约与因子分析，以及 BTC 与黄金、美股、美元指数的滚动相关性与 DXY 事后位移对照。
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
            <span className="rounded-full border border-sky-500/25 bg-sky-500/[0.06] px-2.5 py-1 text-sky-700 dark:text-sky-300">
              BTC / ETH 焦点
            </span>
            <span className="rounded-full border border-border bg-card/50 px-2.5 py-1">
              UTC 日频 · NYSE 对齐
            </span>
          </div>
        </header>

        <nav
          aria-label="页内导航"
          className="mt-4 flex gap-2 overflow-x-auto pb-1 lg:hidden"
        >
          {TOC_ITEMS.map((item) => (
            <a
              key={item.id}
              href={`#${item.id}`}
              className="inline-flex min-h-11 shrink-0 items-center rounded-full border border-border bg-card/50 px-3.5 text-xs font-medium text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500/40 motion-reduce:transition-none"
            >
              {item.label}
            </a>
          ))}
        </nav>

        <div className="mt-6 flex gap-8">
          {/* 复用 DashboardToc；异步区块流式挂载后重新绑定 IntersectionObserver */}
          <CryptoToc items={TOC_ITEMS} />

          <div className="min-w-0 flex-1 space-y-10 sm:space-y-12">
            <section aria-label="BTC / ETH 合约与因子" className="min-w-0">
              <Suspense fallback={<DuoBoardSkeleton />}>
                <DuoSection />
              </Suspense>
            </section>

            <section
              aria-label="BTC 宏观相关性"
              className="min-w-0 border-t border-border pt-6 sm:pt-8"
            >
              <header className="mb-5 flex flex-col gap-2 sm:flex-row sm:items-end sm:justify-between">
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-[11px] font-medium uppercase tracking-[0.16em] text-sky-600 dark:text-sky-400">
                      Macro Context
                    </span>
                    <span className="rounded-full border border-border px-2 py-0.5 text-[10px] text-muted-foreground">
                      相关性样本仅 BTC
                    </span>
                  </div>
                  <h2 className="mt-1 text-xl font-semibold tracking-tight">
                    BTC 宏观相关性
                  </h2>
                  <p className="mt-1 max-w-3xl text-xs leading-5 text-muted-foreground">
                    滚动相关性（黄金 / 美股）与 DXY 事后位移对照（仅历史事后对照，非因果）；ETH 合约与因子见上方 DuoBoard。
                  </p>
                </div>
              </header>
              <Suspense fallback={<CorrelationSectionSkeleton />}>
                <CryptoCorrelationSection />
              </Suspense>
            </section>
          </div>
        </div>
      </div>
    </div>
  );
}
