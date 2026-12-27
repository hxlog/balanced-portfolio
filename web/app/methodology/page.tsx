import type { Metadata } from "next";
import type { ReactNode } from "react";
import Link from "next/link";
import { ArrowRight, CheckCircle2, Layers } from "lucide-react";
import { Button } from "@/components/ui/button";
import { DashboardToc, type TocItem } from "@/components/DashboardToc";
import {
  METHOD_ARTICLES,
  OTC_ENGINES,
  QUADRANT_METHODS,
  SIX_BASKET_METHODS,
  STRESS_SCENARIOS,
} from "@/lib/method-notes";
import {
  CffexDemo,
  CryptoDemo,
  OtcDemo,
  RiskParityDemo,
  ValuationDemo,
} from "./ResearchNotes";

export const metadata: Metadata = {
  title: "方法论：指数估值、风险平价、股指期货、加密货币与场外衍生品定价",
  description:
    "五篇可复核的方法说明：3 年正样本 PE/PB 分位与隐含 ROE、风险贡献与六种篮子方法、股指期货基差与展期、BTC/ETH 同 UTC 完整口径与 IC/ICIR、场外衍生品双时钟与引擎边界。",
  alternates: { canonical: "/methodology" },
  openGraph: {
    title: "方法论 | Balanced Portfolio",
    description:
      "把假设、公式与边界写清楚：指数估值、风险平价、股指期货、加密货币、场外衍生品定价。",
    url: "/methodology",
    type: "article",
  },
};

const TOC_ITEMS: TocItem[] = METHOD_ARTICLES.map((article) => ({
  id: article.id,
  label: article.label,
}));

function getArticleMeta(id: string) {
  const meta = METHOD_ARTICLES.find((article) => article.id === id);
  if (!meta) throw new Error(`Unknown methodology article: ${id}`);
  return meta;
}

const VALUATION_META = getArticleMeta("指数估值");
const RISK_META = getArticleMeta("风险平价");
const CFFEX_META = getArticleMeta("股指期货");
const CRYPTO_META = getArticleMeta("加密货币");
const OTC_META = getArticleMeta("场外衍生品定价");

/* -------------------------------------------------------------------------- */
/* MathML（浏览器原生渲染，不依赖 KaTeX CSS）                                     */
/* -------------------------------------------------------------------------- */

function M({ ml, label }: { ml: string; label: string }) {
  return (
    <span
      role="math"
      aria-label={label}
      className="inline-block align-middle [&_math]:inline"
      dangerouslySetInnerHTML={{
        __html: `<math xmlns="http://www.w3.org/1998/Math/MathML">${ml}</math>`,
      }}
    />
  );
}

function Formula({
  ml,
  label,
  className = "",
}: {
  ml: string;
  label: string;
  className?: string;
}) {
  return (
    <div
      role="math"
      aria-label={label}
      className={`overflow-x-auto rounded-xl border border-border/70 bg-bg-subtle/60 px-3 py-2 text-foreground [&_math]:mx-auto [&_math]:block ${className}`}
      dangerouslySetInnerHTML={{
        __html: `<math xmlns="http://www.w3.org/1998/Math/MathML" display="block">${ml}</math>`,
      }}
    />
  );
}

const PERCENTILE_ML = `
  <msub><mi>P</mi><mtext>rank</mtext></msub>
  <mo>=</mo><mn>100</mn><mo>×</mo>
  <mfrac>
    <mrow><mo>#</mo><mo>{</mo><msub><mi>x</mi><mi>i</mi></msub><mo>&lt;</mo><mi>x</mi><mo>}</mo><mo>+</mo><mn>0.5</mn><mo>·</mo><mo>#</mo><mo>{</mo><msub><mi>x</mi><mi>i</mi></msub><mo>=</mo><mi>x</mi><mo>}</mo></mrow>
    <mi>N</mi>
  </mfrac>
`;

