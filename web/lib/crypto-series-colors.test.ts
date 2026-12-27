import { describe, expect, it } from "vitest";
import { getChartTheme } from "./chart-theme";
import {
  correlationBtcLineColor,
  duoOiColors,
  duoPriceMetricColors,
} from "./crypto-series-colors";
import { fundingRateToPct, oiDailyChange, type CryptoOiDay } from "./crypto-oi-utils";

describe("crypto chart series colors never collide", () => {
  for (const dark of [false, true]) {
    const theme = getChartTheme(dark);

    it(`duo price/metric lines are distinct (dark=${dark})`, () => {
      for (const scope of ["BTCUSDT", "ETHUSDT"] as const) {
        const { price, metric } = duoPriceMetricColors(theme, scope);
        expect(price).toBeTruthy();
        expect(metric).not.toBe(price);
      }
      const duo = duoPriceMetricColors(theme, "DUO_USDT");
      expect(duo.price).toBeNull();
      expect(duo.metric).toBeTruthy();
    });

    it(`OI series colors are pairwise distinct (dark=${dark})`, () => {
      const c = duoOiColors(theme);
      expect(new Set([c.total, c.btc, c.eth]).size).toBe(3);
    });

    it(`BTC overlay differs from all correlation asset colors (dark=${dark})`, () => {
      const btc = correlationBtcLineColor(theme);
      const assets = [
        theme.crypto.gold,
        theme.crypto.btc,
        theme.crypto.sp500,
        theme.crypto.nasdaq,
      ];
      expect(assets).not.toContain(btc);
    });
  }
});

function oiRow(trade_date: string, oi: number | null, top = 2): CryptoOiDay {
  return {
    trade_date,
    asset: "BTC",
    oi_notional_usd: oi,
    oi_contracts: null,
    top_account_ratio: top,
    top_position_ratio: null,
    long_short_account_ratio: null,
    funding_rate_avg: null,
    close_price: null,
    contracts_covered: null,
    contracts_total: null,
    coverage_ratio: null,
    source: null,
  };
}

describe("oiDailyChange", () => {
  it("compares against the exact previous UTC day", () => {
    const rows = [oiRow("2026-12-24", 100), oiRow("2026-12-25", 110)];
    expect(oiDailyChange(rows, "oi_notional_usd")).toBeCloseTo(0.1);
  });

  it("returns null across a missing middle day instead of comparing non-adjacent rows", () => {
    const rows = [oiRow("2026-12-24", 100), oiRow("2026-12-25", 110), oiRow("2026-12-27", 130)];
    expect(oiDailyChange(rows, "oi_notional_usd")).toBeNull();
    expect(oiDailyChange(rows, "top_account_ratio")).toBeNull();
  });

  it("handles unsorted input and empty input", () => {
    const rows = [oiRow("2026-12-25", 110), oiRow("2026-12-24", 100)];
    expect(oiDailyChange(rows, "oi_notional_usd")).toBeCloseTo(0.1);
    expect(oiDailyChange([], "oi_notional_usd")).toBeNull();
  });
});

describe("fundingRateToPct", () => {
  it("scales raw Binance decimal funding rate to percent (0.0001 -> 0.01%)", () => {
    expect(fundingRateToPct(0.0001)).toBeCloseTo(0.01);
    expect(fundingRateToPct(-0.0005)).toBeCloseTo(-0.05);
    expect(fundingRateToPct(null)).toBeNull();
    expect(fundingRateToPct(Number.NaN)).toBeNull();
  });
});
