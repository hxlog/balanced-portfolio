import type { MetadataRoute } from "next";

const SITE_URL = (process.env.BP_SITE_URL || "https://xushilu.com").replace(/\/$/, "");

export default function robots(): MetadataRoute.Robots {
  return {
    rules: [
      {
        userAgent: "*",
        allow: [
          "/",
          "/index-valuation",
          "/index-valuation/",
          "/crypto",
          "/cffex",
          "/macro",
          "/methodology",
          "/mcp",
          "/assets",
          "/data-health",
          "/data-dictionary",
        ],
        disallow: ["/admin", "/api/", "/builder", "/dashboard"],
      },
    ],
    sitemap: `${SITE_URL}/sitemap.xml`,
    host: SITE_URL,
  };
}
