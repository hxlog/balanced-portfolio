/**
 * /methodology 五篇方法说明的共享元数据与纯计算。
 *
 * 仅含研究与教育口径：不读取实时数据、不发起请求、不做收益预测。
 */

export interface MethodArticleMeta {
  readonly id: string;
  readonly label: string;
  readonly aliases: readonly string[];
  readonly href: string;
  readonly cta: string;
}

export const METHOD_ARTICLES = [
  {
    id: "指数估值",
    label: "指数估值",
    aliases: ["指数估值与-pepb", "指数估值与-pe-pb", "指数估值与pepb", "指数估值-pe-pb", "估值"],
    href: "/index-valuation",
    cta: "打开指数估值工作台",
  },
  {
    id: "风险平价",
    label: "风险平价",
    aliases: ["四象限与风险平价", "六算法与回测口径", "组合优化与回测", "四象限", "风险平价与四象限"],
    href: "/dashboard",
    cta: "打开组合回测",
  },
  {
    id: "股指期货",
    label: "股指期货",
    aliases: ["股指期货升贴水分析", "股指期货升贴水", "期指升贴水", "cffex"],
    href: "/cffex",
    cta: "进入股指期货看板",
  },
  {
    id: "加密货币",
    label: "加密货币",
    aliases: ["加密", "加密合约", "加密合约监控", "btc-eth-两币合计", "crypto"],
    href: "/crypto",
    cta: "查看加密看板",
  },
  {
    id: "场外衍生品定价",
    label: "场外衍生品定价",
    aliases: ["场外结构化产品定价", "场外衍生品", "场外定价", "otc"],
    href: "/otc-derivatives-pricing",
    cta: "打开定价页",
  },
] as const satisfies readonly MethodArticleMeta[];

export const SIX_BASKET_METHODS = [
  { value: "risk_parity", label: "风险平价", note: "等风险贡献 ERC" },
  { value: "max_sharpe", label: "最大夏普", note: "最大化历史夏普" },
  { value: "max_sortino", label: "最大 Sortino", note: "只惩罚下行波动" },
  { value: "min_variance", label: "最小方差", note: "最小化组合方差" },
  { value: "equal_weight", label: "等权", note: "朴素参照" },
  { value: "risk_budget", label: "风险预算", note: "自定义风险预算，默认等预算" },
] as const;

export const QUADRANT_METHODS = [
  { value: "quadrant_inner_sharpe_outer_rp", label: "象限内最大夏普 × 象限间风险平价（默认）" },
  { value: "all_risk_parity", label: "全体等风险贡献" },
  { value: "all_max_sharpe", label: "全体最大夏普 / 索提诺" },
  { value: "sharpe_sq_risk_budget", label: "风险预算 ∝ 单资产夏普² / 索提诺²" },
] as const;

export const STRESS_SCENARIOS = [
  { label: "2015年股灾", start: "2015-06-12", end: "2015-08-26" },
  { label: "2020年疫情冲击", start: "2020-01-23", end: "2020-03-23" },
  { label: "2022年下跌", start: "2022-01-04", end: "2022-04-26" },
  { label: "2024年1月回撤", start: "2024-01-02", end: "2024-02-05" },
] as const;

export const OTC_ENGINES = [
  { id: "mc", label: "Monte Carlo", products: "雪球 / 凤凰 / 气囊 / 障碍", note: "支持路径依赖、离散观察、年化返还与历史触碰；结果含模拟误差。" },
  { id: "analytic", label: "闭式解", products: "障碍 / 气囊", note: "连续观察、固定返还；不支持年化累计返还；雪球/凤凰不可用。" },
  { id: "quad", label: "数值积分", products: "障碍 / 气囊", note: "日度离散网格近似、固定返还；不支持年化累计返还；雪球/凤凰不可用。" },
  { id: "pde", label: "PDE", products: "未实现", note: "显式报错，不静默降级为 Monte Carlo。" },
] as const;

export const BTC_ETH_UNIVERSE = {
  assets: ["BTC", "ETH"] as const,
  market: "USD-M USDT",
} as const;

export const DEFAULT_TRADING_DAYS = 244;
/** 默认偏离阈值 0.05 = 5.00 个百分点（pp），不是相对偏离 5.00%。 */
export const DEFAULT_REBALANCE_BAND = 0.05;
/** 吸收二进制浮点舍入，避免 0.55 - 0.50 被误判为超过 0.05。 */
const REBALANCE_BAND_EPSILON = 1e-12;
/** 仅作示例的无风险利率：0.015/年（1.5%），不是当前市场利率。 */
export const EXAMPLE_ANNUAL_RISK_FREE = 0.015;

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function isPositiveNumber(value: unknown): value is number {
  return isFiniteNumber(value) && value > 0;
}