const RC_FORMULA_ML = `
  <msub><mi>RC</mi><mi>i</mi></msub><mo>=</mo>
  <mfrac>
    <mrow>
      <msub><mi>w</mi><mi>i</mi></msub><mo>·</mo>
      <msub><mrow><mo>(</mo><mi>Σ</mi><mi>w</mi><mo>)</mo></mrow><mi>i</mi></msub>
    </mrow>
    <mrow><msup><mi>w</mi><mo>⊤</mo></msup><mi>Σ</mi><mi>w</mi></mrow>
  </mfrac>
`;

const DRIFT_FORMULA_ML = `
  <munder><mtext>max</mtext><mi>i</mi></munder>
  <mrow><mo>|</mo><msubsup><mi>w</mi><mi>i</mi><mtext>actual</mtext></msubsup><mo>−</mo><msubsup><mi>w</mi><mi>i</mi><mtext>target</mtext></msubsup><mo>|</mo></mrow>
  <mo>&gt;</mo><mn>5.00</mn><mtext>pp</mtext>
`;

const ASSET_CONTRIB_FORMULA_ML = `
  <msub><mi>C</mi><mi>i</mi></msub><mo>=</mo>
  <munder><mo>∑</mo><mi>t</mi></munder>
  <mrow>
    <mfrac>
      <msub><mi>V</mi><mrow><mi>t</mi><mo>−</mo><mn>1</mn></mrow></msub>
      <msub><mi>V</mi><mn>0</mn></msub>
    </mfrac>
    <msub><mi>w</mi><mi>i</mi></msub><mo>(</mo><mi>t</mi><mo>)</mo>
    <msub><mi>r</mi><mi>i</mi></msub><mo>(</mo><mi>t</mi><mo>)</mo>
  </mrow>
`;

const CFFEX_FORMULA_ML = `
  <mtable columnalign="left" rowspacing="0.7em">
    <mtr><mtd>
      <mtext>基差</mtext><mo>=</mo><mi>S</mi><mo>−</mo><mi>F</mi>
    </mtd></mtr>
    <mtr><mtd>
      <mtext>升贴水率</mtext><mo>=</mo>
      <mrow><mo>(</mo><mfrac><mi>F</mi><mi>S</mi></mfrac><mo>−</mo><mn>1</mn><mo>)</mo></mrow>
      <mo>×</mo><mn>100</mn><mo>%</mo>
    </mtd></mtr>
    <mtr><mtd>
      <mtext>年化</mtext><mo>=</mo>
      <mfrac>
        <mrow><mtext>升贴水率</mtext><mo>×</mo><mn>365</mn></mrow>
        <mtext>到期天数</mtext>
      </mfrac>
    </mtd></mtr>
    <mtr><mtd>
      <mtext>展期多头成本</mtext><mo>=</mo>
      <mfrac>
        <mrow><msub><mi>F</mi><mtext>远</mtext></msub><mo>−</mo><msub><mi>F</mi><mtext>近</mtext></msub></mrow>
        <mi>S</mi>
      </mfrac>
      <mo>×</mo><mn>100</mn><mo>%</mo>
    </mtd></mtr>
  </mtable>
`;

const IC_FORMULA_ML = `
  <mtable columnalign="left" rowspacing="0.7em">
    <mtr><mtd>
      <msub><mi>IC</mi><mi>h</mi></msub><mo>=</mo>
      <mtext>Spearman</mtext><mo>(</mo><msub><mi>f</mi><mi>t</mi></msub><mo>,</mo>
      <mfrac><msub><mi>C</mi><mrow><mi>t</mi><mo>+</mo><mi>h</mi></mrow></msub><msub><mi>C</mi><mi>t</mi></msub></mfrac><mo>−</mo><mn>1</mn><mo>)</mo>
    </mtd></mtr>
    <mtr><mtd>
      <mi>ICIR</mi><mo>=</mo>
      <mfrac>
        <mrow><mtext>mean</mtext><mo>(</mo><msub><mi>IC</mi><mi>b</mi></msub><mo>)</mo></mrow>
        <mrow><mtext>std</mtext><mo>(</mo><msub><mi>IC</mi><mi>b</mi></msub><mo>)</mo></mrow>
      </mfrac>
    </mtd></mtr>
  </mtable>
`;

