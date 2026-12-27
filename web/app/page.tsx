import Link from "next/link";
import type { Metadata } from "next";
import { Button } from "@/components/ui/button";
import {
  Activity,
  ArrowRight,
  Calculator,
  CheckCircle2,
  Layers,
  TrendingUp,
} from "lucide-react";
import {
  BasisCalculator,
  McpCopyButton,
  StructurePayoffDemo,
} from "./LandingExamples";

export const metadata: Metadata = {
  title: "风险平价组合管理与回测平台",
  description:
    "以风险平价与四象限框架组织全球大类资产：风险平价组合管理、篮子六算法优化、无未来函数回测、指数估值与 PE/PB、股指期货四合约基差与展期、宏观与 BTC/ETH 两币合计、场外结构化产品定价与 MCP 研究接口。",
  alternates: { canonical: "/" },
  openGraph: {
    title: "Balanced Portfolio | 风险平价组合管理与回测",
    description:
      "以风险平价与四象限框架组织全球大类资产：风险平价组合管理、篮子六算法优化、无未来函数回测、指数估值与 PE/PB、股指期货四合约基差与展期、宏观与 BTC/ETH 两币合计、场外结构化产品定价与 MCP 研究接口。",
    url: "/",
    type: "website",
  },
};

const HERO_ENTRIES = [
  { href: "/dashboard", label: "风险平价回测系统", primary: true, arrow: true },
  { href: "/index-valuation", label: "指数估值工作台", primary: true, arrow: true },
  { href: "/crypto", label: "加密合约监控", primary: true, arrow: true },
  { href: "/otc-derivatives-pricing", label: "场外衍生品定价", primary: true, arrow: true },
  { href: "/cffex", label: "股指期货看板", primary: false, arrow: true },
  { href: "/macro", label: "宏观面板", primary: false, arrow: true },
  { href: "/mcp", label: "MCP 接入", primary: false, arrow: true },
  { href: "/methodology", label: "了解方法论", primary: false, arrow: true },
] as const;

const VALUE_POINTS = [
  {
    icon: Layers,
    title: "分散到什么程度",
    body: "不再只看 60/40 或等权。用协方差与风险贡献衡量每一类资产，把组合波动拆到可解释的粒度。",
  },
  {
    icon: Activity,
    title: "如何分散",
    body: "用增长与通胀四象限组织资产，再以风险平价约束权重，覆盖国内宽基、海外、黄金、债券与商品。",
  },
  {
    icon: TrendingUp,
    title: "可回测、可复制",
    body: "篮子工具支持六种优化方法，滚动再平衡与无未来函数回测。权重、调仓与归因过程可逐期检查。",
  },
] as const;

const TOOL_CARDS = [
  {
    href: "/dashboard",
    eyebrow: "组合优化与回测",
    title: "四象限组合与独立篮子",
    body: "四象限组合按风险平价回测。独立篮子工具支持风险平价、最大夏普、最大 Sortino、最小方差、等权与风险预算六种方法，含无未来函数回测、滚动再平衡、交易成本与归因。",
    cta: "打开回测",
  },
  {
    href: "/index-valuation",
    eyebrow: "指数估值",
    title: "PE/PB 与多窗口分位",
    body: "PE/PB、股息率与盈利收益率，多窗口分位、Valuation Band 与双散点矩阵。",
    cta: "查看估值",
  },
  {
    href: "/cffex",
    eyebrow: "股指期货",
    title: "四合约基差与展期价差",
    body: "IF / IH / IC / IM 的当月、次月、当季、次季四合约。展示基差、年化升贴水、合成综合年化与展期价差。",
    cta: "进入看板",
  },
  {
    href: "/macro",
    eyebrow: "宏观",
    title: "增长、通胀与流动性",
    body: "增长、通胀与流动性指标同屏，配合四象限判断宏观环境。只呈现状态，不做单点预测。",
    cta: "查看宏观",
  },
  {
    href: "/crypto",
    eyebrow: "加密",
    title: "BTC / ETH 两币合计",
    body: "以 BTC / ETH 两币合计口径汇总合约持仓、资金费率与大户因子，附与黄金、美股、DXY 的相关性观察。",
    cta: "查看加密",
  },
  {
    href: "/otc-derivatives-pricing",
    eyebrow: "场外衍生品",
    title: "雪球 / 凤凰 / 气囊 / 障碍",
    body: "雪球、凤凰、气囊、障碍。MC / 解析 / 数值积分，交易日历、ACT/365 与 BUS/252 双时钟、Greeks 与支付示意。",
    cta: "打开定价页",
  },
] as const;

