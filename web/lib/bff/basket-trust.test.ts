import { describe, expect, it } from "vitest";
import { basketAssetHash } from "@/lib/basket-latest-result";
import { trustedBasketResult } from "./basket-trust";

const ASSETS = [
  { symbol: "000300", source: "etl_legacy_index" },
  { symbol: "510300", source: "etl_etf" },
];
const ASSET_HASH = basketAssetHash(ASSETS);

function validResult(overrides: Record<string, unknown> = {}) {
  return {
    generated_by: "server",
    schema_version: 1,
    method: "risk_parity",
    as_of: "2026-12-25",
    annualized_return: 0.08,
    max_drawdown: -0.1,
    sharpe: 1.1,
    params: {
      method: "risk_parity",
      asset_hash: ASSET_HASH,
      lookback_days: 156,
      rebalance_band: 0.05,
      risk_free: 0.015,
    },
    nav: [
      { trade_date: "2026-12-24", nav: 1 },
      { trade_date: "2026-12-25", nav: 1.01 },
    ],
    weights: [
      { symbol: "000300", source: "etl_legacy_index", weight: 0.6 },
      { symbol: "510300", source: "etl_etf", weight: 0.4 },
    ],
    ...overrides,
  };
}

const BASKET = {
  method: "risk_parity",
  assets: ASSETS,
  params: { lookback_days: 156, rebalance_band: 0.05, risk_free: 0.015 },
};

describe("trustedBasketResult", () => {
  it("accepts a server-generated result matching the current definition", () => {
    const res = trustedBasketResult(validResult(), BASKET);
    expect(res).not.toBeNull();
    expect(res?.as_of).toBe("2026-12-25");
  });

  it("rejects results without server provenance", () => {
    expect(trustedBasketResult(validResult({ generated_by: "client" }), BASKET)).toBeNull();
    expect(trustedBasketResult(validResult({ generated_by: undefined }), BASKET)).toBeNull();
    expect(trustedBasketResult(validResult({ schema_version: 2 }), BASKET)).toBeNull();
    expect(trustedBasketResult(validResult({ schema_version: undefined }), BASKET)).toBeNull();
  });

  it("rejects method or asset fingerprint mismatches", () => {
    expect(trustedBasketResult(validResult({ method: "max_sharpe" }), BASKET)).toBeNull();
    expect(
      trustedBasketResult(validResult(), { ...BASKET, assets: [ASSETS[0]] }),
    ).toBeNull();
    expect(
      trustedBasketResult(
        validResult({ params: { method: "risk_parity", asset_hash: "0000000000000000" } }),
        BASKET,
      ),
    ).toBeNull();
    expect(trustedBasketResult(validResult(), { ...BASKET, assets: [] })).toBeNull();
  });

  it("rejects malformed nav, weights or non-finite metrics", () => {
    expect(trustedBasketResult(validResult({ nav: [] }), BASKET)).toBeNull();
    expect(
      trustedBasketResult(validResult({ nav: [{ trade_date: "", nav: 1 }] }), BASKET),
    ).toBeNull();
    expect(trustedBasketResult(validResult({ weights: [] }), BASKET)).toBeNull();
    expect(
      trustedBasketResult(validResult({ weights: [{ weight: "x" }] }), BASKET),
    ).toBeNull();
    expect(trustedBasketResult(validResult({ sharpe: "NaN" }), BASKET)).toBeNull();
  });

  it("rejects results whose params no longer match the basket definition", () => {
    expect(
      trustedBasketResult(validResult(), {
        ...BASKET,
        params: { lookback_days: 144, rebalance_band: 0.05, risk_free: 0.015 },
      }),
    ).toBeNull();
    expect(
      trustedBasketResult(validResult(), {
        ...BASKET,
        params: { lookback_days: 156, rebalance_band: 0.1, risk_free: 0.015 },
      }),
    ).toBeNull();
    // 定义缺省数值字段时跳过比对（与后端 _recompute_params 缺省行为一致）
    expect(trustedBasketResult(validResult(), { ...BASKET, params: {} })).not.toBeNull();
  });
});
