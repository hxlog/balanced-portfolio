import { describe, expect, it } from "vitest";
import { NAV_LINKS, buildNavLinks, isActiveNavLink } from "./nav-links";
import { SITE_STATIC_ROUTES } from "./site-routes";

describe("public site routes registry", () => {
  it("has no duplicate paths and every path is canonical", () => {
    const paths = SITE_STATIC_ROUTES.map((r) => r.path);
    expect(new Set(paths).size).toBe(paths.length);
    for (const p of paths) {
      expect(p.startsWith("/")).toBe(true);
      expect(p === "/" || !p.endsWith("/")).toBe(true);
    }
  });

  it("registers the public read-only data pages in both nav and sitemap", () => {
    const paths = new Set(SITE_STATIC_ROUTES.map((r) => r.path));
    for (const p of ["/assets", "/data-health", "/data-dictionary"]) {
      expect(paths.has(p)).toBe(true);
    }
    const hrefs = new Set<string>(NAV_LINKS.map((l) => l.href));
    expect(hrefs.has("/assets")).toBe(true);
    expect(hrefs.has("/data-health")).toBe(true);
    expect(hrefs.has("/data-dictionary")).toBe(true);
  });

  it("keeps every nav link inside the sitemap route set", () => {
    const paths = new Set(SITE_STATIC_ROUTES.map((r) => r.path));
    for (const link of NAV_LINKS) {
      expect(paths.has(link.href)).toBe(true);
    }
  });

  it("highlights the active public data page", () => {
    expect(isActiveNavLink("/assets", "/assets")).toBe(true);
    expect(isActiveNavLink("/data-health", "/data-health")).toBe(true);
    expect(isActiveNavLink("/data-dictionary/foo", "/data-dictionary")).toBe(true);
    expect(isActiveNavLink("/builder", "/assets")).toBe(false);
  });

  it("appends admin links only for the matching scopes", () => {
    expect(buildNavLinks({}).map((l) => l.href)).not.toContain("/admin/assets");
    expect(
      buildNavLinks({ canManageAssets: true }).map((l) => l.href),
    ).toContain("/admin/assets");
    expect(
      buildNavLinks({ isSuperAdmin: true }).map((l) => l.href),
    ).toContain("/admin/users");
  });
});
