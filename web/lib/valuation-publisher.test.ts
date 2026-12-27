import { describe, expect, it } from "vitest";
import {
  isTrackingVerified,
  mapValuationDetail,
  sanitizeMethodologyUrl,
} from "./valuation-detail-api-map";

function basePayload(overrides: Record<string, unknown> = {}) {
  return {
    index_code: "000300",
    name: "沪深300",
    index_type: "宽基",
    trade_date: "2026-11-27",
    close_price: 4000,
    percentiles: [],
    tracker_funds: [],
    risk: {},
    ...overrides,
  };
}

function fund(overrides: Record<string, unknown> = {}) {
  return {
    fund_code: "SH510300",
    name: "沪深300ETF",
    fund_scale: 1.2e10,
    fund_scale_as_of: "2026-11-26",
    benchmark: "沪深300",
    benchmark_basis: "人民币计价，含分红再投资",
    tracking_status: "ok",
    tracking_samples: 242,
    tracking_start: "2025-11-27",
    tracking_end: "2026-11-27",
    tracking_error_1y: 0.3143,
    info_ratio_1y: 1.25,
    ...overrides,
  };
}

describe("sanitizeMethodologyUrl", () => {
  it.each([
    "https://www.csindex.com.cn/csindex-home/indexInfo/000300.pdf",
    "https://www.cnindex.com.cn/docs/1234.pdf",
    "https://www.sse.com.cn/market/sseindex/detail/123.pdf",
    "https://www.szse.cn/api/report/ShowReport/123.pdf",
    "https://static.csindex.com.cn/docs/method.PDF",
  ])("允许官方 https PDF：%s", (url) => {
    expect(sanitizeMethodologyUrl(url)).toBe(url);
  });

  it.each([
    "https://evil.example/method.pdf",
    "https://www.csindex.com.cn.evil.example/method.pdf",
    "https://evilcsindex.com.cn/method.pdf",
    "http://www.csindex.com.cn/method.pdf",
    "https://user:pass@www.csindex.com.cn/method.pdf",
    "https://www.csindex.com.cn:8443/method.pdf",
    "https://www.csindex.com.cn:443/method.pdf",
    "javascript:alert(1)",
    "//www.csindex.com.cn/method.pdf",
    "https://www.csindex.com.cn/method.html",
    "https://www.csindex.com.cn/",
    "https://www.csindex.com.cn\\@evil.example/method.pdf",
  ])("拒绝不可信链接：%s", (url) => {
    expect(sanitizeMethodologyUrl(url)).toBeNull();
  });

  it("拒绝非字符串与空值", () => {
    expect(sanitizeMethodologyUrl(null)).toBeNull();
    expect(sanitizeMethodologyUrl("")).toBeNull();
    expect(sanitizeMethodologyUrl(123)).toBeNull();
  });
});

describe("mapValuationDetail 编制方法", () => {
  it("映射摘要、核验时间，并只保留安全 PDF 链接", () => {
    const url = "https://www.csindex.com.cn/csindex-home/indexInfo/000300.pdf";
    const detail = mapValuationDetail(
      basePayload({
        methodology_summary: "样本空间为沪深市场证券，按自由流通市值加权。",
        methodology_url: url,
        methodology_checked_at: "2026-11-27T08:00:00+08:00",
      }),
    )!;
    expect(detail.methodology_summary).toContain("样本空间");
    expect(detail.methodology_url).toBe(url);
    expect(detail.methodology_checked_at).toBe("2026-11-27T08:00:00+08:00");
  });

  it("不可信 URL 映射为 null，不伪造或修正链接", () => {
    const detail = mapValuationDetail(
      basePayload({ methodology_url: "https://evil.example/method.pdf" }),
    )!;
    expect(detail.methodology_url).toBeNull();
  });
});

describe("跟踪误差 / 信息比率门禁", () => {
  it("仅 tracking_status=ok 且 tracking_samples>0 时保留 TE 与信息比率", () => {
    const detail = mapValuationDetail(basePayload({ tracker_funds: [fund()] }))!;
    const mapped = detail.tracker_funds[0];
    expect(mapped.tracking_error_1y!).toBeCloseTo(0.3143);
    expect(mapped.info_ratio_1y!).toBeCloseTo(1.25);
    expect(mapped.tracking_status).toBe("ok");
    expect(mapped.tracking_samples).toBe(242);
    expect(mapped.tracking_start).toBe("2025-11-27");
    expect(mapped.tracking_end).toBe("2026-11-27");
    expect(mapped.benchmark).toBe("沪深300");
    expect(mapped.benchmark_basis).toBe("人民币计价，含分红再投资");
    expect(mapped.fund_scale_as_of).toBe("2026-11-26");
  });

  const gatingCases: Array<[string, Record<string, unknown>]> = [
    ["状态非 ok", { tracking_status: "insufficient" }],
    ["样本为 0", { tracking_samples: 0 }],
    ["样本缺失", { tracking_samples: null }],
    ["状态缺失", { tracking_status: null }],
    ["样本为负", { tracking_samples: -1 }],
  ];

  it.each(gatingCases)("%s 时即使 TE/信息比率非空也隐藏", (_label, overrides) => {
    const detail = mapValuationDetail(
      basePayload({ tracker_funds: [fund(overrides)] }),
    )!;
    const mapped = detail.tracker_funds[0];
    expect(mapped.tracking_error_1y).toBeNull();
    expect(mapped.info_ratio_1y).toBeNull();
    expect(isTrackingVerified(mapped)).toBe(false);
  });

  it("兼容字符串样本数，但必须为正整数样本", () => {
    const detail = mapValuationDetail(
      basePayload({ tracker_funds: [fund({ tracking_samples: "12" })] }),
    )!;
    const mapped = detail.tracker_funds[0];
    expect(mapped.tracking_samples).toBe(12);
    expect(mapped.tracking_error_1y!).toBeCloseTo(0.3143);
    expect(isTrackingVerified(mapped)).toBe(true);
  });
});