function isFiniteNonNegative(value: unknown): value is number {
  return isFiniteNumber(value) && value >= 0;
}

function validPercentile(value: number | null | undefined): number | null {
  return isFiniteNumber(value) && value >= 0 && value <= 100 ? value : null;
}

/* -------------------------------------------------------------------------- */
/* 指数估值                                                                     */
/* -------------------------------------------------------------------------- */

export interface PercentileResult {
  readonly n: number;
  readonly count: number;
  readonly percentile: number;
}

/**
 * midrank 经验分位 —— 与后端 bp_api/quant/valuation.py::percentile 同口径：
 * 剔除 None/NaN 后的全部有效观测参与计算（不额外过滤非正数；估值采集端写入的 PE/PB 本身只含正值）；
 * 分位 = 100 × (#{x_i < current} + 0.5·#{x_i = current}) / N，并列值取平均秩。
 * `count` 为 ≤ 当前值的个数（展示用）。当前值非有限或没有有效样本时返回 null（显示“—”）。
 * 生产看板另设最小样本门槛（1y≥40，其余≥120），本页为 12 点教学算例，不施加门槛。
 * （函数名保留历史拼写以兼容引用。）
 */
export function positiveEmpiricalPercentile(
  values: readonly (number | null | undefined)[],
  current: number,
): PercentileResult | null {
  if (typeof current !== "number" || !Number.isFinite(current)) return null;
  const sample = values.filter(
    (value): value is number => typeof value === "number" && Number.isFinite(value),
  );
  if (sample.length === 0) return null;
  const below = sample.filter((value) => value < current).length;
  const equal = sample.filter((value) => value === current).length;
  return {
    n: sample.length,
    count: below + equal,
    percentile: ((below + 0.5 * equal) / sample.length) * 100,
  };
}

export interface IndustryPercentileInput {
  readonly industry: string | null | undefined;
  readonly pePct: number | null | undefined;
  readonly pbPct: number | null | undefined;
}

export interface IndustryHeatRow {
  readonly industry: string;
  readonly n: number;
  readonly pePct: number;
  readonly pbPct: number;
  readonly score: number;
}

/**
 * 行业热力等权：只纳入 PE、PB 两项分位都有效的指数；行业内每个指数等权。
 * score =（PE 均值分位 + PB 均值分位）/ 2。
 */
export function industryHeatEqualWeight(
  rows: readonly IndustryPercentileInput[],
): IndustryHeatRow[] {
  const groups = new Map<string, { n: number; pe: number; pb: number }>();
  for (const row of rows) {
    const industry = row.industry?.trim();
    if (!industry) continue;
    const pe = validPercentile(row.pePct);
    const pb = validPercentile(row.pbPct);
    if (pe == null || pb == null) continue;
    const group = groups.get(industry) ?? { n: 0, pe: 0, pb: 0 };
    group.n += 1;
    group.pe += pe;
    group.pb += pb;
    groups.set(industry, group);
  }
  return [...groups]
    .map(([industry, group]) => ({
      industry,
      n: group.n,
      pePct: group.pe / group.n,
      pbPct: group.pb / group.n,
      score: (group.pe + group.pb) / (2 * group.n),
    }))
    .sort(
      (a, b) =>
        b.score - a.score || a.industry.localeCompare(b.industry, "zh-CN"),
    );
}

/**
 * 隐含 ROE = PB / PE，仅当 PB 与 PE 同口径时成立；不是增长率或预测。
 */
export function impliedRoe(
  pb: number | null | undefined,
  pe: number | null | undefined,
  sameBasis: boolean,
): number | null {
  if (!sameBasis || !isPositiveNumber(pb) || !isPositiveNumber(pe)) return null;
  return pb / pe;
}

/* -------------------------------------------------------------------------- */
/* 风险平价 / 再平衡 / 压力归因                                                  */
/* -------------------------------------------------------------------------- */

export function twoAssetErcWeights(
  sigmaA: number,
  sigmaB: number,
): [number, number] | null {
  if (!isPositiveNumber(sigmaA) || !isPositiveNumber(sigmaB)) return null;
  const invA = 1 / sigmaA;
  const invB = 1 / sigmaB;
  const total = invA + invB;
  return [invA / total, invB / total];
}

/**
 * 两资产风险贡献份额：RC_i / (wᵀΣw)，两项相加为 1。
 * correlation 仅影响组合波动与 RC 份额，不改变两资产 ERC 权重的逆波动率解。
 */
