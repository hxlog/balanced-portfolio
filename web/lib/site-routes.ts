export interface StaticSitemapRoute {
  path: string;
  priority: number;
  freq: "daily" | "weekly" | "monthly";
}

/**
 * 站点地图的静态路由（规范路径）。重定向占位页不收录。
 * 公开只读页：/assets（资产池）、/data-health（数据健康）、/data-dictionary（数据字典）。
 */
export const SITE_STATIC_ROUTES: readonly StaticSitemapRoute[] = [
  { path: "/", priority: 1, freq: "weekly" },
  { path: "/index-valuation", priority: 0.9, freq: "daily" },
  { path: "/dashboard", priority: 0.8, freq: "weekly" },
  { path: "/builder", priority: 0.7, freq: "monthly" },
  { path: "/cffex", priority: 0.8, freq: "daily" },
  { path: "/otc-derivatives-pricing", priority: 0.6, freq: "monthly" },
  { path: "/macro", priority: 0.7, freq: "weekly" },
  { path: "/crypto", priority: 0.7, freq: "weekly" },
  { path: "/methodology", priority: 0.5, freq: "monthly" },
  { path: "/mcp", priority: 0.4, freq: "monthly" },
  { path: "/assets", priority: 0.4, freq: "monthly" },
  { path: "/data-health", priority: 0.4, freq: "daily" },
  { path: "/data-dictionary", priority: 0.4, freq: "monthly" },
];
