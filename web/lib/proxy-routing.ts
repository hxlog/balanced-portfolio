export interface HeaderReader {
  get(name: string): string | null;
}

export interface RoutingRequest {
  method: string;
  pathname: string;
  headers: HeaderReader;
}

export type ProxyRouteDecision =
  | { kind: "next" }
  | { kind: "next-owned" }
  | { kind: "mcp-api" }
  | { kind: "well-known"; target: string }
  | { kind: "fastapi"; public: boolean }
  | { kind: "deny"; status: number; error: string; allow?: string[] };

export type FastApiAccess =
  | { ok: true; public: boolean }
  | { ok: false; status: 404 | 405; allow?: string[] };

const WELL_KNOWN_REWRITES = new Map<string, string>([
  ["/.well-known/oauth-protected-resource/mcp", "/well-known/mcp-resource"],
  ["/.well-known/oauth-protected-resource", "/well-known/mcp-resource"],
  ["/.well-known/oauth-authorization-server", "/well-known/auth-server"],
]);

export function wellKnownRewritePath(pathname: string): string | null {
  return WELL_KNOWN_REWRITES.get(pathname) ?? null;
}

const BAD_PATH_PERCENT = /%(?:2e|2f|5c|00|25)/i;
const CONTROL_CHARS = /[\u0000-\u001f\u007f]/;

export function isSafePathname(pathname: string): boolean {
  if (typeof pathname !== "string" || pathname.length === 0 || pathname.length > 1024) {
    return false;
  }
  if (
    !pathname.startsWith("/") ||
    pathname.includes("//") ||
    pathname.includes("\\") ||
    pathname.includes("?") ||
    pathname.includes("#")
  ) {
    return false;
  }
  if (CONTROL_CHARS.test(pathname)) return false;
  if (/%(?![0-9A-Fa-f]{2})/.test(pathname)) return false;
  if (BAD_PATH_PERCENT.test(pathname)) return false;

  let decoded: string;
  try {
    decoded = decodeURIComponent(pathname);
  } catch {
    return false;
  }
  if (CONTROL_CHARS.test(decoded) || decoded.includes("\\") || decoded.includes("//")) {
    return false;
  }
  return !decoded.split("/").some((segment) => segment === "." || segment === "..");
}

export function isSafeSearch(search: string): boolean {
  if (!search) return true;
  if (!search.startsWith("?") || search.length > 4096) return false;
  if (CONTROL_CHARS.test(search)) return false;
  if (/%(?![0-9A-Fa-f]{2})/.test(search)) return false;
  return !/%(?:00|0a|0d)/i.test(search);
}

export function isMcpProtocolRequest(
  request: Pick<RoutingRequest, "method" | "headers">,
): boolean {
  const method = request.method.toUpperCase();
  if (method !== "GET" && method !== "HEAD") return true;
  if (request.headers.get("mcp-protocol-version") !== null) return true;

  const auth = (request.headers.get("authorization") || "").trim();
  if (/^bearer\s+\S+/i.test(auth)) return true;

  const accept = (request.headers.get("accept") || "").toLowerCase();
  const wantsJsonOrSse =
    accept.includes("application/json") || accept.includes("text/event-stream");
  const wantsHtml = accept.includes("text/html");
  return wantsJsonOrSse && !wantsHtml;
}

const NEXT_V1_PATHS = new Set([
  "/api/v1/index/detail",
  "/api/v1/index/percentile",
  "/api/v1/index/valuation",
  "/api/v1/market/bond-yield",
  "/api/v1/market/daily",
  "/api/v1/market/data-freshness",
  "/api/v1/market/data-health",
  "/api/v1/market/mvi",
  "/api/v1/market/mvi/overlay",
  "/api/v1/market/risk",
  "/api/v1/valuation/indices",
  // 这 4 个端点由 Next 路由透明转发内网 FastAPI（web/lib/bff/v1-proxy.ts），
  // 让 docs/API.md 记录的全部 /api/v1 端点在 Next 网关下可达。
  "/api/v1/market/last",
  "/api/v1/market/history",
  "/api/v1/market/fx",
  "/api/v1/fund/nav",
]);