export function riskContributionShares2(
  weightA: number,
  sigmaA: number,
  sigmaB: number,
  correlation: number,
): [number, number] | null {
  if (
    !isFiniteNumber(weightA) ||
    weightA < 0 ||
    weightA > 1 ||
    !isPositiveNumber(sigmaA) ||
    !isPositiveNumber(sigmaB) ||
    !isFiniteNumber(correlation) ||
    correlation <= -1 ||
    correlation >= 1
  ) {
    return null;
  }
  const weightB = 1 - weightA;
  const covariance = correlation * sigmaA * sigmaB;
  const rcA = weightA * (weightA * sigmaA * sigmaA + weightB * covariance);
  const rcB = weightB * (weightB * sigmaB * sigmaB + weightA * covariance);
  const totalVariance = rcA + rcB;
  if (!Number.isFinite(totalVariance) || totalVariance <= 1e-18) return null;
  return [rcA / totalVariance, rcB / totalVariance];
}

export function maxWeightDrift(
  current: readonly number[],
  target: readonly number[],
): number | null {
  if (current.length === 0 || current.length !== target.length) return null;
  let maxDrift = 0;
  for (let index = 0; index < current.length; index += 1) {
    const a = current[index];
    const b = target[index];
    if (!isFiniteNumber(a) || !isFiniteNumber(b)) return null;
    maxDrift = Math.max(maxDrift, Math.abs(a - b));
  }
  return maxDrift;
}

export function rebalanceTriggered(
  current: readonly number[],
  target: readonly number[],
  band: number = DEFAULT_REBALANCE_BAND,
): boolean {
  if (!isFiniteNumber(band)) return false;
  const drift = maxWeightDrift(current, target);
  return drift != null && drift > band + REBALANCE_BAND_EPSILON;
}

/* -------------------------------------------------------------------------- */
/* 股指期货                                                                     */
/* -------------------------------------------------------------------------- */

/** 基差 = 现货指数 − 期货价格（S − F；与 bp_api/cffex.py 同口径）。正=贴水，负=升水。 */
export function computeBasis(
  spotClose: number | null | undefined,
  futuresClose: number | null | undefined,
): number | null {
  if (!isPositiveNumber(spotClose) || !isPositiveNumber(futuresClose)) return null;
  return spotClose - futuresClose;
}

export function computePremiumPct(
  futuresClose: number | null | undefined,
  spotClose: number | null | undefined,
): number | null {
  if (!isPositiveNumber(futuresClose) || !isPositiveNumber(spotClose)) return null;
  return (futuresClose / spotClose - 1) * 100;
}

export function computeAnnualizedPct(
  premiumPct: number | null | undefined,
  daysToExpiry: number | null | undefined,
): number | null {
  if (!isFiniteNumber(premiumPct) || !isFiniteNumber(daysToExpiry) || daysToExpiry <= 0) {
    return null;
  }
  return (premiumPct * 365) / daysToExpiry;
}

export interface RollCostCalc {
  readonly longCostPoints: number | null;
  readonly longCostPct: number | null;
  readonly shortCostPoints: number | null;
  readonly shortCostPct: number | null;
}

/** 近月 → 远月：多头成本 = (远 − 近) / 现货；空头取反；正=成本，负=收益。 */
export function computeRollCost(
  nearClose: number | null | undefined,
  farClose: number | null | undefined,
  spotClose?: number | null,
): RollCostCalc {
  if (!isPositiveNumber(nearClose) || !isPositiveNumber(farClose)) {
    return {
      longCostPoints: null,
      longCostPct: null,
      shortCostPoints: null,
      shortCostPct: null,
    };
  }
  const delta = farClose - nearClose;
  const longCostPoints = delta;
  const shortCostPoints = -delta;
  if (!isPositiveNumber(spotClose)) {
    return { longCostPoints, longCostPct: null, shortCostPoints, shortCostPct: null };
  }
  const longCostPct = (delta / spotClose) * 100;
  return {
    longCostPoints,
    longCostPct,
    shortCostPoints,
    shortCostPct: -longCostPct,
  };
}

/* -------------------------------------------------------------------------- */
/* 加密货币                                                                     */
/* -------------------------------------------------------------------------- */

export type OiSeriesByUtc = Readonly<Record<string, number | null | undefined>>;

export interface TotalOiPoint {
  readonly utc: string;
  readonly btcOi: number;
  readonly ethOi: number;
  readonly totalOi: number;
}

/**
 * 同一 UTC 时点、BTC 与 ETH 两腿都完整时才相加；缺任一边不出总数。
 * 不做前向填充、不补零、不混用不同 UTC 时间戳。
 */
