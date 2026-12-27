const nextConfig = {
  partialPrefetching: true,
  cacheComponents: true,
  reactStrictMode: true,
  devIndicators: false,
  async headers() {
    // 基线安全响应头（全站；CSP 仅限制嵌入/表单目标，不约束脚本/样式/图表内联，避免破坏 Next/ECharts）。
    const common = [
      { key: "X-Content-Type-Options", value: "nosniff" },
      { key: "X-Frame-Options", value: "SAMEORIGIN" },
      { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
      { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
      {
        key: "Content-Security-Policy",
        value: "frame-ancestors 'self'; base-uri 'self'; form-action 'self'",
      },
    ];
    return [
      { source: "/(.*)", headers: common },
      {
        source: "/api/(.*)",
        headers: [
          ...common,
          { key: "Cache-Control", value: "no-store" },
        ],
      },
    ];
  },
  async redirects() {
    return [
      // 指数估值规范路径为 /index-valuation（2026-12-27 确认）；旧 /valuation 永久跳转。
      {
        source: "/valuation",
        destination: "/index-valuation",
        permanent: true,
      },
      {
        source: "/valuation/:path+",
        destination: "/index-valuation/:path+",
        permanent: true,
      },
      // 旧加密合约页已并入 /crypto；旧 OTC 路径统一到 /otc-derivatives-pricing（308）。
      { source: "/crypto-futures", destination: "/crypto", permanent: true },
      { source: "/otc-pricing", destination: "/otc-derivatives-pricing", permanent: true },
    ];
  },
};

export default nextConfig;
