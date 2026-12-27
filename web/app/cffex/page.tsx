import { Suspense } from "react";
import type { Metadata } from "next";
import { connection } from "next/server";
import { CffexClient } from "./CffexClient";
import CffexLoading from "./loading";
import { getCffexDashboard } from "@/lib/cffex-data";

export const metadata: Metadata = {
  title: "股指期货基差与展期 — 中金所 IF/IH/IC/IM",
  description:
    "中金所股指期货四合约基差、升贴水率、ACT365 年化与展期成本；仅同日收盘对齐，使用官方交易日历，缺失不推断。",
  alternates: { canonical: "/cffex" },
  openGraph: {
    title: "股指期货基差与展期 | Balanced Portfolio",
    description:
      "中金所股指期货四合约基差、升贴水率、ACT365 年化与展期成本；仅同日收盘对齐，使用官方交易日历，缺失不推断。",
    url: "/cffex",
  },
};

async function CffexData() {
  await connection();
  try {
    const data = await getCffexDashboard();
    return <CffexClient initialData={data} />;
  } catch (error) {
    const message = error instanceof Error ? error.message : "读取 CFFEX 数据失败";
    return <CffexClient initialData={null} error={message} />;
  }
}

export default function CffexPage() {
  return (
    <Suspense fallback={<CffexLoading />}>
      <CffexData />
    </Suspense>
  );
}