export function sameUtcCompleteTotalOi(
  btc: OiSeriesByUtc,
  eth: OiSeriesByUtc,
): TotalOiPoint[] {
  const keys = Object.keys(btc)
    .filter((key) => Object.prototype.hasOwnProperty.call(eth, key))
    .sort();
  const output: TotalOiPoint[] = [];
  for (const utc of keys) {
    const btcOi = btc[utc];
    const ethOi = eth[utc];
    if (isFiniteNonNegative(btcOi) && isFiniteNonNegative(ethOi)) {
      output.push({ utc, btcOi, ethOi, totalOi: btcOi + ethOi });
    }
  }
  return output;
}

/** 平均秩：并列值取平均名次，用于 Spearman。 */
export function averageRanks(values: readonly number[]): number[] {
  const indexed = values
    .map((value, index) => ({ value, index }))
    .sort((a, b) => a.value - b.value || a.index - b.index);
  const ranks = new Array<number>(values.length).fill(0);
  for (let i = 0; i < indexed.length; ) {
    let j = i + 1;
    while (j < indexed.length && indexed[j]?.value === indexed[i]?.value) j += 1;
    const rank = (i + 1 + j) / 2;
    for (let k = i; k < j; k += 1) {
      const item = indexed[k];
      if (item) ranks[item.index] = rank;
    }
    i = j;
  }
  return ranks;
}

/** Spearman 秩相关：先平均秩，再对秩求 Pearson；成对剔除缺失，样本不足返回 null。 */
export function spearmanRankCorrelation(
  xs: readonly number[],
  ys: readonly number[],
): number | null {
  if (xs.length !== ys.length) return null;
  const pairs: Array<[number, number]> = [];
  for (let index = 0; index < xs.length; index += 1) {
    const x = xs[index];
    const y = ys[index];
    if (isFiniteNumber(x) && isFiniteNumber(y)) pairs.push([x, y]);
  }
  if (pairs.length < 2) return null;
  const rankX = averageRanks(pairs.map(([x]) => x));
  const rankY = averageRanks(pairs.map(([, y]) => y));
  let n = 0;
  let sumX = 0;
  let sumY = 0;
  let sumXX = 0;
  let sumYY = 0;
  let sumXY = 0;
  for (let index = 0; index < rankX.length; index += 1) {
    const x = rankX[index];
    const y = rankY[index];
    if (x == null || y == null) continue;
    n += 1;
    sumX += x;
    sumY += y;
    sumXX += x * x;
    sumYY += y * y;
    sumXY += x * y;
  }
  if (n < 2) return null;
  const denominator = Math.sqrt(
    Math.max(0, (n * sumXX - sumX * sumX) * (n * sumYY - sumY * sumY)),
  );
  if (denominator <= 1e-12) return null;
  const correlation = (n * sumXY - sumX * sumY) / denominator;
  return Math.max(-1, Math.min(1, correlation));
}

/* -------------------------------------------------------------------------- */
/* 场外衍生品（气囊到期支付算例）                                                 */
/* -------------------------------------------------------------------------- */

export interface AirbagPayoffInput {
  readonly terminal: number;
  readonly s0: number;
  readonly strike: number;
  readonly callParti: number;
  readonly resetCallParti: number;
  readonly knockinParti: number;
  readonly notional: number;
  readonly touched: boolean;
  readonly discount?: number;
}

/**
 * 与 bp_api/quant/otc/engine.py::airbag_payoff 一致的分支：
 * - 未敲入且 S_T ≥ K：call_parti × (S_T − K)
 * - 曾敲入且 S_T ≥ K：reset_call_parti × (S_T − K)
 * - 曾敲入且 S_T < K：knockin_parti × (S_T − K)
 * - 未敲入且 S_T < K：0
 * 再除以 S0 × 名义 × 折现。
 */
export function airbagPayoff(input: AirbagPayoffInput): number | null {
  const {
    terminal,
    s0,
    strike,
    callParti,
    resetCallParti,
    knockinParti,
    notional,
    touched,
  } = input;
  const discount = input.discount ?? 1;
  if (
    !isFiniteNumber(terminal) ||
    !isFiniteNumber(strike) ||
    !isPositiveNumber(s0) ||
    !isFiniteNonNegative(notional) ||
    !isFiniteNumber(discount) ||
    !isFiniteNumber(callParti) ||
    !isFiniteNumber(resetCallParti) ||
    !isFiniteNumber(knockinParti)
  ) {
    return null;
  }
  const up = terminal >= strike;
  let raw = 0;
  if (touched && up) raw = resetCallParti * (terminal - strike);
  else if (touched) raw = knockinParti * (terminal - strike);
  else if (up) raw = callParti * (terminal - strike);
  return (raw / s0) * notional * discount;
}