const QUADRANTS = [
  { title: "过热", detail: "通胀↑ 增长↑", assets: "国内宽基 / 商品", tone: "text-warning" },
  { title: "滞胀", detail: "通胀↑ 增长↓", assets: "黄金 / 海外宽基", tone: "text-destructive" },
  { title: "复苏", detail: "通胀↓ 增长↑", assets: "红利 / 债券", tone: "text-success" },
  { title: "衰退", detail: "通胀↓ 增长↓", assets: "债券 / 黄金", tone: "text-weak" },
] as const;

const CFFEX_METHOD_HREF =
  "/methodology#%E8%82%A1%E6%8C%87%E6%9C%9F%E8%B4%A7%E5%8D%87%E8%B4%B4%E6%B0%B4%E5%88%86%E6%9E%90";
const OTC_METHOD_HREF =
  "/methodology#%E5%9C%BA%E5%A4%96%E7%BB%93%E6%9E%84%E5%8C%96%E4%BA%A7%E5%93%81%E5%AE%9A%E4%BB%B7";

const CFFEX_POINTS = [
  {
    icon: Activity,
    title: "四合约监控",
    body: "覆盖 IF / IH / IC / IM 的当月、次月、当季、次季合约矩阵，观察期限结构与升贴水状态。",
  },
  {
    icon: TrendingUp,
    title: "基差与合成升贴水",
    body: "基差 = 期货 − 现货。展示年化升贴水与合成综合年化（0.6 × 次月 + 0.4 × 当季），剔除当月交割日异常波动。",
  },
  {
    icon: Layers,
    title: "展期价差与分位",
    body: "近远月价差、展期年化、历史分位与标准差，用于评估对冲成本与展期节奏。",
  },
] as const;

const OTC_POINTS = [
  {
    icon: Calculator,
    title: "多结构条款",
    body: "雪球双票息（敲出 / 红利）、凤凰条件派息、气囊参与率与障碍敲入敲出。",
  },
  {
    icon: Activity,
    title: "三种定价引擎",
    body: "Monte Carlo、Black-Scholes 闭式解与数值积分，按 A 股交易日历模拟路径。",
  },
  {
    icon: TrendingUp,
    title: "簿记与敞口",
    body: "ACT/365 计息、BUS/252 折现。输出 PV、Greeks、PoL 与到期支付示意。",
  },
] as const;

const METHODOLOGY_LINKS = [
  {
    title: "四象限与风险平价",
    desc: "用增长与通胀坐标组织资产，再把风险贡献拉回均衡。",
    href: "/methodology",
  },
  {
    title: "篮子六算法与回测口径",
    desc: "覆盖风险平价、最大夏普、最大 Sortino、最小方差、等权与风险预算，以及再平衡、交易成本与归因。",
    href: "/methodology",
  },
  {
    title: "指数估值与 PE/PB",
    desc: "分位、Valuation Band 与使用边界。",
    href: "/methodology",
  },
  {
    title: "股指期货升贴水分析",
    desc: "四合约、合成年化与展期价差。",
    href: CFFEX_METHOD_HREF,
  },
  {
    title: "场外结构化产品定价",
    desc: "双时钟、Greeks 与路径依赖支付。",
    href: OTC_METHOD_HREF,
  },
] as const;