export function isNextOwnedApi(pathname: string): boolean {
  if (
    pathname === "/api/bff" ||
    pathname.startsWith("/api/bff/") ||
    pathname === "/api/session" ||
    pathname.startsWith("/api/session/") ||
    pathname === "/api/auth/github" ||
    pathname.startsWith("/api/auth/github/") ||
    pathname === "/api/mcp" ||
    pathname.startsWith("/api/mcp/") ||
    pathname === "/api/revalidate" ||
    pathname.startsWith("/api/revalidate/")
  ) {
    return true;
  }
  if (NEXT_V1_PATHS.has(pathname)) return true;
  return /^\/api\/v1\/valuation\/[^/]{1,64}\/history$/.test(pathname);
}

interface FastApiRule {
  readonly pattern: RegExp;
  readonly methods: ReadonlySet<string>;
  readonly public?: boolean;
}

function m(...methods: string[]): ReadonlySet<string> {
  return new Set(methods.map((method) => method.toUpperCase()));
}

const FASTAPI_RULES: readonly FastApiRule[] = [
  { pattern: /^\/api\/health$/, methods: m("GET", "HEAD"), public: true },
  { pattern: /^\/api\/assets$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/assets\/unified$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/coverage\/preview$/, methods: m("POST") },

  { pattern: /^\/api\/portfolios$/, methods: m("GET", "HEAD", "POST") },
  { pattern: /^\/api\/portfolios\/order$/, methods: m("PATCH") },
  { pattern: /^\/api\/portfolios\/demo$/, methods: m("GET", "HEAD") },
  {
    pattern: /^\/api\/portfolios\/[0-9]{1,12}$/,
    methods: m("GET", "HEAD", "PUT", "DELETE"),
  },
  { pattern: /^\/api\/portfolios\/[0-9]{1,12}\/meta$/, methods: m("PATCH") },
  { pattern: /^\/api\/portfolios\/[0-9]{1,12}\/demo$/, methods: m("PATCH") },
  { pattern: /^\/api\/portfolios\/[0-9]{1,12}\/status$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/portfolios\/[0-9]{1,12}\/result$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/portfolios\/[0-9]{1,12}\/recompute$/, methods: m("POST") },
  { pattern: /^\/api\/portfolios\/[0-9]{1,12}\/copy$/, methods: m("POST") },

  { pattern: /^\/api\/tasks\/[A-Za-z0-9_-]{1,64}$/, methods: m("GET", "HEAD") },

  { pattern: /^\/api\/otc\/underlyings$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/otc\/calendar$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/otc\/calendar\/refresh$/, methods: m("POST") },
  { pattern: /^\/api\/otc\/observation-dates$/, methods: m("POST") },
  { pattern: /^\/api\/otc\/volatility$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/otc\/vol-suggest$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/otc\/spot$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/quotes\/latest$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/otc\/price$/, methods: m("POST") },
  {
    pattern: /^\/api\/otc\/tasks\/[A-Za-z0-9_-]{1,64}$/,
    methods: m("GET", "HEAD"),
  },
  { pattern: /^\/api\/otc\/deals$/, methods: m("GET", "HEAD", "POST") },
  { pattern: /^\/api\/otc\/deals\/order$/, methods: m("PATCH") },
  {
    pattern: /^\/api\/otc\/deals\/[0-9]{1,12}$/,
    methods: m("GET", "HEAD", "PUT", "DELETE"),
  },
  { pattern: /^\/api\/otc\/deals\/[0-9]{1,12}\/example$/, methods: m("PATCH") },
  { pattern: /^\/api\/otc\/deals\/[0-9]{1,12}\/reprice$/, methods: m("POST") },

  { pattern: /^\/api\/auth\/me$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/auth\/change-password$/, methods: m("POST") },
  { pattern: /^\/api\/auth\/2fa\/setup$/, methods: m("POST") },
  { pattern: /^\/api\/auth\/2fa\/verify$/, methods: m("POST") },
  { pattern: /^\/api\/auth\/2fa\/disable$/, methods: m("POST") },

  { pattern: /^\/api\/admin\/api-tokens$/, methods: m("GET", "HEAD", "POST") },
  {
    pattern: /^\/api\/admin\/api-tokens\/[0-9a-fA-F-]{1,36}$/,
    methods: m("DELETE"),
  },
  { pattern: /^\/api\/admin\/users$/, methods: m("GET", "HEAD", "POST") },
  { pattern: /^\/api\/admin\/users\/[^/]{1,320}$/, methods: m("PATCH", "DELETE") },
  { pattern: /^\/api\/admin\/data-sources$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/admin\/assets$/, methods: m("GET", "HEAD", "POST") },
  { pattern: /^\/api\/admin\/assets\/portfolio-refs$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/admin\/assets\/refresh-status$/, methods: m("POST") },
  { pattern: /^\/api\/admin\/assets\/sync-all$/, methods: m("POST") },
  {
    pattern: /^\/api\/admin\/assets\/[^/]{1,120}\/[^/]{1,120}$/,
    methods: m("PATCH", "DELETE"),
  },
  {
    pattern: /^\/api\/admin\/assets\/[^/]{1,120}\/[^/]{1,120}\/probe$/,
    methods: m("POST"),
  },
  {
    pattern: /^\/api\/admin\/assets\/[^/]{1,120}\/[^/]{1,120}\/sync$/,
    methods: m("POST"),
  },
  {
    pattern: /^\/api\/admin\/assets\/[^/]{1,120}\/[^/]{1,120}\/selectable$/,
    methods: m("PATCH"),
  },
  { pattern: /^\/api\/admin\/portfolios\/enqueue-ready$/, methods: m("POST") },
  { pattern: /^\/api\/admin\/portfolios\/recompute-all$/, methods: m("POST") },
  { pattern: /^\/api\/admin\/data-health\/overview$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/admin\/data-health\/runs$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/admin\/data-health\/sources$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/admin\/data-health\/issues$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/admin\/data-health\/replay$/, methods: m("POST") },

  { pattern: /^\/api\/data-health\/summary$/, methods: m("GET", "HEAD") },

  { pattern: /^\/api\/stocks\/search$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/stocks\/industries$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/basket\/optimize$/, methods: m("POST") },
  { pattern: /^\/api\/basket\/backtest$/, methods: m("POST") },
  { pattern: /^\/api\/baskets$/, methods: m("GET", "HEAD", "POST") },
  {
    pattern: /^\/api\/baskets\/[0-9]{1,12}$/,
    methods: m("GET", "HEAD", "PATCH", "DELETE"),
  },
  { pattern: /^\/api\/baskets\/[0-9]{1,12}\/copy$/, methods: m("POST") },
  { pattern: /^\/api\/baskets\/[0-9]{1,12}\/recompute$/, methods: m("POST") },

  { pattern: /^\/api\/valuation\/snapshot$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/valuation\/published-mvi$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/valuation\/overview$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/valuation\/indices$/, methods: m("GET", "HEAD") },
  { pattern: /^\/api\/valuation\/funds\/compare$/, methods: m("GET", "HEAD") },
  {
    pattern: /^\/api\/valuation\/[A-Za-z0-9_-]{1,32}\/benchmark-stats$/,
    methods: m("GET", "HEAD"),
  },
  {
    pattern: /^\/api\/valuation\/[A-Za-z0-9_-]{1,32}\/bands$/,
    methods: m("GET", "HEAD"),
  },
  {
    pattern: /^\/api\/valuation\/[A-Za-z0-9_-]{1,32}\/history$/,
    methods: m("GET", "HEAD"),
  },
  {
    pattern: /^\/api\/valuation\/[A-Za-z0-9_-]{1,32}$/,
    methods: m("GET", "HEAD"),
  },
];

