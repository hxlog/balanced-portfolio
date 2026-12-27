/**
 * /crypto 看板客户端可用的纯函数与类型（不依赖数据库；与 crypto-oi-ic.ts 的 server 读取层分离，
 * 避免被 "use client" 组件间接引入 @/lib/db / pg）。
 */

export interface CryptoOiDay {
  trade_date: string;
  asset: string;
  oi_notional_usd: number | null;
  oi_contracts: number | null;
  top_account_ratio: number | null;
  top_position_ratio: number | null;
  long_short_account_ratio: number | null;
  funding_rate_avg: number | null;
  close_price: number | null;
  contracts_covered: number | null;
  contracts_total: number | null;
  coverage_ratio: number | null;
  source: string | null;
}

/** bp_crypto_oi_daily.funding_rate_avg 为原始 Binance 小数（0.0001 = 0.01%），展示为百分数需 ×100。 */
export function fundingRateToPct(rate: number | null | undefined): number | null {
  return rate == null || !Number.isFinite(rate) ? null : rate * 100;
}

function prevUtcDay(iso: string): string {
  const ts = Date.parse(iso + "T00:00:00.000Z");
  if (!Number.isFinite(ts)) return "";
  return new Date(ts - 86400_000).toISOString().slice(0, 10);
}

/**
 * 24h 变化率：只与「前一个 UTC 日」的精确行对照（缺失该日返回 null，不跨缺口拿更早的行比较）。
 * rows 可乱序；同日期重复时取靠后的一条。
 */
export function oiDailyChange(
  rows: readonly CryptoOiDay[],
  field: "oi_notional_usd" | "top_account_ratio" | "top_position_ratio",
): number | null {
  const sorted = [...rows]
    .filter((row) => row.trade_date)
    .sort((a, b) => (a.trade_date < b.trade_date ? -1 : a.trade_date > b.trade_date ? 1 : 0));
  const last = sorted[sorted.length - 1];
  if (!last) return null;
  const wanted = prevUtcDay(last.trade_date);
  if (!wanted) return null;
  let prev: CryptoOiDay | null = null;
  for (let i = sorted.length - 2; i >= 0; i -= 1) {
    if (sorted[i].trade_date === wanted) {
      prev = sorted[i];
      break;
    }
    if (sorted[i].trade_date < wanted) break;
  }
  const cur = last[field];
  const before = prev ? prev[field] : null;
  return cur != null && before != null && before !== 0 ? cur / before - 1 : null;
}
