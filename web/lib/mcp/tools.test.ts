import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  MCP_TOOL_DEFINITIONS,
  clampDateWindow3Y,
  computeSampleVolAndBeta,
  executeMcpTool,
  validateMcpArguments,
} from "./tools";

const hoisted = vi.hoisted(() => ({ query: vi.fn() }));
vi.mock("@/lib/db", () => ({ pool: { query: hoisted.query } }));

/*
source policy keys covered by tools.ts:
stock_master/bp_stock_master, stock_quote/*, etf_master/*, etf_quote/*,
fund_master/bp_fund_master, fund_nav/*, fund_performance/bp_fund_performance,
fund_tracking/ads.fund_tracking_latest.benchmark_source,
index_master/bp_index_master, index_quote/*, index_valuation/*,
cffex_futures/cffex, cffex_basis/cffex, macro_rates/*,
mvi_published/bp_mvi_published
*/

describe("MCP tool definitions and validation", () => {
  beforeEach(() => {
    hoisted.query.mockReset();
  });

  it("keeps old tools, adds required typed tools, and forbids extra JSON schema properties", () => {
    const names = MCP_TOOL_DEFINITIONS.map((t) => t.name);
    expect(names).toEqual(
      expect.arrayContaining([
        "search_a_shares",
        "get_a_share_quotes",
        "get_a_share_risk",
        "search_indices",
        "get_index_valuation",
        "get_market_mvi",
        "search_mutual_funds",
        "get_fund_nav_and_risk",
        "search_etfs",
        "get_etf_quotes",
        "get_index_levels",
        "get_cffex_futures",
        "get_cffex_basis",
        "get_macro_rates",
      ]),
    );
    expect(names).not.toContain("get_crypto_quotes");
    for (const tool of MCP_TOOL_DEFINITIONS) {
      expect(tool.inputSchema.additionalProperties).toBe(false);
    }
  });

  it("applies strict defaults and rejects malformed, oversized, future, >3Y and pagination inputs before DB", async () => {
    expect(validateMcpArguments("search_a_shares", { q: "茅台" })).toMatchObject({
      include_delisted: false,
      limit: 15,
    });
    expect(validateMcpArguments("get_index_valuation", { index_code: "000300" })).toMatchObject({
      metric: "pe_ttm",
      window: "5y",
      limit: 250,
    });
    expect(validateMcpArguments("get_a_share_quotes", {
      symbol: "600519",
      start_date: "2024-01-01",
      end_date: "2024-12-31",
      adjust: "hfq",
    })).toMatchObject({ symbol: "600519", limit: 250 });

    const future = new Date(Date.now() + 2 * 86_400_000).toISOString().slice(0, 10);
    const invalid: Array<[string, unknown]> = [
      ["get_a_share_quotes", { symbol: "60051" }],
      ["get_a_share_quotes", { symbol: "600519,000001" }],
      ["get_a_share_quotes", { symbol: "600519", limit: 501 }],
      ["get_a_share_quotes", { symbol: "600519", start_date: "2024-02-30" }],
      ["get_a_share_quotes", { symbol: "600519", start_date: "2020-01-01", end_date: "2024-01-01" }],
      ["get_a_share_quotes", { symbol: "600519", end_date: future }],
      ["get_a_share_quotes", { symbol: "600519", sql: "select 1" }],
      ["get_a_share_quotes", { symbol: "600519", page: 2 }],
      ["search_a_shares", {}],
      ["search_a_shares", { q: "x", limit: 21 }],
      ["search_a_shares", { q: "x", cursor: "abc" }],
      ["search_indices", {}],
      ["search_mutual_funds", { q: "   " }],
      ["get_cffex_futures", { contract: "if2406" }],
      ["get_cffex_basis", { variety: "IF", contract_symbol: "IC2406" }],
      ["get_macro_rates", { series_code: "bad_series" }],
    ];
    for (const [name, args] of invalid) {
      expect(() => validateMcpArguments(name, args)).toThrow();
    }
    expect(() => validateMcpArguments("unknown_tool", {})).toThrow();

    // 非法入参必须给出字段级错误（path + message），而非笼统的「参数无效」。
    try {
      validateMcpArguments("get_market_mvi", { days: 9999 });
      throw new Error("expected validation to fail");
    } catch (error) {
      const err = error as Error & { issues?: Array<{ path: string; message: string }> };
      expect(err.message).toContain("days");
      expect(err.issues?.[0]?.path).toBe("days");
    }

    await expect(executeMcpTool("get_a_share_quotes", { symbol: "bad" })).rejects.toThrow();
    expect(hoisted.query).not.toHaveBeenCalled();
  });

  it("defaults to refusing distribution when source policy has no reviewed allow_mcp row", async () => {
    hoisted.query.mockResolvedValue({ rows: [] });
    await expect(executeMcpTool("get_market_mvi", { days: 5 })).rejects.toThrow(/未授权/);
    expect(hoisted.query).toHaveBeenCalledTimes(1);
    const [sql, values] = hoisted.query.mock.calls[0] as [string, unknown[]];
    expect(sql).toContain("public.bp_source_policy");
    expect(sql).toContain("dataset = $1 AND source = $2");
    expect(sql).toContain("allow_mcp = true");
    expect(sql).toContain("reviewed_at IS NOT NULL");
    expect(values).toEqual(["mvi_published", "bp_mvi_published"]);
  });

  it("stitches multi-source v3 quotes per trading day instead of picking one partial source", async () => {
    const today = new Date().toISOString().slice(0, 10);
    const start = new Date(Date.parse(`${today}T00:00:00Z`) - 30 * 86_400_000)
      .toISOString()
      .slice(0, 10);
    hoisted.query.mockImplementation(async (sql: unknown) => {
      const text = String(sql);
      if (text.includes("public.bp_source_policy")) {
        return { rows: [{ source: "sina_kline" }, { source: "tencent_qt" }] };
      }
      if (text.includes("public.bp_stock_quote_daily")) {
        return {
          rows: [
            { trade_date: "2026-11-16", source: "tencent_qt", open: 1, high: 2, low: 1, close: 2, volume: 10, amount: 20, pct_change: 1.5 },
            { trade_date: "2026-11-13", source: "sina_kline", open: 1, high: 2, low: 1, close: 1.5, volume: 5, amount: 8, pct_change: 0.5 },
          ],
        };
      }
      return { rows: [] };
    });
    const res = (await executeMcpTool("get_a_share_quotes", {
      symbol: "600519",
      adjust: "bfq",
      start_date: start,
      end_date: today,
      limit: 10,
    })) as {
      rows: number;
      quotes: Array<{ trade_date: string; source: string }>;
      metadata: { sources: string[] };
    };
    expect(res.rows).toBe(2);
    expect(res.quotes.map((q) => q.trade_date)).toEqual(["2026-11-13", "2026-11-16"]);
    expect(res.metadata.sources).toEqual(["sina_kline", "tencent_qt"]);
    const quoteSql = hoisted.query.mock.calls
      .map((call) => String(call[0]))
      .find((text) => text.includes("public.bp_stock_quote_daily"));
    expect(quoteSql).toBeDefined();
    expect(quoteSql).toContain("ROW_NUMBER() OVER");
    expect(quoteSql).toContain("PARTITION BY q.trade_date");
    expect(quoteSql).not.toContain("WITH chosen");
    expect(quoteSql).not.toContain("NOT d.is_backup");
    expect(quoteSql).toContain("d.is_enabled");
  });

  it("get_index_valuation uses real snapshot columns and dedupes weekly/daily series", async () => {
    const today = new Date().toISOString().slice(0, 10);
    const start = new Date(Date.parse(`${today}T00:00:00Z`) - 365 * 86_400_000)
      .toISOString()
      .slice(0, 10);
    hoisted.query.mockImplementation(async (sql: unknown, values?: unknown[]) => {
      const text = String(sql);
      if (text.includes("public.bp_source_policy")) {
        return values?.[0] === "index_master"
          ? { rows: [{ ok: 1 }] }
          : { rows: [{ source: "pingan_index" }] };
      }
      if (text.includes("public.bp_index_alias")) return { rows: [] };
      if (text.includes("public.bp_index_master")) {
        return {
          rows: [
            {
              index_code: "000300",
              name: "沪深300",
              short_name: "沪深300",
              market: "CN",
              index_type: "规模",
              publisher: "中证",
              base_date: "2004-12-31",
              status: "active",
            },
          ],
        };
      }
      if (text.includes("public.bp_index_valuation_latest")) {
        return {
          rows: [
            {
              calc_src: "pingan_index",
              trade_date: "2026-12-25",
              pe_ttm: 13.1,
              pb: 1.36,
              dividend_yield_ttm: 2.82,
              roe_ttm: 9.4,
              erp: 1.2833,
              close_price: 3902.84,
              price_trade_date: "2026-12-25",
              coverage_start: "2021-11-19",
              updated_at: "2026-12-27T11:55:50.000Z",
            },
          ],
        };
      }
      if (text.includes("public.bp_index_percentile")) {
        return {
          rows: [
            {
              metric: "pe_ttm",
              window_key: "5y",
              as_of_date: "2026-12-25",
              pct: 67.26,
              mean: null,
              p20: null,
              p50: null,
              p80: null,
              sample_size: 1567,
            },
          ],
        };
      }
      if (text.includes("public.bp_index_valuation_series")) {
        return { rows: [{ trade_date: "2026-12-25", value: 13.1 }] };
      }
      return { rows: [] };
    });
    const res = (await executeMcpTool("get_index_valuation", {
      index_code: "000300",
      metric: "pe_ttm",
      window: "5y",
      start_date: start,
      end_date: today,
      limit: 10,
    })) as {
      latest: Record<string, unknown>;
      series: Array<{ trade_date: string; value: number }>;
    };
    const calls = hoisted.query.mock.calls.map((call) => String(call[0]));
    const latestSql = calls.find((text) => text.includes("public.bp_index_valuation_latest"));
    const seriesSql = calls.find((text) => text.includes("public.bp_index_valuation_series"));
    expect(latestSql).toBeDefined();
    expect(latestSql).not.toContain("pe_static");
    expect(latestSql).not.toContain("dividend_yield_lyr");
    expect(seriesSql).toBeDefined();
    expect(seriesSql).toContain("ROW_NUMBER() OVER");
    expect(seriesSql).toContain("ORDER BY is_weekly ASC");
    expect(seriesSql).not.toContain("is_weekly = false");
    expect(res.latest).toMatchObject({ calc_src: "pingan_index", pe_ttm: 13.1, roe_ttm: 9.4 });
    expect(res.latest).not.toHaveProperty("pe_static");
    expect(res.series).toEqual([{ trade_date: "2026-12-25", value: 13.1 }]);
  });
});

describe("MCP pure helpers", () => {
  it("clamps quote date window to max 3 years (1095 days)", () => {
    const clamped = clampDateWindow3Y("2015-01-01", "2026-12-23");
    expect(clamped.end).toBe("2026-12-23");
    const diffDays =
      (Date.parse(`${clamped.end}T00:00:00Z`) -
        Date.parse(`${clamped.start}T00:00:00Z`)) /
      86_400_000;
    expect(diffDays).toBe(1095);
  });

  it("computes sample annualized volatility and beta", () => {
    const asset = Array.from({ length: 80 }, (_, i) => ({
      date: `2026-01-${String((i % 28) + 1).padStart(2, "0")}_${i}`,
      close: 100 * Math.pow(1.001 + (i % 2 === 0 ? 0.01 : -0.008), 1) * (1 + i * 0.002),
    }));
    const bench = asset.map((p, i) => ({
      date: p.date,
      close: 4000 * (1 + i * 0.0015),
    }));
    const res = computeSampleVolAndBeta(asset, bench, 60);
    expect(res.obs).toBe(60);
    expect(res.vol_ann_pct).not.toBeNull();
    expect(res.beta).not.toBeNull();
  });
});
