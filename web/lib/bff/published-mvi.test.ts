import { beforeEach, describe, expect, it, vi } from "vitest";

const hoisted = vi.hoisted(() => ({
  execute: vi.fn(),
  select: vi.fn(),
}));

vi.mock("@/lib/db", () => ({
  db: { execute: hoisted.execute, select: hoisted.select },
  pool: {},
}));

import { queryPublishedMvi } from "./published-mvi";

const METHOD = "mvi_daily_v2";

function validation(extra: Record<string, unknown> = {}) {
  return {
    passed: true,
    method_version: METHOD,
    benchmark: "000985",
    horizon_days: 252,
    rank_ic: 0.12,
    icir: 0.6,
    n: 1200,
    as_of: "2026-12-25",
    ...extra,
  };
}

function row(tradeDate: string, mvi: string, extra: Record<string, unknown> = {}) {
  return {
    trade_date: tradeDate,
    mvi,
    valuation_score: "30",
    risk_score: "60",
    regime: "偏低估",
    method_version: METHOD,
    validation: validation(),
    ...extra,
  };
}

function setupRows(rows: unknown[]) {
  hoisted.execute
    .mockResolvedValueOnce({ rows: [{ reg: "bp_mvi_published" }] })
    .mockResolvedValueOnce({
      rows: [{ trade_date: "2026-12-25", method_version: METHOD }],
    })
    .mockResolvedValueOnce({ rows });
}

beforeEach(() => {
  hoisted.execute.mockReset();
  hoisted.select.mockReset();
});

describe("queryPublishedMvi", () => {
  it("fails closed when the publication view is missing", async () => {
    hoisted.execute.mockResolvedValueOnce({ rows: [{ reg: null }] });
    const res = await queryPublishedMvi("1y");
    expect(res).toMatchObject({
      latest: null,
      history: [],
      validation: null,
      as_of: null,
      range: "1y",
    });
    expect(hoisted.execute).toHaveBeenCalledTimes(1);
  });

  it("does not resolve prototype keys as ranges", async () => {
    for (const bad of ["constructor", "__proto__", "toString", "hasOwnProperty"]) {
      hoisted.execute.mockReset();
      hoisted.execute.mockResolvedValueOnce({ rows: [{ reg: null }] });
      const res = await queryPublishedMvi(bad);
      expect(res.range).toBe("5y");
    }
  });

  it("returns history ascending, latest regime from the newest row and v2 validation evidence", async () => {
    setupRows([
      row("2026-12-25", "41.2", {
        validation: validation({
          mvi_rank_ic: 0.12,
          stability: { sign_consistency: 0.9 },
          weights: { valuation: 0.7, risk: 0.3 },
        }),
      }),
      row("2026-12-24", "39", { regime: "偏低估" }),
      row("2026-12-23", "35.5", { regime: "低估" }),
    ]);

    const res = await queryPublishedMvi("1y");

    expect(res.range).toBe("1y");
    expect(res.as_of).toBe("2026-12-25");
    expect(res.history.map((p) => p.as_of)).toEqual([
      "2026-12-23",
      "2026-12-24",
      "2026-12-25",
    ]);
    expect(res.history.map((p) => p.mvi)).toEqual([35.5, 39, 41.2]);
    expect(res.latest).toEqual({
      as_of: "2026-12-25",
      mvi: 41.2,
      valuation_score: 30,
      risk_score: 60,
      method_version: METHOD,
      regime: "偏低估",
    });
    expect(res.validation?.mvi_rank_ic).toBe(0.12);
    expect(res.validation?.stability).toEqual({ sign_consistency: 0.9 });
    expect(res.validation?.weights).toEqual({ valuation: 0.7, risk: 0.3 });
  });

  it("fails closed when validation is absent or unsuccessful", async () => {
    setupRows([row("2026-12-25", "41.2", { validation: { passed: false } })]);
    const res = await queryPublishedMvi("5y");
    expect(res.latest).toBeNull();
    expect(res.history).toEqual([]);
    expect(res.validation).toBeNull();
    expect(res.range).toBe("5y");
  });

  it("fails closed when published rows mix method versions", async () => {
    setupRows([
      row("2026-12-25", "41.2"),
      row("2026-12-24", "39", { method_version: "mvi_daily_v1" }),
    ]);
    const res = await queryPublishedMvi("5y");
    expect(res.latest).toBeNull();
    expect(res.history).toEqual([]);
  });

  it("fails closed when any published mvi value is not finite", async () => {
    setupRows([row("2026-12-25", "NaN"), row("2026-12-24", "39")]);
    const res = await queryPublishedMvi("5y");
    expect(res.latest).toBeNull();
    expect(res.history).toEqual([]);
  });

  it("rejects overlay codes outside the allowlist without querying prices", async () => {
    setupRows([row("2026-12-25", "41.2"), row("2026-12-24", "39")]);
    const res = await queryPublishedMvi("1y", "999999");
    expect(res.overlay).toBeNull();
    expect(res.latest?.mvi).toBe(41.2);
    expect(hoisted.execute).toHaveBeenCalledTimes(3);
    expect(hoisted.select).not.toHaveBeenCalled();
  });

  it("builds overlay series from the approved bfq source priority", async () => {
    setupRows([row("2026-12-25", "41.2"), row("2026-12-24", "39")]);
    const limit = vi.fn().mockResolvedValue([{ name: "沪深300" }]);
    const where = vi.fn().mockReturnValue({ limit });
    const from = vi.fn().mockReturnValue({ where });
    hoisted.select.mockReturnValueOnce({ from });
    hoisted.execute.mockResolvedValueOnce({
      rows: [
        { trade_date: "2026-12-24", close: "3900.5" },
        { trade_date: "2026-12-25", close: "3950" },
      ],
    });

    const res = await queryPublishedMvi("1y", "000300");

    expect(res.overlay).toEqual({
      index_code: "000300",
      name: "沪深300",
      series: [
        { trade_date: "2026-12-24", close: 3900.5 },
        { trade_date: "2026-12-25", close: 3950 },
      ],
      missing: false,
      reason: null,
    });
    const priceSql = hoisted.execute.mock.calls[3]?.[0];
    expect(String(priceSql?.queryChunks ?? priceSql)).not.toContain("adjust = 'qfq'");
  });
});
