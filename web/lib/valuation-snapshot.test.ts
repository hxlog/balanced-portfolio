import { afterEach, describe, expect, it, vi } from "vitest";
import {
  BAND_INDEX_OPTIONS,
  DEFAULT_BAND_INDEX,
  DEFAULT_MVI_OVERLAY_INDEX,
  MVI_OVERLAY_INDEX_OPTIONS,
  PROXY_CODES,
  deriveProxyCards,
  fetchBandHistories,
  fetchIndexHistory,
  fetchIndexSnapshot,
  fetchMvi,
  fetchMviOverlay,
  mapIndexSnapshot,
  mapMviOverlay,
  mapMviPayload,
} from "./valuation-snapshot";

interface MockResponse {
  status: number;
  body: unknown;
}

function stubFetch(handler: (url: string) => MockResponse | null) {
  const fn = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    const result = handler(url);
    if (!result) return new Response("not found", { status: 404 });
    return new Response(JSON.stringify(result.body), {
      status: result.status,
      headers: { "content-type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

function rawRow(code: string, overrides: Record<string, unknown> = {}) {
  return {
    index_code: code,
    name: "指数" + code,
    index_type: "宽基",
    publisher: "中证指数",
    market: "CSI",
    has_etf: true,
    has_valuation: true,
    trade_date: "2026-11-27",
    close_price: 4016.29,
    change_pct: -0.68,
    change_52w_pct: -14.58,
    position_52w_pct: 62.5,
    pe_ttm: 13.4,
    pe_percentile: 42.1,
    pb: 1.38,
    pb_percentile: 38.2,
    dividend_yield_ttm: 3.2,
    dividend_percentile: 61.0,
    erp: 5.1,
    erp_percentile: 55.0,
    roe_ttm: 10.3,
    fund_aum: 1.2e11,
    fund_count: 24,
    quote_status: "ok",
    quote_lag_days: 0,
    ...overrides,
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("mapIndexSnapshot", () => {
  it("映射新快照接口的 rows/meta（复用 mapIndexRow 口径）", () => {
    const snapshot = mapIndexSnapshot({
      data: [rawRow("000300"), rawRow("000985", { pe_percentile: null })],
      meta: { as_of: "2026-11-27", rows: 2, updated_at: "2026-11-27T21:10:00+08:00" },
    });
    expect(snapshot).not.toBeNull();
    expect(snapshot!.source).toBe("v1");
    expect(snapshot!.rows).toHaveLength(2);
    const row = snapshot!.rows[0];
    expect(row.index_code).toBe("000300");
    expect(row.close).toBeCloseTo(4016.29);
    expect(row.category).toBe("宽基");
    expect(row.pe_percentile).toBeCloseTo(42.1);
    expect(row.dividend_percentile).toBeCloseTo(61);
    expect(snapshot!.asOf).toBe("2026-11-27");
    expect(snapshot!.updatedAt).toBe("2026-11-27T21:10:00+08:00");
    expect(snapshot!.rows[1].pe_percentile).toBeNull();
  });

  it("旧接口（legacy）同样映射并标记来源", () => {
    const snapshot = mapIndexSnapshot({ data: [rawRow("000300")] }, "legacy");
    expect(snapshot!.source).toBe("legacy");
    expect(snapshot!.rows[0].name).toBe("指数000300");
  });

  it("非法/空响应返回 null", () => {
    expect(mapIndexSnapshot(null)).toBeNull();
    expect(mapIndexSnapshot({ data: [] })).toBeNull();
    expect(mapIndexSnapshot({ data: "oops" })).toBeNull();
  });
});

describe("估值页面受限 BFF", () => {
  it("同源快照只发一次，保留行情日期和固定三年 PE/PB 分位", async () => {
    const requests = stubFetch((url) =>
      url === "/api/bff/valuation/snapshot?window=5y"
        ? { status: 200, body: { data: [rawRow("000300", {
            price_trade_date: "2026-11-26", pe_percentile_3y: 0, pb_percentile_3y: 71.8,
          })] } }
        : null,
    );
    const snapshot = await fetchIndexSnapshot({ window: "5y", metric: "pb" });
    expect(snapshot?.rows[0]).toMatchObject({
      price_trade_date: "2026-11-26", pe_percentile_3y: 0, pb_percentile_3y: 71.8,
    });
    expect(requests).toHaveBeenCalledTimes(1);
  });

  it("快照、估值带、MVI 失败时不会绕过同源 BFF 或降级到未审核数据", async () => {
    const requests = stubFetch(() => null);
    await expect(fetchIndexSnapshot({ window: "5y", metric: "pb" })).resolves.toBeNull();
    await expect(fetchBandHistories("000300", "5y")).resolves.toEqual({});
    await expect(fetchMvi()).resolves.toBeNull();
    expect(requests).toHaveBeenCalledTimes(3);
    for (const call of requests.mock.calls) expect(String(call[0])).toMatch(/^\/api\/bff\/valuation\//);
  });

  it("一次请求四个指标，零值不丢失，同日收盘不向前填充", async () => {
    const requests = stubFetch((url) => url === "/api/bff/valuation/000300/bands?window=3y" ? {
      status: 200,
      body: {
        data: {
          series: [
            { trade_date: "2026-11-25", pe_ttm: 11.1, pb: 1, erp: 0, close: 4000, dividend_yield_ttm: 0 },
            { trade_date: "2026-11-26", pe_ttm: 12, pb: null, erp: -1, close: null, dividend_yield_ttm: 1.2 },
          ],
          stats: { pb: { pct: 42, sample_size: 155 } },
        },
        meta: { index_code: "000300", window: "3y", truncated: true },
      },
    } : null);
    const histories = await fetchBandHistories("000300", "3y");
    expect(requests).toHaveBeenCalledTimes(1);
    expect(Object.keys(histories).sort()).toEqual(["dividend_yield_ttm", "erp", "pb", "pe_ttm"]);
    expect(histories.erp?.series).toEqual([
      { trade_date: "2026-11-25", value: 0, close: 4000 },
      { trade_date: "2026-11-26", value: -1, close: null },
    ]);
    expect(histories.pb?.stats?.pct).toBe(42);
    expect(histories.pb?.series).toHaveLength(1);
    expect(histories.pb?.truncated).toBe(true);
  });

  it("数据源与请求窗口不匹配时拒绝渲染", async () => {
    stubFetch(() => ({ status: 200, body: {
      data: { series: [{ trade_date: "2026-11-25", pb: 1.4, value: 1.4, close: 4000 }] },
      meta: { index_code: "000300", window: "5y" },
    } }));
    expect(await fetchIndexHistory("000300", "pb", "1y")).toBeNull();
  });
});

describe("公开 MVI 按方法版本审核", () => {
  const latest = { as_of: "2026-12-24", mvi: 0, valuation_score: 71, risk_score: 10, method_version: "daily_3", regime: "R" };
  const validation = {
    passed: true, method_version: "daily_3", benchmark: "000985", n: 311,
    horizon_days: 252, rank_ic: 0.19, icir: 0.61, as_of: "2026-12-25",
  };
  const data = { latest, history: [latest], validation };
  const overlay = { index_code: "000985", name: "中证全指", series: [
    { trade_date: "2026-12-24", close: 4200.1 }, { trade_date: "2026-12-26", close: 0 },
  ] };

  it("日频通过检验后展示最新值和历史，保留零分和真实风险分", async () => {
    const requests = stubFetch((url) => url === "/api/bff/valuation/mvi?range=3y" ? { status: 200, body: { data } } : null);
    const result = await fetchMvi("3y");
    expect(result?.latest).toMatchObject(latest);
    expect(result?.validation).toMatchObject(validation);
    expect(result?.history[0]).toMatchObject({ mvi: 0, risk: 10 });
    expect(requests).toHaveBeenCalledTimes(1);
  });

  it("未通过、缺失、版本错配、旧周频与无效 IC 全部隐藏", () => {
    for (const bad of [
      null, { data: [latest] }, { latest, history: [latest] },
      { data: { ...data, validation: { ...validation, passed: false } } },
      { data: { ...data, validation: { ...validation, rank_ic: null } } },
      { data: { ...data, validation: { ...validation, horizon_days: 21 } } },
      { data: { ...data, latest: { ...latest, mvi: null } } },
      { data: { ...data, history: [{ ...latest, method_version: "old" }] } },
    ]) {
      expect(mapMviPayload(bad)).toBeNull();
    }
    expect(mapMviOverlay({ data: { overlay, mvi: [latest] } })).toBeNull();
  });

  it("已发布的同版本收盘序列才允许叠加，缺行情不补零", async () => {
    stubFetch((url) => url.includes("/api/bff/valuation/mvi?") && url.includes("index=000985")
      ? { status: 200, body: { data: { ...data, overlay } } } : null);
    const result = await fetchMviOverlay("000985");
    expect(result?.series).toEqual([{ date: "2026-12-24", close: 4200.1 }]);
    expect(result?.mvi[0].mvi).toBe(0);
    expect(mapMviOverlay({ data: { ...data, overlay: { ...overlay, missing: true, series: [] } } })?.missing).toBe(true);
  });

  it("透传 v2 研究证据字段（IC 表 / 稳定性 / PIT 口径），不伪造缺失字段", () => {
    const latestV2 = { ...latest, method_version: "mvi_daily_v2" };
    const v2 = {
      latest: latestV2,
      history: [{ ...latestV2, as_of: "2026-12-24" }],
      validation: {
        ...validation,
        method_version: "mvi_daily_v2",
        val_rank_ic: -0.419,
        risk_rank_ic: -0.487,
        risk_mdd_rank_ic: 0.306,
        mvi_rank_ic: 0.464,
        val_icir: -0.86,
        risk_icir: -1.62,
        mvi_icir: 1.03,
        mvi_t_stat: 3.725,
        p_value: 0.0029,
        blocks: 13,
        block_sign_consistency: 0.769,
        pit_basis: "vendor_backfilled_history",
        pit_complete: false,
        lookahead_free: true,
        stability: {
          early: { mvi_mean_ic: 0.512, blocks: 7 },
          recent: { mvi_mean_ic: 0.409, blocks: 6 },
          split_year: 2021,
        },
        weights: { mvi_valuation_weight: 0.7, mvi_risk_weight: 0.3 },
      },
    };
    const parsed = mapMviPayload({ data: v2 });
    expect(parsed?.validation).toMatchObject({
      val_rank_ic: -0.419,
      risk_mdd_rank_ic: 0.306,
      blocks: 13,
      block_sign_consistency: 0.769,
      pit_basis: "vendor_backfilled_history",
      pit_complete: false,
      lookahead_free: true,
      stability: { early: { mvi_mean_ic: 0.512, blocks: 7 }, split_year: 2021 },
      weights: { mvi_valuation_weight: 0.7, mvi_risk_weight: 0.3 },
    });
    // 旧证据（无 v2 字段）仍可发布，缺失字段保持 undefined（渲染端显示 —）。
    const legacy = mapMviPayload({ data });
    expect(legacy?.validation.val_rank_ic).toBeUndefined();
  });
});

describe("deriveProxyCards", () => {
  it("按固定顺序从快照行推导 5 张宽基卡，缺行自动跳过", () => {
    const rows = [
      mapRow("000300"),
      mapRow("000905"),
      mapRow("000016"),
      mapRow("000510"),
      mapRow("000852"),
    ];
    const cards = deriveProxyCards(rows, "5y");
    expect(cards.map((card) => card.index_code)).toEqual([...PROXY_CODES]);
    expect(cards[0].window).toBe("5y");
    expect(cards[0].pe).toBeCloseTo(13.4);
  });

  it("指标选择器常量符合产品定义", () => {
    expect(BAND_INDEX_OPTIONS.map((item) => item.code)).toEqual(["000300", "000510", "000016", "000985"]);
    expect(DEFAULT_BAND_INDEX).toBe("000300");
    // 默认 000300：000985 无可用点位历史，默认打开会命中「数据建设中」。
    expect(MVI_OVERLAY_INDEX_OPTIONS.map((item) => item.code)).toEqual(["000300", "000510", "000016", "000985"]);
    expect(DEFAULT_MVI_OVERLAY_INDEX).toBe("000300");
  });
});

function mapRow(code: string) {
  return mapIndexSnapshot({ data: [rawRow(code)] })!.rows[0];
}
