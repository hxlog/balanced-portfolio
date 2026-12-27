import type { ChartTheme } from "./chart-theme";

/**
 * /crypto 图表序列配色（集中选择，保证同一图内各序列两两不同色）：
 * - 同步时间序列：BTC 价格=crypto.btc（琥珀）、ETH 价格=crypto.sp500（浅蓝），指标线=palette[4]（紫）；
 *   DUO_USDT 无价格线，指标=crypto.palette[0]。
 * - OI 走势：BINANCE_TOTAL=palette[0]（浅蓝）、BTC=crypto.btc（琥珀）、ETH=crypto.nasdaq（紫）。
 * - 相关性图 BTC 价格线：palette[6]（玫红），与 sp500 浅蓝 / nasdaq 紫 / 黄金系均不同。
 */
export type DuoColorScope = "BTCUSDT" | "ETHUSDT" | "DUO_USDT";

export function duoPriceMetricColors(
  theme: ChartTheme,
  scope: DuoColorScope,
): { price: string | null; metric: string } {
  const price =
    scope === "DUO_USDT"
      ? null
      : scope === "ETHUSDT"
        ? theme.crypto.sp500
        : theme.crypto.btc;
  const metric = scope === "DUO_USDT" ? theme.palette[0] : theme.palette[4];
  return { price, metric };
}

export function duoOiColors(theme: ChartTheme): {
  total: string;
  btc: string;
  eth: string;
} {
  return {
    total: theme.palette[0],
    btc: theme.crypto.btc,
    eth: theme.crypto.nasdaq,
  };
}

export function correlationBtcLineColor(theme: ChartTheme): string {
  return theme.palette[6];
}