const OTC_PAYOFF_FORMULA_ML = `
  <mtext>支付</mtext><mo>=</mo>
  <mfrac>
    <mrow><mtext>参与率</mtext><mo>×</mo><mo>(</mo><msub><mi>S</mi><mi>T</mi></msub><mo>−</mo><mi>K</mi><mo>)</mo></mrow>
    <msub><mi>S</mi><mn>0</mn></msub>
  </mfrac>
  <mo>×</mo><mtext>名义</mtext>
`;

/* -------------------------------------------------------------------------- */
/* 页面辅助                                                                     */
/* -------------------------------------------------------------------------- */

function AliasAnchors({ ids }: { ids: readonly string[] }) {
  return (
    <>
      {ids.map((id) => (
        <span key={id} id={id} className="block h-0 scroll-mt-24" aria-hidden="true" />
      ))}
    </>
  );
}

function ArticleTitle({
  index,
  title,
  lead,
}: {
  index: string;
  title: string;
  lead: string;
}) {
  return (
    <header className="mb-5">
      <div className="flex items-center gap-3 text-xs text-muted-foreground">
        <span className="font-mono text-primary">{index}</span>
        <span className="h-px w-8 bg-border" aria-hidden="true" />
        <span>方法说明</span>
      </div>
      <h2 className="mt-2 text-2xl font-semibold tracking-tight text-foreground md:text-3xl">
        {title}
      </h2>
      <p className="mt-2 max-w-3xl text-sm leading-6 text-muted-foreground md:text-base">{lead}</p>
    </header>
  );
}

function Cta({ href, label }: { href: string; label: string }) {
  return (
    <Button asChild className="rounded-full">
      <Link href={href}>
        {label}
        <ArrowRight className="ml-2 h-4 w-4" aria-hidden="true" />
      </Link>
    </Button>
  );
}