export function evaluateFastApiAccess(
  method: string,
  pathname: string,
): FastApiAccess {
  const upper = method.toUpperCase();
  const rule = FASTAPI_RULES.find((candidate) => candidate.pattern.test(pathname));
  if (!rule) return { ok: false, status: 404 };
  if (!rule.methods.has(upper)) {
    return { ok: false, status: 405, allow: [...rule.methods].sort() };
  }
  return { ok: true, public: rule.public === true };
}

export function decideProxyRoute(request: RoutingRequest): ProxyRouteDecision {
  const method = request.method.toUpperCase();
  const { pathname } = request;

  if (!isSafePathname(pathname)) {
    return { kind: "deny", status: 400, error: "Bad Request" };
  }

  const wellKnown = wellKnownRewritePath(pathname);
  if (wellKnown) {
    if (method === "GET" || method === "HEAD") {
      return { kind: "well-known", target: wellKnown };
    }
    return {
      kind: "deny",
      status: 405,
      error: "Method Not Allowed",
      allow: ["GET", "HEAD"],
    };
  }

  if (pathname === "/mcp") {
    return isMcpProtocolRequest(request) ? { kind: "mcp-api" } : { kind: "next" };
  }

  if (isNextOwnedApi(pathname)) return { kind: "next-owned" };

  if (pathname === "/api" || pathname.startsWith("/api/")) {
    if (pathname.startsWith("/api/v1/")) {
      return { kind: "deny", status: 404, error: "Not Found" };
    }
    const access = evaluateFastApiAccess(method, pathname);
    if (!access.ok) {
      return {
        kind: "deny",
        status: access.status,
        error: access.status === 405 ? "Method Not Allowed" : "Not Found",
        ...(access.allow ? { allow: access.allow } : {}),
      };
    }
    return { kind: "fastapi", public: access.public };
  }

  return { kind: "next" };
}

