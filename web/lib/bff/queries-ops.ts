import { desc, eq, gte, isNull, sql } from "drizzle-orm";
import { db } from "@/lib/db";
import {
  bpCffexPremiumDaily,
  bpCryptoIcPublished,
  bpCryptoOiDaily,
  bpDataAuditDaily,
  bpDataFreshness,
  bpDatasetLineage,
  bpEtlBacklog,
  bpEtlDatasetState,
  bpEtlQualityIssue,
  bpEtlSourceHealth,
  bpIndexMaster,
  bpIndexQuoteHealth,
} from "@/lib/db/schema";
import { queryPublishedMvi } from "@/lib/bff/published-mvi";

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

  const [
    freshnessRows,
    indexHealthRes,
    sourceHealthRes,
    issueRes,
    latestAuditDateRes,
    datasetStateRows,
    backlogRows,
  ] = await Promise.all([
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
      db
        .select()
        .from(bpEtlDatasetState)
        .orderBy(bpEtlDatasetState.dataset, bpEtlDatasetState.adjust),
      // 未完成补齐的缺口（按数据集聚合，不含内部 symbol / 重试细节）。
      db.execute<{
        dataset: string;
        pending: number;
        oldest_trade_date: string | null;
        newest_trade_date: string | null;
        max_attempts: number | null;
      }>(sql`
        SELECT dataset,
               count(*)::int AS pending,
               min(trade_date)::text AS oldest_trade_date,
               max(trade_date)::text AS newest_trade_date,
               max(attempts)::int AS max_attempts
        FROM ${bpEtlBacklog}
        GROUP BY dataset
        ORDER BY pending DESC, dataset
      `),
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
    // 各 ETL 数据集进度（追上哪一天）与待补缺口（按数据集聚合）。
    dataset_state: datasetStateRows.map((d) => ({
      dataset: d.dataset,
      adjust: d.adjust,
      last_success_date: isoDate(d.lastSuccessDate),
      updated_at: d.updatedAt.toISOString(),
    })),
    backlog: (backlogRows.rows ?? []).map((b) => ({
      dataset: b.dataset,
      pending: Number(b.pending || 0),
      oldest_trade_date: b.oldest_trade_date,
      newest_trade_date: b.newest_trade_date,
      max_attempts: b.max_attempts == null ? null : Number(b.max_attempts),
    })),
  };
}

export async function queryDataDictionary() {
  const lineageRows = await db
    .select()
    .from(bpDatasetLineage)
    .orderBy(bpDatasetLineage.dataset, bpDatasetLineage.lineageId)
    .limit(200);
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
    lineage: lineageRows.map((row) => ({
      dataset: row.dataset,
      source_schema: row.sourceSchema,
      source_table: row.sourceTable,
      target_schema: row.targetSchema,
      target_table: row.targetTable,
      relation_kind: row.relationKind,
      method_version: row.methodVersion,
      notes: row.notes,
    })),
    domains: [
      {
        id: "a_shares",
        name: "A 股个股日线与基础主数据",
        coverage: `${counts.stocks} 只在市 A 股`,
        schedule: "每个交易日收盘后增量同步（16:30 CST）",
        sources: "腾讯财经 / 东方财富 / 新浪财经（多源交叉验证，零 akshare）",
        adjust_modes: ["bfq（不复权）", "hfq（后复权，回测/风险专用）"],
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
  // 来源政策默认拒绝：首页脉冲读取 CFFEX 基差 / Binance Duo 前必须确认
  // allow_web=true 且 reviewed_at 非空；政策表缺失或查询失败一律按拒绝处理。
  let policyRows: Array<{
    dataset: string;
    source: string;
    allow_web: boolean | null;
    reviewed_at: unknown;
  }> = [];
  try {
    const res = await db.execute<{
      dataset: string;
      source: string;
      allow_web: boolean | null;
      reviewed_at: unknown;
    }>(sql`
      SELECT dataset, source, allow_web, reviewed_at
      FROM public.bp_source_policy
      WHERE (dataset = 'cffex_basis' AND source = 'cffex')
         OR (dataset = 'binance_duo' AND source = 'binance_vision')
    `);
    policyRows = res.rows ?? [];
  } catch {
    policyRows = [];
  }
  const policyAllowed = (dataset: string, source: string) =>
    policyRows.some(
      (r) =>
        r.dataset === dataset &&
        r.source === source &&
        r.allow_web === true &&
        r.reviewed_at !== null &&
        r.reviewed_at !== undefined,
    );
  const cffexAllowed = policyAllowed("cffex_basis", "cffex");
  const cryptoOiAllowed = policyAllowed("binance_duo", "binance_vision");

  const [publishedMvi, cffexDateRes, btcOiRows, btcIcRows] =
    await Promise.all([
      queryPublishedMvi("3y"),
      cffexAllowed
        ? db
            .select({ maxTd: sql<string | null>`max(${bpCffexPremiumDaily.tradeDate})` })
            .from(bpCffexPremiumDaily)
        : Promise.resolve([{ maxTd: null as string | null }]),
      cryptoOiAllowed
        ? db
            .select()
            .from(bpCryptoOiDaily)
            .where(
              sql`${bpCryptoOiDaily.asset} IN ('BINANCE_TOTAL', 'BTC')`,
            )
            .orderBy(desc(bpCryptoOiDaily.tradeDate))
            .limit(6)
        : Promise.resolve([] as Array<typeof bpCryptoOiDaily.$inferSelect>),
      // 公开首页只读已审批视图 bp_crypto_ic_published，不直接读研究表（ddl/88）；
      // 同时受 binance_duo 的 allow_web 来源政策门控（拒绝时不查询，避免视图缺失导致 500）。
      cryptoOiAllowed
        ? db
            .select()
            .from(bpCryptoIcPublished)
            .where(eq(bpCryptoIcPublished.asset, "BTC"))
            .orderBy(desc(bpCryptoIcPublished.asOf))
            .limit(6)
        : Promise.resolve([] as Array<typeof bpCryptoIcPublished.$inferSelect>),
    ]);

  const latestMvi = publishedMvi.latest;
  const mvi = latestMvi
    ? {
        as_of: latestMvi.as_of,
        trade_date: latestMvi.as_of,
        mvi: latestMvi.mvi,
        valuation_score: latestMvi.valuation_score,
        risk_score: latestMvi.risk_score,
        regime: latestMvi.regime,
        method_version: latestMvi.method_version,
        ic_mvi_1y: publishedMvi.validation?.rank_ic ?? null,
        icir_1y: publishedMvi.validation?.icir ?? null,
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