function NoteCard({
  title,
  children,
}: {
  title: string;
  children: ReactNode;
}) {
  return (
    <div className="rounded-xl border border-border bg-card p-5">
      <h3 className="text-sm font-semibold tracking-tight text-foreground">{title}</h3>
      {children}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* Page                                                                         */
/* -------------------------------------------------------------------------- */

const MACRO_QUADRANTS = [
  { name: "过热", colorClass: "text-warning", desc: "增长↑ 通胀↑：政策偏紧，股票承压。" },
  { name: "滞胀", colorClass: "text-destructive", desc: "增长↓ 通胀↑：股债双杀风险高。" },
  { name: "复苏", colorClass: "text-success", desc: "增长↑ 通胀↓：风险资产占优。" },
  { name: "衰退", colorClass: "text-weak", desc: "增长↓ 通胀↓：债券与现金占优。" },
] as const;

export default function MethodologyPage() {
  return (
    <div className="relative isolate pt-28 pb-20">
      <div className="container mx-auto max-w-6xl px-4 sm:px-6 lg:px-8">
        <header className="max-w-3xl">
          <div className="inline-flex items-center gap-2 rounded-full border border-border bg-card/70 px-3 py-1 text-xs text-muted-foreground">
            <Layers className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
            五篇方法说明
          </div>
          <h1 className="mt-5 text-3xl font-semibold tracking-tight text-foreground sm:text-4xl md:text-5xl">
            把假设、公式与边界写清楚
          </h1>
          <p className="mt-4 text-base leading-7 text-muted-foreground sm:text-lg">
            指数估值、风险平价、股指期货、加密货币、场外衍生品定价。每篇配一个可操作的算例图，
            先看视觉反馈，再读口径与限制；算例均明确标注非实时，不构成预测。
          </p>
          <div className="mt-5 flex flex-wrap gap-2 text-xs text-muted-foreground">
            {["算例非实时", "公式用原生 MathML", "无未来函数口径", "仅研究与教育"].map((item) => (
              <span
                key={item}
                className="inline-flex items-center gap-1.5 rounded-full border border-border bg-card px-2.5 py-1"
              >
                <CheckCircle2 className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                {item}
              </span>
            ))}
          </div>
        </header>

        <nav aria-label="本页目录（移动）" className="mt-8 lg:hidden">
          <div className="mb-2 text-xs font-medium text-muted-foreground">本页目录</div>
          <div className="-mx-1 flex gap-2 overflow-x-auto px-1 pb-1">
            {TOC_ITEMS.map((item, index) => (
              <a
                key={item.id}
                href={`#${item.id}`}
                className="inline-flex shrink-0 items-center gap-1.5 rounded-full border border-border bg-card px-3 py-1.5 text-xs text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary"
              >
                <span className="font-mono text-[11px] text-primary">
                  {String(index + 1).padStart(2, "0")}
                </span>
                {item.label}
              </a>
            ))}
          </div>
        </nav>

        <div className="mt-8 flex items-start gap-8 xl:gap-10">
          <DashboardToc items={TOC_ITEMS} />

          <div className="min-w-0 flex-1 space-y-14">
            {/* 01 指数估值 */}
            <article id="指数估值" className="scroll-mt-24">
              <AliasAnchors ids={VALUATION_META.aliases} />
              <ArticleTitle
                index="01"
                title="指数估值"
                lead="用滚动窗口的 midrank 分位读 PE/PB，把行业热力、隐含 ROE 与日频 MVI 放回同一口径。"
              />
              <ValuationDemo />
              <div className="mt-4 grid gap-4 lg:grid-cols-2">
                <NoteCard title="分位、热力与隐含 ROE">
                  <Formula
                    ml={PERCENTILE_ML}
                    label="midrank 分位公式：100 乘以（小于当前值的个数加 0.5 倍等于当前值的个数）除以样本总数 N"
                    className="mt-3"
                  />
                  <ul className="mt-3 space-y-2 text-xs leading-6 text-muted-foreground">
                    <li>
                      <strong className="font-medium text-foreground">midrank 分位与样本门槛：</strong>
                      分位 = (count(&lt;x) + 0.5·count(=x)) / N × 100（N 为剔除缺失后的有效观测数，并列值取平均秩）；窗口 1 年至少 40 个有效观测、3/5/10 年及全部至少 120 个，不足返回空（显示“—”），不补 0、不补前值。PE/PB 采集端只写入正值（非正值视同缺失）。
                    </li>
                    <li>
                      <strong className="font-medium text-foreground">行业热力等权：</strong>
                      只纳入 PE、PB 两项 3 年分位都有效的指数，行业内每个指数等权；
                      热度 =（PE 均值分位 + PB 均值分位）/ 2，不按市值加权。
                    </li>
                    <li>
                      <strong className="font-medium text-foreground">日频 MVI（mvi_daily_v2）：</strong>
                      机会 MVI = 0.70 × (100 − 估值分) + 0.30 × (100 − 风险分)。估值分 = 4 只宽基 PE(TTM)
                      756 日滚动分位均值（0 便宜 / 100 昂贵）；风险分 = 250 日乖离率分位与 120 日涨幅分位等权（0 冷清 / 100 过热）。
                      样本外门禁（分块 IC / ICIR、t 检验、bootstrap、早/近段稳定性、覆盖率）阈值与 purged 年块写死在
                      bp_api/quant/mvi_daily_v2.py 与测试中；达标后自动写入 bp_mvi_published，未达标只保留研究状态。
                    </li>
                    <li>
                      <strong className="font-medium text-foreground">隐含 ROE：</strong>{" "}
                      <M ml="<mfrac><mi>PB</mi><mi>PE</mi></mfrac>" label="PB 除以 PE" /> 仅在 PB
                      与 PE 同口径（例如同一报告期或同为 TTM）时成立；不同口径不计算。它不是增长率，也不是盈利预测。
                    </li>
                  </ul>
                </NoteCard>
                <NoteCard title="读法与边界">
                  <p className="mt-2 text-xs leading-6 text-muted-foreground">
                    分位只回答“当前在历史正样本中的位置”，不回答“下一步涨跌”。亏损会令 PE
                    为负或失真，因此正样本口径比全样本更可解释；PE、PB
                    口径不一致时，不要用 PB/PE 推断 ROE。
                  </p>
                  <div className="mt-4 rounded-xl border border-primary/15 bg-primary/[0.04] p-3 text-xs leading-6 text-muted-foreground">
                    <span className="font-medium text-foreground">看板对应：</span>
                    指数详情、行业热力、估值 × 点位与分位带均在估值工作台；本页交互为教学算例，不展示实时行情或预测。
                  </div>
                  <div className="mt-4">
                    <Cta href={VALUATION_META.href} label={VALUATION_META.cta} />
                  </div>
                </NoteCard>
              </div>
            </article>

            {/* 02 风险平价 */}
            <article id="风险平价" className="scroll-mt-24">
              <AliasAnchors ids={RISK_META.aliases} />
              <ArticleTitle
                index="02"
                title="风险平价"
                lead="先看风险贡献，再比较 6 种篮子优化方法、再平衡阈值与历史情景分解。"
              />
              <RiskParityDemo />
              <div className="mt-4 grid gap-4 lg:grid-cols-2">
                <NoteCard title="风险贡献与 6 种篮子方法">
                  <Formula
                    ml={RC_FORMULA_ML}
                    label="风险贡献份额公式：权重乘以协方差矩阵乘权重的第 i 项，再除以组合方差"
                    className="mt-3"
                  />
                  <p className="mt-3 text-xs leading-6 text-muted-foreground">
                    组合方差为 <M ml="<msup><mi>w</mi><mo>⊤</mo></msup><mi>Σ</mi><mi>w</mi>" label="w 转置乘 Sigma 乘 w" />
                    ，各资产 RC 份额相加为 1。ERC 让份额相等；后端先对协方差做对称化、收缩与
                    ridge 良态化，再加长仓、Σw = 1 与可选单资产上限约束；求解失败会明确报错。
                  </p>
                  <div className="mt-4 grid grid-cols-2 gap-2 sm:grid-cols-3">
                    {SIX_BASKET_METHODS.map((method) => (
                      <div
                        key={method.value}
                        className="rounded-xl border border-border/70 bg-background/60 px-3 py-2"
                      >
                        <div className="text-xs font-medium text-foreground">{method.label}</div>
                        <div className="mt-0.5 text-[11px] leading-relaxed text-muted-foreground">
                          {method.note}
                        </div>
                      </div>
                    ))}
                  </div>
                  <div className="mt-4 rounded-xl border border-primary/15 bg-primary/[0.04] p-3 text-xs leading-6 text-muted-foreground">
                    <span className="font-medium text-foreground">与四象限的区别：</span>
                    一篮子模式直接在给定资产池上求长仓权重，不划分象限。四象限组合按增长 × 通胀把资产划入
                    过热（<span className="text-warning">warning 琥珀</span>）/
                    滞胀（<span className="text-destructive">destructive 红</span>）/
                    复苏（<span className="text-success">success 绿</span>）/
                    衰退（<span className="text-weak">weak 灰</span>）四个象限，再选优化方法：
                    <ul className="mt-1.5 list-disc space-y-0.5 pl-4">
                      {QUADRANT_METHODS.map((method) => (
                        <li key={method.value}>{method.label}</li>
                      ))}
                    </ul>
                    <div className="mt-2 grid grid-cols-2 gap-1.5 sm:grid-cols-4">
                      {MACRO_QUADRANTS.map((q) => (
                        <div key={q.name} className="rounded-lg border border-border/70 bg-background/60 px-2 py-1.5">
                          <div className={`text-xs font-medium ${q.colorClass}`}>{q.name}</div>
                          <div className="mt-0.5 text-[11px] leading-snug">{q.desc}</div>
                        </div>
                      ))}
                    </div>
                    不要把这套四象限方法与上面 6 种篮子方法混成同一张表。
                  </div>
                </NoteCard>
                <NoteCard title="再平衡、示例参数与压力归因">
                  <Formula
                    ml={DRIFT_FORMULA_ML}
                    label="再平衡触发：最大权重偏离大于 5.00 个百分点"
                    className="mt-3"
                  />
                  <p className="mt-3 text-xs leading-6 text-muted-foreground">
                    默认 rebalance_band = 0.05，即 5.00 个百分点（5.00pp）；阈值按
                    |实际 − 目标| 的最大值，不是相对偏离，也不要把 5.00% 当相对百分比。触发后组合整体回到目标；
                    当日收益先结算，次日才使用新权重，无未来函数。
                  </p>
                  <p className="mt-2 text-xs leading-6 text-muted-foreground">
                    无风险利率 r_f = 0.015/年（1.50%，平台默认值，超管可在后台调整；本页仅作算例）；默认交易日 244，因此示例日利率 = 0.015 / 244。
                  </p>
                  <div className="mt-4 rounded-xl border border-border/70 bg-bg-subtle/50 p-3">
                    <div className="text-xs font-medium text-foreground">历史情景分解</div>
                    <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
                      固定窗口 + 实际最大回撤窗口；每个窗口拆为资产贡献、费用贡献与残差。
                    </p>
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {STRESS_SCENARIOS.map((scenario) => (
                        <span
                          key={scenario.label}
                          className="rounded-full border border-border bg-background px-2.5 py-1 text-[11px] text-muted-foreground"
                        >
                          {scenario.label}
                        </span>
                      ))}
                      <span className="rounded-full border border-border bg-background px-2.5 py-1 text-[11px] text-muted-foreground">
                        最大回撤窗口
                      </span>
                    </div>
                    <Formula
                      ml={ASSET_CONTRIB_FORMULA_ML}
                      label="资产贡献等于各日净值比例乘以权重乘以资产收益之和"
                      className="mt-2"
                    />
                    <p className="mt-2 text-[11px] leading-relaxed text-muted-foreground">
                      费用贡献 = −Σ (V_t−1 / V_0)(1 + gross_t) cost_t；残差 = 窗口收益 −
                      资产贡献合计 − 费用贡献。百分比均为百分点，费用为负。
                    </p>
                  </div>
                  <div className="mt-4">
                    <Cta href={RISK_META.href} label={RISK_META.cta} />
                  </div>
                </NoteCard>
              </div>
            </article>

            {/* 03 股指期货 */}
            <article id="股指期货" className="scroll-mt-24">
              <AliasAnchors ids={CFFEX_META.aliases} />
              <ArticleTitle
                index="03"
                title="股指期货"
                lead="S − F 基差、升贴水率、年化、展期与对冲，一张期限结构读完。"
              />
              <CffexDemo />
              <div className="mt-4 grid gap-4 lg:grid-cols-2">
                <NoteCard title="基差、年化与展期">
                  <Formula
                    ml={CFFEX_FORMULA_ML}
                    label="基差等于期货减现货；升贴水率等于期货除现货减一乘 100%；年化按 365 天；展期多头成本等于远月减近月除现货"
                    className="mt-3"
                  />
                  <ul className="mt-3 space-y-2 text-xs leading-6 text-muted-foreground">
                    <li>
                      <strong className="font-medium text-foreground">符号：</strong>
                      基差 = S − F（正为贴水、负为升水）；升贴水率 = (F/S − 1) × 100（正为升水、负为贴水）。
                    </li>
                    <li>
                      <strong className="font-medium text-foreground">年化：</strong>
                      年化升贴水 = 升贴水率 × 365 / 到期天数（ACT/365）；到期天数 ≤
                      0 或未知时不年化，也不外推。
                    </li>
                    <li>
                      <strong className="font-medium text-foreground">展期：</strong>
                      近月 → 远月，多头成本 =（F_远 − F_近）/ 现货 × 100%，正=成本，负=收益；空头取反。
                    </li>
                    <li>
                      覆盖 IF / IH / IC / IM 的当月、次月、当季、次季；实际缺失的合约不伪造。
                    </li>
                  </ul>
                </NoteCard>
                <NoteCard title="对冲基差">
                  <p className="mt-2 text-xs leading-6 text-muted-foreground">
                    持有现货并卖出期货套保，到期净价约为 F0 − B_T，其中 B_T 为到期基差。
                    基差从 B0 变到 B_T 的差 B_T − B0 是基差风险；正基差对空头套保更有利，
                    对多头套保是成本（忽略费用、保证金与展期）。
                  </p>
                  <p className="mt-3 text-xs leading-6 text-muted-foreground">
                    展期成本按现货归一，便于与升贴水率同屏比较；实际换月还受流动性与保证金影响。
                    看板中的分位只描述历史位置，不构成方向判断。
                  </p>
                  <div className="mt-4 rounded-xl border border-primary/15 bg-primary/[0.04] p-3 text-xs leading-6 text-muted-foreground">
                    <span className="font-medium text-foreground">看板对应：</span>
                    四合约矩阵、年化升贴水、展期价差与历史分位均在股指期货看板。
                  </div>
                  <div className="mt-4">
                    <Cta href={CFFEX_META.href} label={CFFEX_META.cta} />
                  </div>
                </NoteCard>
              </div>
            </article>

            {/* 04 加密货币 */}
            <article id="加密货币" className="scroll-mt-24">
              <AliasAnchors ids={CRYPTO_META.aliases} />
              <ArticleTitle
                index="04"
                title="加密货币"
                lead="BTC/ETH 的 USD-M USDT 口径：UTC 对齐、全市场 OI、大户多空比与因子前瞻 IC/ICIR 的检验边界。"
              />
              <CryptoDemo />
              <div className="mt-4 grid gap-4 lg:grid-cols-2">
                <NoteCard title="口径：BTC/ETH 与同一 UTC 完整观测">
                  <ul className="mt-2 space-y-2 text-xs leading-6 text-muted-foreground">
                    <li>
                      <strong className="font-medium text-foreground">范围：</strong>
                      只覆盖 BTC、ETH 两币的 USD-M USDT 合约；总持仓 OI
                      仅在同一 UTC 时点两边都完整时相加，缺任一边不出总数（不补零、不前向填充），也不混入币本位或其他币种。
                    </li>
                    <li>
                      <strong className="font-medium text-foreground">大户多空账户数比：</strong>
                      按大户账户数量统计多/空，不等于持仓规模。
                    </li>
                    <li>
                      <strong className="font-medium text-foreground">大户多空持仓量比：</strong>
                      按大户持仓规模统计多/空，不等于账户数量。
                    </li>
                    <li>
                      <strong className="font-medium text-foreground">主动买卖量比：</strong>
                      taker buy/sell volume，反映成交主动方向，不等同于持仓或账户数。三类指标可背离，不能合并成一个“聪明钱”结论。
                    </li>
                  </ul>
                </NoteCard>
                <NoteCard title="Spearman IC / ICIR 与限制">
                  <Formula
                    ml={IC_FORMULA_ML}
                    label="非重叠样本的 Spearman IC 与半年度块 ICIR 公式"
                    className="mt-3"
                  />
                  <p className="mt-3 text-xs leading-6 text-muted-foreground">
                    因子：大户多空账户比（top_account_ratio）、大户多空持仓比（top_position_ratio）、OI 日变化率（oi_change_1d）、
                    资金费率（funding_rate）。前瞻收益 = close(t+h)/close(t) − 1，h ∈ {"{3,7,14,30}"} UTC 自然日；
                    <strong className="font-medium text-foreground">非重叠样本</strong>（相邻样本间隔 ≥ h，窗口 730 天、至少 8 个样本）；
                    ICIR = 按标签成熟日所在半年度分块（每块 ≥ 4 个样本、≥ 2 块）的块 IC 均值 / 标准差（ddof=1）。
                    t 统计量针对 Rank IC（df = n − 2，双侧 p 值）。
                  </p>
                  <div className="mt-3 rounded-xl border border-warning/25 bg-warning/[0.06] p-3 text-xs leading-6 text-muted-foreground">
                    <span className="font-medium text-warning">发布边界与重叠标签：</span>
                    公开页只读已审批视图 bp_crypto_ic_published（is_published=true 且标签成熟 label_matured_at ≤ 当日），
                    未发布时只展示研究状态；不把重叠标签计为独立样本，也不用重叠窗口的 IC 显著性做推断。
                    IC/ICIR 是历史描述，不构成样本外承诺或收益预测。
                  </div>
                  <div className="mt-4">
                    <Cta href={CRYPTO_META.href} label={CRYPTO_META.cta} />
                  </div>
                </NoteCard>
              </div>
            </article>

            {/* 05 场外衍生品定价 */}
            <article id="场外衍生品定价" className="scroll-mt-24">
              <AliasAnchors ids={OTC_META.aliases} />
              <ArticleTitle
                index="05"
                title="场外衍生品定价"
                lead="四种结构、三种已实现引擎与两套时钟；把方法边界直接写进界面。"
              />
              <OtcDemo />
              <div className="mt-4 grid gap-4 lg:grid-cols-2">
                <NoteCard title="产品、引擎与观察时钟">
                  <div className="mt-3 space-y-2">
                    {OTC_ENGINES.map((engine) => (
                      <div
                        key={engine.id}
                        className="rounded-xl border border-border/70 bg-background/60 px-3 py-2"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-xs font-medium text-foreground">{engine.label}</span>
                          <span className="text-[11px] text-primary">{engine.products}</span>
                        </div>
                        <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
                          {engine.note}
                        </p>
                      </div>
                    ))}
                  </div>
                  <ul className="mt-4 space-y-2 text-xs leading-6 text-muted-foreground">
                    <li>
                      <strong className="font-medium text-foreground">计息时钟：</strong>
                      票息/应计默认 ACT/365；折现与路径默认 BUS/252；路径按 A 股交易日历的 business day 步进。
                    </li>
                    <li>
                      <strong className="font-medium text-foreground">观察时钟：</strong>
                      默认按月观察并跳过锁定期；显式观察日按 following 顺延、去重、排序并补入到期日。历史触碰只核验到历史截止日。
                    </li>
                    <li>
                      <strong className="font-medium text-foreground">估值日：</strong>
                      收盘未确认时，历史截止到前一交易日；确认或显式 valuation_close_known=True 才使用当日。缺少历史交易日会明确报错，不能当休市。
                    </li>
                  </ul>
                </NoteCard>
                <NoteCard title="引擎边界与禁止项">
                  <Formula
                    ml={OTC_PAYOFF_FORMULA_ML}
                    label="气囊支付等于参与率乘到期价减行权价，除以初始价，再乘名义"
                    className="mt-3"
                  />
                  <p className="mt-2 text-[11px] leading-relaxed text-muted-foreground">
                    按分支使用 call / reset / knock-in 参与率；未敲入且 S_T &lt; K 支付 0。该式仅为算例分支说明。
                  </p>
                  <ul className="mt-3 space-y-2 text-xs leading-6 text-muted-foreground">
                    <li>
                      <strong className="font-medium text-foreground">PDE：</strong>
                      尚未实现，显式报错，不静默降级为 Monte Carlo。
                    </li>
                    <li>
                      <strong className="font-medium text-foreground">analytic / quad：</strong>
                      仅支持障碍与气囊；analytic 连续观察，quad 为日度离散网格近似；均使用固定返还，不支持年化累计返还（annualized）。雪球/凤凰只能用 MC。
                    </li>
                    <li>
                      <strong className="font-medium text-foreground">Greeks：</strong>
                      MC bump-and-reprice + 公共随机数；Delta/Gamma/Vega/Rho 用中心差分，Theta 用向前一个交易日的单边差分（O(h)）；结果含模拟误差。
                    </li>
                    <li>
                      <strong className="font-medium text-foreground">生命周期：</strong>
                      已敲出锁定票息/返还现值；到期按已实现路径与到期结算；图表与盈亏只到估值日，不绘制未来均值路径。无行情覆盖时不能核验历史触碰，只按入参并提示。
                    </li>
                  </ul>
                  <div className="mt-4">
                    <Cta href={OTC_META.href} label={OTC_META.cta} />
                  </div>
                </NoteCard>
              </div>
            </article>
          </div>
        </div>

        <footer className="mt-14 border-t border-border pt-5 text-xs leading-relaxed text-muted-foreground">
          研究免责声明：本页用于研究与教育，公式与算例基于公开模型口径，不构成投资建议、收益承诺或要约。
          历史分位、基差、因子检验与定价结果都可能滞后、出错或依赖假设；请独立判断并自行承担风险。
        </footer>
      </div>
    </div>
  );
}
