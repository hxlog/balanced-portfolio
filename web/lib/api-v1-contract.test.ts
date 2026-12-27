import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { decideProxyRoute, isNextOwnedApi } from "./proxy-routing";

/**
 * 契约测试：docs/API.md §3 端点总览中记录的每个 /api/v1 端点都必须
 * 1) 在 Next 网关下解析为 Next-owned（不得被网关 404）；
 * 2) 有对应的 Next Route Handler 文件且只导出 GET（只读端点）；
 * 3) 文档表格与预期集合一致（防文档遗漏/拼写漂移）。
 */
const DOC_PATH = path.resolve(process.cwd(), "..", "docs", "API.md");
const DOC_TEXT = fs.readFileSync(DOC_PATH, "utf8");
const DOCUMENTED_V1_ENDPOINTS = Array.from(
  DOC_TEXT.matchAll(/^\|\s*GET\s*\|\s*`(\/api\/v1\/[^`]+)`\s*\|/gm),
  (match) => match[1],
);

const EXPECTED_ENDPOINTS = [
  "/api/v1/market/daily",
  "/api/v1/index/valuation",
  "/api/v1/index/percentile",
  "/api/v1/index/detail",
  "/api/v1/market/bond-yield",
  "/api/v1/market/last",
  "/api/v1/market/history",
  "/api/v1/market/fx",
  "/api/v1/fund/nav",
  "/api/v1/market/risk",
  "/api/v1/market/mvi",
  "/api/v1/market/mvi/overlay",
  "/api/v1/valuation/indices",
  "/api/v1/valuation/{code}/history",
  "/api/v1/market/data-freshness",
  "/api/v1/market/data-health",
];

function routeFileFor(endpoint: string): string {
  let rel = endpoint.replace(/^\/api\/v1\//, "");
  if (rel === "valuation/{code}/history") rel = "valuation/[code]/history";
  return path.resolve(process.cwd(), "app", "api", "v1", rel, "route.ts");
}

describe("docs/API.md v1 endpoint table ↔ Next gateway contract", () => {
  it("parses the documented table and matches the expected endpoint set", () => {
    expect(DOCUMENTED_V1_ENDPOINTS.length).toBeGreaterThanOrEqual(EXPECTED_ENDPOINTS.length);
    expect(new Set(DOCUMENTED_V1_ENDPOINTS)).toEqual(new Set(EXPECTED_ENDPOINTS));
  });

  it.each(EXPECTED_ENDPOINTS)("%s is Next-owned, routed and backed by a GET-only route handler", (endpoint) => {
    const probePath = endpoint.replace("{code}", "000300");
    expect(isNextOwnedApi(probePath)).toBe(true);
    expect(
      decideProxyRoute({ method: "GET", pathname: probePath, headers: new Headers() }),
    ).toEqual({ kind: "next-owned" });

    const file = routeFileFor(endpoint);
    expect(fs.existsSync(file), `missing route handler ${file}`).toBe(true);
    const source = fs.readFileSync(file, "utf8");
    expect(source).toMatch(/export\s+(async\s+function\s+GET|const\s+GET|function\s+GET)\b/);
    expect(source).not.toMatch(
      /export\s+(async\s+function\s+(POST|PUT|PATCH|DELETE)|const\s+(POST|PUT|PATCH|DELETE))\b/,
    );
  });

  it("still denies undocumented /api/v1 paths", () => {
    expect(
      decideProxyRoute({ method: "GET", pathname: "/api/v1/market/unknown", headers: new Headers() }),
    ).toMatchObject({ kind: "deny", status: 404 });
    expect(isNextOwnedApi("/api/v1/market/unknown")).toBe(false);
    // 网关将 Next-owned 路径整体交给 Next；未注册的方法由 Route Handler 返回 405（Next 默认行为）。
    expect(
      decideProxyRoute({ method: "POST", pathname: "/api/v1/market/daily", headers: new Headers() }),
    ).toEqual({ kind: "next-owned" });
  });
});