export default function Home() {
  return (
    <div className="flex-1 flex flex-col">
      <section className="relative pt-16 pb-16 lg:pt-28 lg:pb-24 px-4 sm:px-6 overflow-hidden">
        <div
          className="absolute inset-0 z-0 pointer-events-none"
          style={{
            background:
              "radial-gradient(ellipse 80% 60% at 50% 0%, rgba(14, 165, 233, 0.12) 0%, rgba(14, 165, 233, 0.05) 38%, rgba(14, 165, 233, 0) 72%)",
          }}
          aria-hidden="true"
        />
        <div className="container mx-auto max-w-5xl relative z-10 text-center">
          <div className="inline-flex items-center rounded-full border border-border px-3 py-1 text-xs sm:text-sm text-muted-foreground mb-5 sm:mb-8">
            <span className="flex h-2 w-2 rounded-full bg-primary mr-2" aria-hidden="true" />
            风险平价组合管理与回测工具
          </div>
          <h1 className="text-[clamp(1.75rem,8.5vw,3rem)] sm:text-5xl md:text-7xl font-bold tracking-tight mb-5 sm:mb-6 leading-tight">
            像机构一样 <br /> 配置全球大类资产
          </h1>
          <p className="text-balance text-base sm:text-xl text-foreground/80 max-w-3xl mx-auto mb-8 sm:mb-10 leading-relaxed">
            <span className="block">把风险分散到股票、债券、黄金与商品。</span>
            <span className="block">比较资产估值，回测不同权重在市场波动中的表现。</span>
          </p>
          <div className="mx-auto grid max-w-5xl grid-cols-2 gap-2 sm:gap-3 lg:grid-cols-4">
            {HERO_ENTRIES.map((entry) => (
              <Button
                key={entry.href}
                asChild
                size="lg"
                variant={entry.primary ? "default" : "outline"}
                className={`h-auto min-h-11 w-full justify-center rounded-full px-2 py-2.5 text-sm leading-snug whitespace-normal sm:px-5 sm:text-base sm:whitespace-nowrap ${
                  entry.primary
                    ? ""
                    : "border-primary/30 text-primary hover:bg-primary/10 hover:text-primary"
                }`}
              >
                <Link href={entry.href}>
                  {entry.label}
                  {entry.arrow ? (
                    <ArrowRight className="ml-2 hidden h-4 w-4 shrink-0 sm:block" aria-hidden="true" />
                  ) : null}
                </Link>
              </Button>
            ))}
          </div>
        </div>
      </section>

      <section className="py-24 px-6 bg-bg-subtle/50">
        <div className="container mx-auto max-w-[1600px]">
          <div className="grid md:grid-cols-3 gap-12">
            {VALUE_POINTS.map((point) => {
              const Icon = point.icon;
              return (
                <div key={point.title} className="space-y-4">
                  <div className="w-12 h-12 rounded-lg bg-primary/10 text-primary flex items-center justify-center">
                    <Icon className="w-6 h-6" aria-hidden="true" />
                  </div>
                  <h3 className="text-xl font-medium">{point.title}</h3>
                  <p className="text-muted-foreground leading-relaxed">{point.body}</p>
                </div>
              );
            })}
          </div>
        </div>
      </section>

      <section className="py-20 px-6">
        <div className="container mx-auto max-w-[1600px]">
          <div className="mb-10 flex flex-wrap items-end justify-between gap-3">
            <div className="max-w-2xl">
              <h2 className="text-3xl font-semibold tracking-tight">研究工具</h2>
              <p className="mt-2 text-muted-foreground">从组合到衍生品，同一套数据口径与研究方法。</p>
            </div>
            <Button asChild variant="outline" className="rounded-full">
              <Link href="/dashboard">
                进入组合回测 <ArrowRight className="ml-2 w-4 h-4" aria-hidden="true" />
              </Link>
            </Button>
          </div>
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {TOOL_CARDS.map((card) => (
              <Link
                key={card.href}
                href={card.href}
                className="group flex flex-col rounded-2xl border border-border bg-card p-6 transition-colors hover:border-primary/40"
              >
                <div className="text-xs font-medium text-primary">{card.eyebrow}</div>
                <h3 className="mt-2 text-lg font-medium tracking-tight">{card.title}</h3>
                <p className="mt-2 flex-1 text-sm leading-relaxed text-muted-foreground">{card.body}</p>
                <span className="mt-5 inline-flex items-center gap-1 text-xs font-medium text-muted-foreground transition-colors group-hover:text-primary">
                  {card.cta}
                  <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                </span>
              </Link>
            ))}
          </div>
        </div>
      </section>

      <section id="methodology" className="py-24 lg:py-32 px-6 border-t border-border">
        <div className="container mx-auto max-w-[1600px]">
          <div className="grid lg:grid-cols-2 gap-16 items-center">
            <div className="space-y-8">
              <div className="space-y-4">
                <div className="text-xs font-medium uppercase tracking-[0.18em] text-primary">Methodology</div>
                <h2 className="text-3xl md:text-4xl font-semibold tracking-tight">四象限资产配置矩阵</h2>
                <p className="text-lg text-muted-foreground leading-relaxed">
                  经济环境在增长与通胀两个维度之间切换。把大类资产放进四个象限，先分散风险来源，再谈权重优化。
                </p>
              </div>
              <div className="grid grid-cols-2 gap-px bg-border rounded-xl overflow-hidden">
                {QUADRANTS.map((quadrant) => (
                  <div
                    key={quadrant.title}
                    className="bg-card p-4 sm:p-6 aspect-square flex flex-col justify-between"
                  >
                    <div>
                      <div className={`text-sm font-medium ${quadrant.tone}`}>{quadrant.title}</div>
                      <div className="mt-1 text-xs text-muted-foreground">{quadrant.detail}</div>
                    </div>
                    <div className="text-sm text-muted-foreground">{quadrant.assets}</div>
                  </div>
                ))}
              </div>
            </div>

            <div className="relative overflow-hidden rounded-2xl border border-border bg-card p-6 sm:p-8">
              <div
                className="pointer-events-none absolute -right-20 -top-20 h-56 w-56 rounded-full bg-primary/10 blur-3xl"
                aria-hidden="true"
              />
              <div className="relative flex justify-between items-start gap-4 mb-6">
                <div>
                  <h3 className="text-xl font-medium mb-1">组合优化与回测</h3>
                  <p className="text-sm text-muted-foreground">同一口径比较权重、换手、风险贡献与回撤。</p>
                </div>
                <div className="shrink-0 rounded-full bg-primary/10 px-3 py-1 text-xs font-medium text-primary">
                  风险平价
                </div>
              </div>
              <div className="relative grid grid-cols-2 sm:grid-cols-4 gap-2">
                {["四象限选品", "风险平价配置", "无未来函数回测", "权重与归因"].map((step, index) => (
                  <div key={step} className="rounded-xl border border-border/60 bg-bg-subtle/40 p-3">
                    <div className="font-mono text-[11px] text-primary">0{index + 1}</div>
                    <div className="mt-1 text-sm font-medium leading-snug">{step}</div>
                  </div>
                ))}
              </div>
              <div className="relative mt-5 flex flex-wrap gap-2 text-xs text-muted-foreground">
                {["滚动再平衡", "交易成本", "风险贡献", "最大回撤", "绩效归因"].map((tag) => (
                  <span key={tag} className="rounded-full border border-border bg-background px-2.5 py-1">
                    {tag}
                  </span>
                ))}
              </div>
              <div className="relative mt-6 rounded-xl border border-border/60 bg-bg-subtle/30 p-4">
                <div className="text-xs font-medium text-muted-foreground">研究流程</div>
                <p className="mt-2 text-sm leading-relaxed text-muted-foreground">
                  先定义四象限与资产池，再按风险平价配置权重，沿同一交易日历滚动回测，最后拆解收益与风险来源。
                </p>
              </div>
              <Button asChild className="relative mt-6 w-full rounded-full" variant="secondary">
                <Link href="/dashboard">
                  查看完整回测示例 <ArrowRight className="ml-2 w-4 h-4" aria-hidden="true" />
                </Link>
              </Button>
            </div>
          </div>
        </div>
      </section>

      <section className="py-24 px-6 bg-bg-subtle/50 border-t border-border">
        <div className="container mx-auto max-w-[1600px]">
          <div className="grid lg:grid-cols-2 gap-16 items-center">
            <div className="space-y-8">
              <div className="space-y-4">
                <div className="text-xs font-medium uppercase tracking-[0.18em] text-primary">Futures</div>
                <h2 className="text-3xl md:text-4xl font-semibold tracking-tight">中金所股指期货看板</h2>
                <p className="text-lg text-muted-foreground leading-relaxed">
                  为 Alpha 对冲与期权管理准备的基差看板：把四合约、升贴水与展期价差放在同一条期限结构上。
                </p>
              </div>
              <div className="space-y-5">
                {CFFEX_POINTS.map((point) => {
                  const Icon = point.icon;
                  return (
                    <div key={point.title} className="flex items-start gap-4">
                      <div className="w-8 h-8 rounded-lg bg-primary/10 text-primary flex items-center justify-center shrink-0 mt-0.5">
                        <Icon className="w-4 h-4" aria-hidden="true" />
                      </div>
                      <div>
                        <h3 className="text-base font-medium">{point.title}</h3>
                        <p className="text-sm text-muted-foreground mt-1 leading-relaxed">{point.body}</p>
                      </div>
                    </div>
                  );
                })}
              </div>
              <div className="flex flex-col sm:flex-row gap-4 pt-2">
                <Button asChild size="lg" className="rounded-full px-8 text-base">
                  <Link href="/cffex">
                    进入看板 <ArrowRight className="ml-2 w-4 h-4" aria-hidden="true" />
                  </Link>
                </Button>
                <Button asChild size="lg" variant="outline" className="rounded-full px-8 text-base">
                  <Link href={CFFEX_METHOD_HREF}>了解升贴水率</Link>
                </Button>
              </div>
            </div>
            <BasisCalculator />
          </div>
        </div>
      </section>

      <section className="py-24 px-6 border-t border-border">
        <div className="container mx-auto max-w-[1600px]">
          <div className="mb-10 max-w-2xl">
            <div className="text-xs font-medium uppercase tracking-[0.18em] text-primary">Macro &amp; Crypto</div>
            <h2 className="mt-3 text-3xl md:text-4xl font-semibold tracking-tight">宏观与加密：补充两个观察面</h2>
            <p className="mt-3 text-lg text-muted-foreground leading-relaxed">
              宏观提供增长与通胀背景。加密只看 BTC 与 ETH 两币合计，不把首页做成行情大屏。
            </p>
          </div>
          <div className="grid lg:grid-cols-2 gap-6">
            <div className="rounded-2xl border border-border bg-card p-6 sm:p-8">
              <div className="flex items-start justify-between gap-4">
                <div>
                  <div className="text-xs font-medium text-primary">宏观</div>
                  <h3 className="mt-2 text-xl font-medium">增长、通胀与流动性</h3>
                </div>
                <div className="rounded-lg bg-primary/10 p-2 text-primary">
                  <Activity className="h-5 w-5" aria-hidden="true" />
                </div>
              </div>
              <p className="mt-3 text-sm leading-relaxed text-muted-foreground">
                把增长、通胀与流动性指标放在同一面板，配合四象限定位宏观环境。只呈现指标与状态，不做单点预测。
              </p>
              <div className="mt-6 grid grid-cols-3 gap-2">
                {["增长", "通胀", "流动性"].map((item) => (
                  <div
                    key={item}
                    className="rounded-xl border border-border/60 bg-bg-subtle/40 px-3 py-3 text-center text-sm font-medium"
                  >
                    {item}
                  </div>
                ))}
              </div>
              <Link
                href="/macro"
                className="mt-6 inline-flex items-center gap-1 text-sm font-medium text-primary hover:underline"
              >
                查看宏观面板 <ArrowRight className="h-4 w-4" aria-hidden="true" />
              </Link>
            </div>

            <div className="rounded-2xl border border-border bg-card p-6 sm:p-8">
              <div className="flex items-start justify-between gap-4">
                <div>
                  <div className="text-xs font-medium text-primary">加密</div>
                  <h3 className="mt-2 text-xl font-medium">BTC / ETH 两币合计</h3>
                </div>
                <div className="rounded-lg bg-primary/10 p-2 text-primary">
                  <TrendingUp className="h-5 w-5" aria-hidden="true" />
                </div>
              </div>
              <p className="mt-3 text-sm leading-relaxed text-muted-foreground">
                合约与资金面以 BTC、ETH 两币合计口径汇总，避免逐币堆叠。保留与黄金、美股、DXY 的相关性观察。
              </p>
              <div className="mt-6 rounded-xl border border-border/60 bg-bg-subtle/40 p-4">
                <div className="text-xs text-muted-foreground">统计口径</div>
                <div className="mt-3 flex flex-wrap items-center gap-2">
                  {["BTC", "ETH", "两币合计"].map((item, index) => (
                    <span
                      key={item}
                      className={
                        index === 2
                          ? "rounded-full bg-primary px-3 py-1 text-xs font-medium text-primary-foreground"
                          : "rounded-full border border-border bg-background px-3 py-1 text-xs font-medium"
                      }
                    >
                      {item}
                    </span>
                  ))}
                </div>
                <div className="mt-3 grid grid-cols-2 gap-2 text-[11px] text-muted-foreground">
                  {[
                    "合约持仓 OI",
                    "资金费率分位",
                    "大户多空账户",
                    "大户多空持仓",
                    "Smart Money 乖离",
                    "BTC 相关性",
                  ].map((item) => (
                    <span
                      key={item}
                      className="rounded-lg border border-border/60 bg-background/60 px-2.5 py-1.5"
                    >
                      {item}
                    </span>
                  ))}
                </div>
              </div>
              <Link
                href="/crypto"
                className="mt-6 inline-flex items-center gap-1 text-sm font-medium text-primary hover:underline"
              >
                查看加密看板 <ArrowRight className="h-4 w-4" aria-hidden="true" />
              </Link>
            </div>
          </div>
        </div>
      </section>

      <section className="py-24 px-6 border-t border-border">
        <div className="container mx-auto max-w-[1600px]">
          <div className="grid lg:grid-cols-2 gap-16 items-center">
            <div className="space-y-8">
              <div className="space-y-4">
                <div className="text-xs font-medium uppercase tracking-[0.18em] text-primary">Derivatives</div>
                <h2 className="text-3xl md:text-4xl font-semibold tracking-tight">场外结构化衍生品定价</h2>
                <p className="text-lg text-muted-foreground leading-relaxed">
                  把雪球、凤凰、气囊与障碍放进同一套定价与簿记流程：条款、路径、Greeks、PV 与 PoL 一起看。
                </p>
              </div>
              <div className="space-y-5">
                {OTC_POINTS.map((point) => {
                  const Icon = point.icon;
                  return (
                    <div key={point.title} className="flex items-start gap-4">
                      <div className="w-8 h-8 rounded-lg bg-primary/10 text-primary flex items-center justify-center shrink-0 mt-0.5">
                        <Icon className="w-4 h-4" aria-hidden="true" />
                      </div>
                      <div>
                        <h3 className="text-base font-medium">{point.title}</h3>
                        <p className="text-sm text-muted-foreground mt-1 leading-relaxed">{point.body}</p>
                      </div>
                    </div>
                  );
                })}
              </div>
              <div className="flex flex-wrap gap-3">
                <Button asChild className="rounded-full">
                  <Link href="/otc-derivatives-pricing">
                    打开定价页 <ArrowRight className="ml-2 w-4 h-4" aria-hidden="true" />
                  </Link>
                </Button>
                <Button asChild variant="outline" className="rounded-full">
                  <Link href={OTC_METHOD_HREF}>查看方法论</Link>
                </Button>
              </div>
            </div>
            <StructurePayoffDemo />
          </div>
        </div>
      </section>

      <section id="mcp" className="py-24 px-6 bg-bg-subtle/50 border-t border-border">
        <div className="container mx-auto max-w-[1600px]">
          <div className="grid lg:grid-cols-2 gap-10 xl:gap-16 items-start">
            <div className="rounded-xl border border-border bg-card p-6 sm:p-8">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <div className="text-xs font-medium text-primary">MCP</div>
                  <h2 className="mt-2 text-2xl md:text-3xl font-semibold tracking-tight">
                    把研究接口接进你的助手
                  </h2>
                </div>
                <span className="rounded-full border border-border bg-bg-subtle px-3 py-1 text-xs text-muted-foreground">
                  GitHub OAuth · Bearer Token
                </span>
              </div>
              <p className="mt-4 text-muted-foreground leading-relaxed">
                通过 GitHub OAuth 授权（注册满 90 天的可信账号）后签发 <code className="font-mono text-xs">bp_mcp_*</code> 令牌；所有请求（含 initialize / tools/list）须携带 <code className="font-mono text-xs">Authorization: Bearer</code>，不支持匿名访问。用标准 MCP 客户端读取研究数据，仅供学习与研究。
              </p>
              <div className="mt-5">
                <McpCopyButton />
              </div>
              <div className="mt-5 grid grid-cols-2 gap-3 sm:grid-cols-4">
                {[
                  ["2", "次 / 秒"],
                  ["15", "次/分峰值"],
                  ["100", "次 / 天"],
                  ["2", "并发上限"],
                ].map(([value, unit]) => (
                  <div
                    key={unit}
                    className="rounded-xl border border-border/60 bg-bg-subtle/40 px-3 py-3 text-center"
                  >
                    <div className="font-mono text-lg font-semibold tabular-nums">{value}</div>
                    <div className="mt-0.5 text-[11px] text-muted-foreground">{unit}</div>
                  </div>
                ))}
              </div>
              <div className="mt-5 flex flex-wrap gap-3">
                <Button asChild className="rounded-full">
                  <Link href="/mcp">
                    查看教程 <ArrowRight className="ml-2 w-4 h-4" aria-hidden="true" />
                  </Link>
                </Button>
              </div>
            </div>

            <div>
              <div className="text-xs font-medium uppercase tracking-[0.18em] text-primary">Methodology</div>
              <h2 className="mt-2 text-2xl md:text-3xl font-semibold tracking-tight">五篇方法论</h2>
              <p className="mt-3 text-muted-foreground leading-relaxed">
                从资产配置到衍生品定价，把每个假设、公式与边界写清楚。
              </p>
              <ul className="mt-6 divide-y divide-border overflow-hidden rounded-2xl border border-border bg-card">
                {METHODOLOGY_LINKS.map((item, index) => (
                  <li key={item.title}>
                    <Link
                      href={item.href}
                      className="group flex items-start gap-4 p-4 sm:p-5 transition-colors hover:bg-accent/40"
                    >
                      <span className="mt-0.5 font-mono text-xs text-primary">0{index + 1}</span>
                      <span className="min-w-0 flex-1">
                        <span className="block text-sm font-medium group-hover:text-primary">
                          {item.title}
                        </span>
                        <span className="mt-1 block text-xs leading-relaxed text-muted-foreground">
                          {item.desc}
                        </span>
                      </span>
                      <ArrowRight
                        className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-primary motion-reduce:transform-none"
                        aria-hidden="true"
                      />
                    </Link>
                  </li>
                ))}
              </ul>
            </div>
          </div>

          <div className="mt-16 border-t border-border pt-8">
            <div className="flex flex-wrap justify-center gap-x-8 gap-y-3 text-sm text-muted-foreground">
              {["机构投资者", "专业投资者", "资深二级市场散户"].map((label) => (
                <span key={label} className="inline-flex items-center gap-2">
                  <CheckCircle2 className="h-4 w-4 text-primary" aria-hidden="true" />
                  {label}
                </span>
              ))}
            </div>
            <p className="mx-auto mt-6 max-w-3xl text-center text-xs leading-relaxed text-muted-foreground">
              研究免责声明：本站内容用于研究与教育，基于公开数据与模型假设，不构成投资建议、收益承诺或要约。历史回测不代表未来表现。估值、基差、宏观与加密指标可能滞后或出错。请独立判断并自行承担风险。
            </p>
            <p className="mt-5 text-center text-xs font-medium text-muted-foreground">
              Balanced Portfolio · 风险平价组合管理与回测
            </p>
          </div>
        </div>
      </section>
    </div>
  );
}
