import type { Metadata } from "next";
import { Suspense } from "react";
import { connection } from "next/server";
import {
  findPercentile,
  mapValuationDetail,
  mapValuationHistory,
} from "@/lib/valuation-detail-api-map";
import {
  getCachedValuationDetail,
  getCachedValuationHistory,
} from "@/lib/valuation-detail-data";
import type {
  ValuationDetailData,
  ValuationHistoryData,
} from "@/lib/valuation-detail-types";
import type { PercentileWindow, ValuationMetric } from "@/lib/valuation-types";
import { ValuationDetailClient } from "./ValuationDetailClient";
import { ValuationDetailShell } from "./ValuationDetailShell";
import { ValuationDetailSkeleton } from "./ValuationDetailSkeleton";

interface ValuationDetailPageProps {
  params: Promise<{ code: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}

const DETAIL_METRICS = new Set(["pe_ttm", "pb", "dividend_yield_ttm", "erp"]);
const DETAIL_WINDOWS = new Set(["1y", "3y", "5y", "10y", "all"]);

function firstParam(value: string | string[] | undefined): string | undefined {
  return Array.isArray(value) ? value[0] : value;
}

/** 动态 metadata：指数名 + PE + PE 分位；后端不可用时回退通用标题。 */
export async function generateMetadata({
  params,
}: ValuationDetailPageProps): Promise<Metadata> {
  const { code } = await params;

  try {
    const response = await getCachedValuationDetail(code);
    const detail = mapValuationDetail(response.data);
    if (!detail) throw new Error("invalid valuation detail payload");

    const stats = findPercentile(detail.percentiles, "pe_ttm");
    const peText =
      detail.pe_ttm != null ? `PE ${detail.pe_ttm.toFixed(2)}` : "PE —";
    const pctText =
      stats?.pct != null && stats.sample_size >= 120
        ? `PE 分位 ${stats.pct.toFixed(2)}%`
        : "PE 分位样本不足";
    const title = `${detail.name}（${detail.index_code}）估值 — ${peText} · ${pctText}`;
    const description = `${detail.name} 指数估值详情：PE/PB、股息率、风险溢价与近 5 年历史分位。${peText}，${pctText}。数据截至 ${detail.trade_date ?? "—"}。`;
    const canonical = `/index-valuation/${encodeURIComponent(detail.index_code)}`;

    return {
      title,
      description,
      alternates: { canonical },
      openGraph: {
        title: `${title} | Balanced Portfolio`,
        description,
        url: canonical,
        type: "article",
      },
    };
  } catch {
    const canonical = `/index-valuation/${encodeURIComponent(code)}`;
    return {
      title: `指数估值详情（${code}）`,
      description: `指数 ${code} 的 PE/PB、股息率与历史分位详情。`,
      alternates: { canonical },
      openGraph: {
        title: "指数估值详情 | Balanced Portfolio",
        description: `指数 ${code} 的 PE/PB、股息率与历史分位详情。`,
        url: canonical,
        type: "article",
      },
    };
  }
}

/** 数据层：显式请求期取数；任一接口失败时交给客户端展示错误态/空态。 */
async function ValuationDetailData({
  code,
  metric,
  window: windowKey,
  mode,
  sigma,
}: {
  code: string;
  metric: ValuationMetric;
  window: PercentileWindow;
  mode: "pct" | "sd";
  sigma: number;
}) {
  // PPR：显式声明请求期数据，避免构建期预渲染去连后端。
  await connection();

  let detail: ValuationDetailData | null = null;
  let history: ValuationHistoryData | null = null;

  try {
    const [detailResult, historyResult] = await Promise.allSettled([
      getCachedValuationDetail(code),
      getCachedValuationHistory(code, metric, windowKey),
    ]);

    if (detailResult.status === "fulfilled") {
      detail = mapValuationDetail(detailResult.value.data);
    } else {
      console.error("valuation detail SSR fetch failed:", detailResult.reason);
    }

    if (historyResult.status === "fulfilled") {
      history = mapValuationHistory(historyResult.value.data);
    } else {
      console.error("valuation history SSR fetch failed:", historyResult.reason);
    }
  } catch (error) {
    console.error("valuation detail SSR failed:", error);
  }

  return (
    <ValuationDetailClient
      code={code}
      detail={detail}
      history={history}
      initialMetric={metric}
      initialWindow={windowKey}
      initialMode={mode}
      initialSigma={sigma}
    />
  );
}

export default async function ValuationDetailPage({
  params,
  searchParams,
}: ValuationDetailPageProps) {
  const { code } = await params;
  const sp = await searchParams;
  const metricRaw = firstParam(sp.metric);
  const windowRaw = firstParam(sp.window);
  const modeRaw = firstParam(sp.mode);
  const sigmaRaw = firstParam(sp.sigma);
  const metric: ValuationMetric =
    metricRaw && DETAIL_METRICS.has(metricRaw)
      ? (metricRaw as ValuationMetric)
      : "pe_ttm";
  const windowKey: PercentileWindow =
    windowRaw && DETAIL_WINDOWS.has(windowRaw)
      ? (windowRaw as PercentileWindow)
      : "5y";
  const mode: "pct" | "sd" = modeRaw === "sd" ? "sd" : "pct";
  const sigma = sigmaRaw === "2" ? 2 : sigmaRaw === "3" ? 3 : 1;

  return (
    // 静态壳（容器 + 返回链接）先渲染；数据区域在 Suspense 内流式渲染，
    // fallback 只替换内容骨架，不整页 loading（2026-11-27 第二轮反馈 B5）。
    <ValuationDetailShell>
      <Suspense fallback={<ValuationDetailSkeleton />}>
        <ValuationDetailData
          code={code}
          metric={metric}
          window={windowKey}
          mode={mode}
          sigma={sigma}
        />
      </Suspense>
    </ValuationDetailShell>
  );
}
