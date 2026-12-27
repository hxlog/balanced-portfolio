import type { Metadata } from "next";
import { PublicAssetsPanel } from "./PublicAssetsPanel";

export const metadata: Metadata = {
  title: "资产池 — 股票 / 指数 / 基金 / ETF 统一检索",
  description:
    "按要求检索股票、指数、公募基金与 ETF：代码、名称、市场、分类、最新行情日与可用复权口径；打开页面不预加载全量数据。",
  alternates: { canonical: "/assets" },
  openGraph: {
    title: "资产池 | Balanced Portfolio",
    description: "股票 / 指数 / 基金 / ETF 统一检索与行情覆盖状态。",
    url: "/assets",
  },
};

export default function AssetsPage() {
  return (
    <div className="min-h-screen bg-background text-foreground">
      <div className="mx-auto w-full max-w-[1440px] px-4 pt-7 sm:px-6 sm:pt-9 lg:px-8">
        <header className="border-b border-border pb-4">
          <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">资产池</h1>
          <p className="mt-1.5 text-sm text-muted-foreground">
            股票、指数、公募基金与 ETF 的统一检索：输入代码 / 名称或选择类别与市场后查询覆盖与复权口径。
          </p>
        </header>
        <div className="mt-6 pb-16">
          <PublicAssetsPanel />
        </div>
      </div>
    </div>
  );
}
