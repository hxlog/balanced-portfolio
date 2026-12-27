export interface SiteNavLink {
  href: string;
  label: string;
}

/** 公共主页面的唯一导航注册表（含公开只读的资产池 / 数据健康 / 数据字典）。 */
export const NAV_LINKS = [
  { href: "/index-valuation", label: "估值" },
  { href: "/dashboard", label: "组合" },
  { href: "/builder", label: "构建" },
  { href: "/cffex", label: "期货" },
  { href: "/otc-derivatives-pricing", label: "场外" },
  { href: "/macro", label: "宏观" },
  { href: "/crypto", label: "加密" },
  { href: "/assets", label: "资产池" },
  { href: "/data-health", label: "数据健康" },
  { href: "/data-dictionary", label: "数据字典" },
  { href: "/methodology", label: "方法" },
  { href: "/mcp", label: "MCP" },
] as const satisfies readonly SiteNavLink[];

export const ADMIN_NAV_LINKS = {
  assets: { href: "/admin/assets", label: "资产管理" },
  users: { href: "/admin/users", label: "用户管理" },
} as const satisfies Record<string, SiteNavLink>;

export function buildNavLinks(
  scopes: { canManageAssets?: boolean; isSuperAdmin?: boolean } = {},
): SiteNavLink[] {
  const links: SiteNavLink[] = [...NAV_LINKS];
  if (scopes.canManageAssets) links.push(ADMIN_NAV_LINKS.assets);
  if (scopes.isSuperAdmin) links.push(ADMIN_NAV_LINKS.users);
  return links;
}

export function isActiveNavLink(pathname: string, href: string): boolean {
  if (pathname === href) return true;
  if (href === "/index-valuation" && pathname.startsWith("/index-valuation")) return true;
  if (href === "/dashboard" && pathname.startsWith("/dashboard")) return true;
  if (href === "/builder" && pathname.startsWith("/builder")) return true;
  if (
    href === "/otc-derivatives-pricing"
    && (pathname === "/otc-derivatives-pricing" || pathname === "/otc-pricing")
  ) {
    return true;
  }
  if (href === "/assets" && pathname.startsWith("/assets")) return true;
  if (href === "/data-health" && pathname.startsWith("/data-health")) return true;
  if (href === "/data-dictionary" && pathname.startsWith("/data-dictionary")) return true;
  if (href === "/admin/assets" && pathname.startsWith("/admin/assets")) return true;
  if (href === "/admin/users" && pathname.startsWith("/admin/users")) return true;
  return false;
}