const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);

export function requiresSameOriginMutation(method: string, pathname: string): boolean {
  if (SAFE_METHODS.has(method.toUpperCase())) return false;
  if (
    pathname === "/mcp" ||
    pathname.startsWith("/mcp/") ||
    pathname === "/api/mcp" ||
    pathname.startsWith("/api/mcp/") ||
    pathname === "/oauth" ||
    pathname.startsWith("/oauth/") ||
    pathname === "/api/auth/github" ||
    pathname.startsWith("/api/auth/github/") ||
    pathname === "/.well-known" ||
    pathname.startsWith("/.well-known/") ||
    pathname === "/well-known" ||
    pathname.startsWith("/well-known/")
  ) {
    return false;
  }
  // 后端内部失效回调（X-Internal-Token，无 Origin/Referer）：服务端调用不是浏览器跨站请求，
  // 且路由自身校验内部令牌；不豁免会在生产被同源守卫 403，缓存失效静默退化到 TTL。
  if (
    pathname === "/api/revalidate/crypto" ||
    pathname === "/api/revalidate/valuation"
  ) {
    return false;
  }
  return pathname === "/api" || pathname.startsWith("/api/");
}

const LOOPBACK_HOSTNAMES = new Set(["127.0.0.1", "localhost", "[::1]", "::1"]);

export function resolveTrustedApiBase(
  raw: string | null | undefined = process.env.BP_API_BASE,
): string | null {
  const candidate = raw?.trim() ? raw.trim() : "http://127.0.0.1:8000";
  let url: URL;
  try {
    url = new URL(candidate);
  } catch {
    return null;
  }
  if (url.protocol !== "http:") return null;
  if (url.username || url.password) return null;
  if (!LOOPBACK_HOSTNAMES.has(url.hostname.toLowerCase())) return null;
  if (url.pathname !== "/" || url.search || url.hash || url.port === "0") return null;
  return url.origin;
}

export function buildFastApiUrl(
  base: string,
  pathname: string,
  search: string,
): URL | null {
  const trustedBase = resolveTrustedApiBase(base);
  if (!trustedBase || !isSafePathname(pathname) || !isSafeSearch(search)) return null;
  try {
    const url = new URL(`${pathname}${search}`, trustedBase);
    return url.origin === trustedBase ? url : null;
  } catch {
    return null;
  }
}

export interface SanitizeForwardOptions {
  internalSecret?: string | null;
}

const SKIPPED_HEADER_PREFIXES = [
  "x-internal-",
  "x-forwarded-",
  "x-auth-request-",
  "x-middleware-",
];

const SKIPPED_HEADERS = new Set([
  "host",
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
  "forwarded",
  "x-real-ip",
  "x-remote-user",
  "x-remote-addr",
  "x-client-ip",
  "x-cluster-client-ip",
  "x-original-url",
  "x-original-host",
  "x-rewrite-url",
  "x-user-id",
  "x-user",
  "x-email",
  "x-role",
  "x-roles",
  "x-admin",
  "x-authenticated-user",
  "x-api-token",
  "x-bp-api-token",
  "x-bp-internal-secret",
  "x-mcp-token",
  "x-envoy-external-address",
  "x-host",
  "true-client-ip",
  "cf-connecting-ip",
]);

export function sanitizeForwardHeaders(
  source: Headers,
  options: SanitizeForwardOptions = {},
): Headers {
  const out = new Headers();
  source.forEach((value, rawName) => {
    const name = rawName.toLowerCase();
    if (name === "authorization") {
      const trimmed = value.trim();
      if (/^bearer\s+\S+$/i.test(trimmed)) out.set("authorization", trimmed);
      return;
    }
    if (SKIPPED_HEADERS.has(name)) return;
    if (SKIPPED_HEADER_PREFIXES.some((prefix) => name.startsWith(prefix))) return;
    out.set(rawName, value);
  });

  const secret = options.internalSecret?.trim();
  if (secret) out.set("x-internal-secret", secret);
  return out;
}
