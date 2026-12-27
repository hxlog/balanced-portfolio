/**
 * 加密合约 OI 日频 + 因子 IC 的服务端读取层（/crypto 看板专用）。
 *
 * - `loadCryptoOiDaily()` 读 `bp_crypto_oi_daily`（BTC / ETH / BINANCE_TOTAL，最近 3 年）。
 *   BINANCE_TOTAL 为 snapshot_5m 日终口径（>=22:00 UTC 最后快照）按合约求和的名义 OI，
 *   oi_contracts 恒 NULL；coverage_ratio 披露覆盖度。
 * - `loadCryptoIcPublished()` **只读已审批发布视图** `bp_crypto_ic_published`
 *   （`is_published = TRUE AND label_matured_at <= CURRENT_DATE`），不直接读研究表
 *   `bp_crypto_factor_ic_daily`；返回最新 as_of 的快照行。未发布时 rows 为空。
 */
import { and, asc, eq, gte, sql } from "drizzle-orm";
import { db } from "@/lib/db";
import { bpCryptoIcPublished, bpCryptoOiDaily } from "@/lib/db/schema";
import { fundingRateToPct, oiDailyChange, type CryptoOiDay } from "@/lib/crypto-oi-utils";

export type { CryptoOiDay } from "@/lib/crypto-oi-utils";
export { fundingRateToPct, oiDailyChange } from "@/lib/crypto-oi-utils";

const OI_LOOKBACK_DAYS = 1095; // 3 年（与页面区间上限一致）


export interface CryptoIcPublishedRow {
  as_of: string;
  asset: string;
  factor_name: string;
  horizon_days: number;
  rank_ic: number | null;
  pearson_ic: number | null;
  icir: number | null;
  t_stat: number | null;
  p_value: number | null;
  sample_n: number | null;
  window_days: number | null;
  label_matured_at: string | null;
}

export interface CryptoIcPublished {
  as_of: string | null;
  rows: CryptoIcPublishedRow[];
}

function isoDate(value: unknown): string | null {
  if (value == null) return null;
  if (value instanceof Date) return value.toISOString().slice(0, 10);
  const text = String(value);
  return text.length >= 10 ? text.slice(0, 10) : text;
}

function num(value: unknown): number | null {
  if (value == null || value === "") return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

export async function loadCryptoOiDaily(
  now: Date = new Date(),
): Promise<CryptoOiDay[]> {
  const cutoff = new Date(now.getTime() - OI_LOOKBACK_DAYS * 86400_000)
    .toISOString()
    .slice(0, 10);
  const rows = await db
    .select({
      tradeDate: bpCryptoOiDaily.tradeDate,
      asset: bpCryptoOiDaily.asset,
      oiNotionalUsd: bpCryptoOiDaily.oiNotionalUsd,
      oiContracts: bpCryptoOiDaily.oiContracts,
      topAccountRatio: bpCryptoOiDaily.topAccountRatio,
      topPositionRatio: bpCryptoOiDaily.topPositionRatio,
      longShortAccountRatio: bpCryptoOiDaily.longShortAccountRatio,
      fundingRateAvg: bpCryptoOiDaily.fundingRateAvg,
      closePrice: bpCryptoOiDaily.closePrice,
      contractsCovered: bpCryptoOiDaily.contractsCovered,
      contractsTotal: bpCryptoOiDaily.contractsTotal,
      coverageRatio: bpCryptoOiDaily.coverageRatio,
      source: bpCryptoOiDaily.source,
    })
    .from(bpCryptoOiDaily)
    .where(
      and(
        gte(bpCryptoOiDaily.tradeDate, cutoff),
        sql`${bpCryptoOiDaily.asset} IN ('BTC', 'ETH', 'BINANCE_TOTAL')`,
      ),
    )
    .orderBy(asc(bpCryptoOiDaily.tradeDate), asc(bpCryptoOiDaily.asset))
    .limit(4000);

  return rows.map((r) => ({
    trade_date: isoDate(r.tradeDate) ?? "",
    asset: r.asset,
    oi_notional_usd: num(r.oiNotionalUsd),
    oi_contracts: num(r.oiContracts),
    top_account_ratio: num(r.topAccountRatio),
    top_position_ratio: num(r.topPositionRatio),
    long_short_account_ratio: num(r.longShortAccountRatio),
    funding_rate_avg: num(r.fundingRateAvg),
    close_price: num(r.closePrice),
    contracts_covered: r.contractsCovered == null ? null : Number(r.contractsCovered),
    contracts_total: r.contractsTotal == null ? null : Number(r.contractsTotal),
    coverage_ratio: num(r.coverageRatio),
    source: r.source ?? null,
  }));
}

export async function loadCryptoIcPublished(): Promise<CryptoIcPublished> {
  const head = await db
    .select({ maxAsOf: sql<string | null>`max(${bpCryptoIcPublished.asOf})` })
    .from(bpCryptoIcPublished);
  const asOf = isoDate(head[0]?.maxAsOf ?? null);
  if (!asOf) return { as_of: null, rows: [] };

  const rows = await db
    .select()
    .from(bpCryptoIcPublished)
    .where(eq(bpCryptoIcPublished.asOf, asOf))
    .orderBy(
      asc(bpCryptoIcPublished.asset),
      asc(bpCryptoIcPublished.factorName),
      asc(bpCryptoIcPublished.horizonDays),
    )
    .limit(200);

  return {
    as_of: asOf,
    rows: rows.map((r) => ({
      as_of: isoDate(r.asOf) ?? asOf,
      asset: r.asset,
      factor_name: r.factorName,
      horizon_days: r.horizonDays,
      rank_ic: num(r.rankIc),
      pearson_ic: num(r.pearsonIc),
      icir: num(r.icir),
      t_stat: num(r.tStat),
      p_value: num(r.pValue),
      sample_n: r.sampleN == null ? null : Number(r.sampleN),
      window_days: r.windowDays == null ? null : Number(r.windowDays),
      label_matured_at: isoDate(r.labelMaturedAt),
    })),
  };
}
