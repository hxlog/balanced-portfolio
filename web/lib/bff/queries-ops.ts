import { desc, eq, gte, isNull, sql } from "drizzle-orm";
import { db } from "@/lib/db";
import {
  bpCffexPremiumDaily,
  bpCryptoFactorIcDaily,
  bpCryptoOiDaily,
  bpDataAuditDaily,
  bpDataFreshness,
  bpEtlQualityIssue,
  bpEtlSourceHealth,
  bpIndexMaster,
  bpIndexQuoteHealth,
  bpMarketValuationIndex,
  bpMviDaily,
} from "@/lib/db/schema";

function num(v: unknown): number | null {
  if (v === null || v === undefined || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function isoDate(v: unknown): string | null {
  if (!v) return null;
  if (v instanceof Date) return v.toISOString().slice(0, 10);
  return String(v).slice(0, 10);
}

export async function queryDataHealthSummary() {
  const cutoff7d = new Date(Date.now() - 7 * 86400_000)
    .toISOString()
    .slice(0, 10);

  const [freshnessRows, indexHealthRes, sourceHealthRes, issueRes, latestAuditDateRes] =
    await Promise.all([
      db.select().from(bpDataFreshness).orderBy(bpDataFreshness.dataset),
      db.execute<{ status: string; cnt: number }>(sql`
        SELECT status, count(*)::int AS cnt
        FROM ${bpIndexQuoteHealth}
        GROUP BY status
      `),
      db
        .select({
          dataset: bpEtlSourceHealth.dataset,
          source: bpEtlSourceHealth.source,
          attempts: sql<number>`sum(${bpEtlSourceHealth.attempts})::int`,
          ok: sql<number>`sum(${bpEtlSourceHealth.ok})::int`,
          failed: sql<number>`sum(${bpEtlSourceHealth.failed})::int`,
          banned: sql<number>`sum(${bpEtlSourceHealth.bannedCount})::int`,
        })
        .from(bpEtlSourceHealth)
        .where(gte(bpEtlSourceHealth.statDate, cutoff7d))
        .groupBy(bpEtlSourceHealth.dataset, bpEtlSourceHealth.source)
        .orderBy(bpEtlSourceHealth.dataset, bpEtlSourceHealth.source)
        .limit(40),
      db
        .select({
          dataset: bpEtlQualityIssue.dataset,
          kind: bpEtlQualityIssue.kind,
          severity: bpEtlQualityIssue.severity,
          count: sql<number>`count(*)::int`,
        })
        .from(bpEtlQualityIssue)
        .where(isNull(bpEtlQualityIssue.resolvedAt))
        .groupBy(
          bpEtlQualityIssue.dataset,
          bpEtlQualityIssue.kind,
          bpEtlQualityIssue.severity,
        )
        .limit(30),
      db
        .select({ maxDate: sql<string | null>`max(${bpDataAuditDaily.statDate})` })
        .from(bpDataAuditDaily),
    ]);

  const latestAuditDate = latestAuditDateRes[0]?.maxDate ?? null;
  const auditChecks = latestAuditDate
    ? await db
        .select({
          dataset: bpDataAuditDaily.dataset,
          metric: bpDataAuditDaily.metric,
          value: bpDataAuditDaily.value,
          threshold: bpDataAuditDaily.threshold,
          status: bpDataAuditDaily.status,
        })
        .from(bpDataAuditDaily)
        .where(eq(bpDataAuditDaily.statDate, latestAuditDate))
        .orderBy(bpDataAuditDaily.dataset, bpDataAuditDaily.metric)
        .limit(50)
    : [];

  const indexHealthCounts: Record<string, number> = {};
  for (const row of indexHealthRes.rows ?? []) {
    indexHealthCounts[row.status] = Number(row.cnt || 0);
  }

  return {
    sanitized: true,
    generated_at: new Date().toISOString(),
    freshness: freshnessRows.map((f) => ({
      dataset: f.dataset,
      label: f.label,
      as_of: isoDate(f.asOf),
      expected_date: isoDate(f.expectedDate),
      status: f.status,
      note: f.note,
      updated_at: f.updatedAt.toISOString(),
    })),
    index_quote_health: indexHealthCounts,
    source_health_7d: sourceHealthRes.map((s) => ({
      dataset: s.dataset,
      source: s.source,
      attempts: Number(s.attempts || 0),
      ok: Number(s.ok || 0),
      failed: Number(s.failed || 0),
      banned_count: Number(s.banned || 0),
      success_rate:
        s.attempts > 0 ? Number(((s.ok / s.attempts) * 100).toFixed(2)) : null,
    })),
    unresolved_issues: issueRes.map((i) => ({
      dataset: i.dataset,
      kind: i.kind,
      severity: i.severity,
      count: Number(i.count || 0),
    })),
    daily_audit: {
      stat_date: isoDate(latestAuditDate),
      checks: auditChecks.map((c) => ({
        dataset: c.dataset,
        metric: c.metric,
        value: num(c.value),
        threshold: num(c.threshold),
        status: c.status,
      })),
    },
  };
}

export async function queryDataDictionary() {
  const countsRes = await db.execute<{
    stocks: number;
    indices_active: number;
    etfs: number;
    funds: number;
    calendar_max: string | null;
  }>(sql`
    SELECT
      (SELECT count(*)::int FROM bp_stock_master WHERE is_delisted = FALSE) AS stocks,
      (SELECT count(*)::int FROM bp_index_master WHERE is_active = TRUE) AS indices_active,
      (SELECT count(*)::int FROM bp_etf_master) AS etfs,
      (SELECT count(*)::int FROM bp_fund_master) AS funds,
      (SELECT max(cal_date)::text FROM bp_trading_calendar WHERE market = 'CN') AS calendar_max
  `);
  const counts = countsRes.rows?.[0] ?? {
    stocks: 0,
    indices_active: 0,
    etfs: 0,
    funds: 0,
    calendar_max: "2027-12-31",
  };

  return {
    updated_at: new Date().toISOString(),
    counts,
    domains: [
      {
        id: "a_shares",
        name: "A 股个股日线与基础主数据",
        coverage: `${counts.stocks} 只在市 A 股`,
        schedule: "每个交易日收盘后增量同步（16:30 CST）",
        sources: "腾讯财经 / 东方财富 / 新浪财经（多源交叉验证，零 akshare）",
        adjust_modes: ["bfq（不复权）", "qfq（前复权）", "hfq（后复权，回测/风险专用）"],
        fields: [
          { name: "stock_code", type: "TEXT", unit: "6位代码", desc: "A股证券代码（如 600519）" },
          { name: "open/high/low/close", type: "NUMERIC", unit: "CNY", desc: "日线 OHLC 价格" },
          { name: "volume / amount", type: "BIGINT / NUMERIC", unit: "股 / 元", desc: "成交量与成交额" },
          { name: "pct_change", type: "NUMERIC", unit: "%", desc: "日涨跌幅" },
        ],
      },
      {
        id: "indices_valuation",
        name: "A 股/全球指数点位与估值分位",
        coverage: `${counts.indices_active} 只活跃跟踪指数（含双代码映射表）`,
        schedule: "每个交易日 17:30–19:00 CST 更新日频估值与日频 MVI",
        sources: "中证指数公司 / 国证指数 / 东方财富 / 新浪 / 平安证券",
        adjust_modes: ["bfq（指数点位原币口径）"],
        fields: [
          { name: "pe_ttm / pb", type: "NUMERIC", unit: "倍", desc: "滚动市盈率与市净率" },
          { name: "dividend_yield_ttm", type: "NUMERIC", unit: "%", desc: "近12个月股息率" },
          { name: "roe_ttm / erp", type: "NUMERIC", unit: "%", desc: "净资产收益率与股权风险溢价（1/PE - 10Y国债）" },
          { name: "mvi / valuation_score / risk_score", type: "NUMERIC(0-100)", unit: "分", desc: "日频市场估值指数（0=极度低估/左，100=极度高估/右）" },
        ],
      },
      {
        id: "mutual_funds",
        name: "公募基金与场内 ETF",
        coverage: `${counts.funds} 只公募基金 / ${counts.etfs} 只 ETF`,
        schedule: "每个交易日净值公布后增量拉取（20:00 CST）",
        sources: "东方财富天天基金接口 / 深交所 / 上交所",
        adjust_modes: ["unit_nav（单位净值）", "acc_nav（累计净值）", "hfq（ETF后复权）"],
        fields: [
          { name: "nav / acc_nav", type: "NUMERIC", unit: "CNY", desc: "单位净值与累计净值" },
          { name: "fund_scale / manager / benchmark", type: "NUMERIC / TEXT", unit: "元", desc: "最新基金规模、基金经理与业绩比较基准" },
          { name: "tracking_error_1y / info_ratio_1y", type: "NUMERIC", unit: "% / 无量纲", desc: "相对标准基准源的近1年跟踪误差与信息比率" },
        ],
      },
      {
        id: "cffex",
        name: "中金所股指期货（IF / IH / IC / IM）",
        coverage: "4 品种全合约日线及当月/次月/当季/下季年化基差",
        schedule: "每个交易日 16:00 CST",
        sources: "中国金融期货交易所官网直连",
        adjust_modes: ["bfq"],
        fields: [
          { name: "basis", type: "NUMERIC", unit: "点", desc: "期货价格 - 现货指数价格" },
          { name: "ann_premium_rate / composite_rate", type: "NUMERIC", unit: "%", desc: "年化基差率与复合年化贴水/升水率" },
        ],
      },
      {
        id: "crypto",
        name: "Binance 永续合约持仓、大户多空比与前瞻 IC",
        coverage: "全市场总 OI、BTC/ETH 大户多空账户/持仓比、3D/7D/14D/30D IC",
        schedule: "5 分钟快照 + 每日汇总与 IC/ICIR 重算",
        sources: "Binance FAPI（经海外中继代理）+ 宏观 DXY/黄金/美股",
        adjust_modes: ["USDT 本位名义价值"],
        fields: [
          { name: "oi_notional_usd", type: "DOUBLE", unit: "USD", desc: "未平仓合约名义总价值" },
          { name: "top_account_ratio / top_position_ratio", type: "DOUBLE", unit: "比率", desc: "Binance 头部大户多空账户比与持仓量比" },
          { name: "rank_ic / icir", type: "DOUBLE", unit: "相关系数", desc: "因子对未来 N 日收益的因果 Spearman Rank IC 与 ICIR" },
        ],
      },
      {
        id: "otc_calendar",
        name: "场外衍生品参数与官方交易日历",
        coverage: `A 股交易日历覆盖至 ${counts.calendar_max ?? "2027-12-31"}`,
        schedule: "国务院办公厅年度放假安排同步更新",
        sources: "国务院办公厅〔2026〕10号 + 深交所日历",
        adjust_modes: ["BUS252（折现与路径步长）", "ACT365（票息计息基准）"],
        fields: [
          { name: "is_trading", type: "BOOLEAN", unit: "布尔", desc: "A 股市场是否开市交易" },
          { name: "confidence", type: "TEXT", unit: "official/estimated", desc: "官方公告确认口径标记" },
        ],
      },
    ],
  };
}

export async function queryHomePulse() {
  const [mviDailyRows, mviLegacyRows, cffexDateRes, btcOiRows, btcIcRows] =
    await Promise.all([
      db.select().from(bpMviDaily).orderBy(desc(bpMviDaily.tradeDate)).limit(1),
      db
        .select()
        .from(bpMarketValuationIndex)
        .orderBy(desc(bpMarketValuationIndex.asOf))
        .limit(1),
      db
        .select({ maxTd: sql<string | null>`max(${bpCffexPremiumDaily.tradeDate})` })
        .from(bpCffexPremiumDaily),
      db
        .select()
        .from(bpCryptoOiDaily)
        .where(
          sql`${bpCryptoOiDaily.asset} IN ('BINANCE_TOTAL', 'BTC')`,
        )
        .orderBy(desc(bpCryptoOiDaily.tradeDate))
        .limit(6),
      db
        .select()
        .from(bpCryptoFactorIcDaily)
        .where(eq(bpCryptoFactorIcDaily.asset, "BTC"))
        .orderBy(desc(bpCryptoFactorIcDaily.asOf))
        .limit(6),
    ]);

  const mviRow = mviDailyRows[0];
  const mviLegacy = mviLegacyRows[0];
  const mvi = mviRow
    ? {
        trade_date: isoDate(mviRow.tradeDate),
        mvi: num(mviRow.mvi),
        valuation_score: num(mviRow.valuationScore),
        risk_score: num(mviRow.riskScore),
        regime: mviRow.regime,
        ic_mvi_1y: num(mviRow.icMvi1y),
      }
    : mviLegacy
      ? {
          trade_date: isoDate(mviLegacy.asOf),
          mvi: num(mviLegacy.mvi),
          valuation_score: null,
          risk_score: num(mviLegacy.riskScore),
          regime: mviLegacy.zone,
          ic_mvi_1y: null,
        }
      : null;

  const latestCffexDate = cffexDateRes[0]?.maxTd ?? null;
  const cffexRows = latestCffexDate
    ? await db
        .select({
          variety: bpCffexPremiumDaily.variety,
          contractSymbol: bpCffexPremiumDaily.contractSymbol,
          contractType: bpCffexPremiumDaily.contractType,
          annPremiumRate: bpCffexPremiumDaily.annPremiumRate,
          basis: bpCffexPremiumDaily.basis,
          tradeDate: bpCffexPremiumDaily.tradeDate,
        })
        .from(bpCffexPremiumDaily)
        .where(
          sql`${bpCffexPremiumDaily.tradeDate} = ${latestCffexDate}::date AND ${bpCffexPremiumDaily.contractType} = '当月'`,
        )
        .orderBy(bpCffexPremiumDaily.variety)
    : [];

  const totalOi = btcOiRows.find((r) => r.asset === "BINANCE_TOTAL") ?? null;
  const btcOi = btcOiRows.find((r) => r.asset === "BTC") ?? null;
  const topIc = btcIcRows[0] ?? null;

  return {
    mvi,
    cffex_basis: cffexRows.map((c) => ({
      variety: c.variety,
      contract_symbol: c.contractSymbol,
      trade_date: isoDate(c.tradeDate),
      basis: num(c.basis),
      ann_premium_rate: num(c.annPremiumRate),
    })),
    crypto_highlight: {
      trade_date: isoDate(totalOi?.tradeDate ?? btcOi?.tradeDate),
      total_oi_notional_usd: totalOi?.oiNotionalUsd ?? null,
      btc_price: btcOi?.closePrice ?? null,
      btc_top_position_ratio: btcOi?.topPositionRatio ?? null,
      latest_ic: topIc
        ? {
            as_of: isoDate(topIc.asOf),
            factor_name: topIc.factorName,
            horizon_days: topIc.horizonDays,
            rank_ic: topIc.rankIc,
            icir: topIc.icir,
          }
        : null,
    },
  };
}
