"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useTheme } from "next-themes";
import {
  Activity,
  AlertTriangle,
  Check,
  CheckCircle2,
  Clock,
  Copy,
  Database,
  ExternalLink,
  Github,
  KeyRound,
  Loader2,
  LogOut,
  Moon,
  Play,
  RefreshCw,
  ShieldCheck,
  Sun,
  Terminal,
  Trash2,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";

interface GitHubProfile {
  github_id: number;
  login: string;
  avatar_url: string | null;
  html_url: string | null;
  github_created_at: string;
  account_age_days: number;
  public_repos: number;
  recent_public_events: number;
  is_eligible: boolean;
  eligibility_reason: string | null;
  last_checked_at?: string | null;
}

interface SessionInfo {
  github_id: number;
  login: string;
  exp: number;
  issued_at: number | null;
  session_id: string | null;
  verified: boolean;
  signed?: boolean;
}

interface QuotaInfo {
  date: string;
  used: number;
  limit: number;
  remaining: number;
}

interface McpWindowUsage {
  used: number;
  limit: number;
  remaining: number;
  resetAt: string;
  resetEpoch: number;
  recoverAt: string;
  recoverEpoch: number;
}

interface McpKindUsage {
  canCall: boolean;
  reason: string | null;
  retryAfter: number;
  nextEligibleAt: string;
  nextEligibleEpoch: number;
}

interface McpUsageInfo extends McpKindUsage {
  githubId: number;
  subjectKey: string;
  serverTime: string;
  serverEpoch: number;
  serverEpochMs: number;
  limits: {
    tool: { perSecond: number; perMinute: number; perDay: number };
    protocol: { perSecond: number; perMinute: number };
    concurrent: number;
  };
  tool: McpKindUsage & {
    second: McpWindowUsage;
    minute: McpWindowUsage;
    day: McpWindowUsage & { date: string };
  };
  protocol: McpKindUsage & {
    second: McpWindowUsage;
    minute: McpWindowUsage;
  };
  concurrency: {
    active: number;
    limit: number;
    remaining: number;
    earliestExpiresAt: string | null;
    earliestExpireEpoch: number | null;
    recoverAt: string;
    recoverEpoch: number;
  };
}

interface McpTokenItem {
  token_id: string;
  name: string;
  prefix: string;
  scopes: string[];
  daily_quota: number;
  expires_at?: string | null;
  is_expired?: boolean;
  is_active?: boolean;
  last_used_at: string | null;
  revoked_at: string | null;
  created_at: string;
}

interface MeResponse {
  authenticated: boolean;
  configured: boolean;
  user: GitHubProfile | null;
  session?: SessionInfo | null;
  quota: QuotaInfo | null;
  usage: McpUsageInfo | null;
  tokens: McpTokenItem[];
  error?: string;
}

interface ToolTemplate {
  family: string;
  name: string;
  label: string;
  args: Record<string, unknown>;
}

interface ToolMeta {
  ok: boolean;
  status: number;
  latencyMs: number;
  dailyRemaining: string | null;
  rateRemaining: string | null;
  retryAfter: string | null;
}

const LOGIN_HREF = "/api/auth/github/login?returnTo=%2Fmcp";
const AUTO_REFRESH_MS = 60_000;
const MAX_ACTIVE_TOKENS = 2;

const TOOL_TEMPLATES: ToolTemplate[] = [
  {
    family: "A 股股票",
    name: "search_a_shares",
    label: "搜索 A 股",
    args: { q: "600519", limit: 5 },
  },
  {
    family: "A 股股票",
    name: "get_a_share_quotes",
    label: "A 股日线行情",
    args: { symbol: "600519", adjust: "bfq", limit: 30 },
  },
  {
    family: "A 股股票",
    name: "get_a_share_risk",
    label: "A 股波动率与 Beta",
    args: { symbol: "600519", window: 252 },
  },
  {
    family: "指数与估值",
    name: "search_indices",
    label: "检索指数及最新估值",
    args: { q: "沪深300", only_with_valuation: true, limit: 5 },
  },
  {
    family: "指数与估值",
    name: "get_index_valuation",
    label: "指数估值历史与分位",
    args: { index_code: "000300", metric: "pe_ttm", window: "5y", limit: 60 },
  },
  {
    family: "公募基金",
    name: "search_mutual_funds",
    label: "检索公募基金 / ETF",
    args: { q: "沪深300", is_etf: true, limit: 5 },
  },
  {
    family: "公募基金",
    name: "get_fund_nav_and_risk",
    label: "基金净值与跟踪误差",
    args: { fund_code: "510300", limit: 60 },
  },
  {
    family: "指数与估值",
    name: "get_market_mvi",
    label: "日频 MVI 与检验证据",
    args: { days: 90 },
  },
  {
    family: "指数与估值",
    name: "get_index_levels",
    label: "指数日线点位",
    args: { index_code: "000300", limit: 60 },
  },
  {
    family: "公募基金 / ETF",
    name: "search_etfs",
    label: "检索 ETF / LOF",
    args: { q: "沪深300", limit: 5 },
  },
  {
    family: "公募基金 / ETF",
    name: "get_etf_quotes",
    label: "ETF 日线行情",
    args: { etf_code: "510300", adjust: "bfq", limit: 60 },
  },
  {
    family: "股指期货",
    name: "get_cffex_futures",
    label: "股指期货合约日线",
    args: { contract: "IF2606", limit: 60 },
  },
  {
    family: "股指期货",
    name: "get_cffex_basis",
    label: "股指期货基差",
    args: { variety: "IF", limit: 60 },
  },
  {
    family: "宏观利率",
    name: "get_macro_rates",
    label: "宏观利率 / 利差曲线",
    args: { series_code: "cn_10y_yield", limit: 60 },
  },
];

function formatShanghaiDateTime(
  iso: string | null | undefined,
  withSeconds = false,
): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (!Number.isFinite(date.getTime())) return "—";
  try {
    return new Intl.DateTimeFormat("zh-CN", {
      timeZone: "Asia/Shanghai",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      ...(withSeconds ? { second: "2-digit" as const } : {}),
      hour12: false,
    }).format(date);
  } catch {
    return "—";
  }
}

function formatShanghaiClock(iso: string | null | undefined, withSeconds = false): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (!Number.isFinite(date.getTime())) return "—";
  try {
    return new Intl.DateTimeFormat("zh-CN", {
      timeZone: "Asia/Shanghai",
      hour: "2-digit",
      minute: "2-digit",
      ...(withSeconds ? { second: "2-digit" as const } : {}),
      hour12: false,
    }).format(date);
  } catch {
    return "—";
  }
}

function formatDuration(ms: number): string {
  if (!Number.isFinite(ms) || ms <= 0) return "0 秒";
  const total = Math.ceil(ms / 1000);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  const parts: string[] = [];
  if (hours > 0) parts.push(`${hours} 小时`);
  if (minutes > 0) parts.push(`${minutes} 分`);
  if (seconds > 0 || parts.length === 0) parts.push(`${seconds} 秒`);
  return parts.join(" ");
}

function reasonLabel(reason: string | null | undefined): string {
  switch (reason) {
    case "second":
      return "每秒滚动窗口已满";
    case "minute":
      return "每分钟滚动窗口已满";
    case "day":
      return "当日配额已用尽";
    case "concurrent":
      return "并发请求数已达上限";
    default:
      return reason || "无";
  }
}

function tokenIsActive(token: McpTokenItem): boolean {
  if (typeof token.is_active === "boolean") return token.is_active;
  if (token.revoked_at) return false;
  if (token.expires_at) {
    const expires = Date.parse(token.expires_at);
    if (Number.isFinite(expires) && expires <= Date.now()) return false;
  }
  return true;
}

function tokenIsExpired(token: McpTokenItem): boolean {
  if (typeof token.is_expired === "boolean") return token.is_expired;
  if (!token.expires_at) return false;
  const expires = Date.parse(token.expires_at);
  return Number.isFinite(expires) && expires <= Date.now();
}

function safeProfileHref(profile: GitHubProfile | null | undefined): string | null {
  if (!profile) return null;
  const raw = profile.html_url;
  if (raw) {
    try {
      const url = new URL(raw);
      if (url.protocol === "https:" && url.hostname.toLowerCase() === "github.com") {
        return url.toString();
      }
    } catch {
      /* ignore */
    }
  }
  return `https://github.com/${encodeURIComponent(profile.login)}`;
}

export function CopyBlock({
  code,
  title,
  label = "复制",
  wrap = false,
  className = "",
}: {
  code: string;
  title?: string;
  label?: string;
  wrap?: boolean;
  className?: string;
}) {
  const [status, setStatus] = useState<"idle" | "copied" | "error">("idle");
  const resetTimer = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (resetTimer.current) window.clearTimeout(resetTimer.current);
    };
  }, []);

  const handleCopy = async () => {
    if (resetTimer.current) window.clearTimeout(resetTimer.current);
    try {
      if (!navigator.clipboard?.writeText) {
        throw new Error("clipboard_unavailable");
      }
      await navigator.clipboard.writeText(code);
      setStatus("copied");
    } catch {
      setStatus("error");
    }
    resetTimer.current = window.setTimeout(() => setStatus("idle"), 2200);
  };

  return (
    <div
      className={`min-w-0 overflow-hidden rounded-lg border border-border bg-bg-subtle ${className}`}
    >
      <div className="flex flex-col gap-2 border-b border-border/70 px-3 py-2 sm:flex-row sm:items-center sm:justify-between">
        <span className="text-xs font-medium text-muted-foreground">
          {title ?? "命令 / 配置"}
        </span>
        <div className="flex shrink-0 items-center gap-2">
          <span
            className="text-[11px] text-muted-foreground"
            aria-live="polite"
          >
            {status === "copied"
              ? "已复制"
              : status === "error"
                ? "复制失败，请手动选择"
                : ""}
          </span>
          <Button
            type="button"
            size="sm"
            variant="outline"
            className="h-7 shrink-0 gap-1.5 text-xs"
            onClick={() => void handleCopy()}
            aria-label={`${label}${title ? `：${title}` : ""}`}
          >
            {status === "copied" ? (
              <Check className="size-3.5 text-teal-600 dark:text-teal-400" />
            ) : (
              <Copy className="size-3.5" />
            )}
            {status === "copied" ? "已复制" : label}
          </Button>
        </div>
      </div>
      <pre
        className={`max-w-full overflow-x-auto p-3 font-mono text-xs leading-relaxed text-foreground ${
          wrap ? "whitespace-pre-wrap break-words" : "whitespace-pre"
        }`}
      >
        <code>{code}</code>
      </pre>
    </div>
  );
}

function MeterBar({
  label,
  used,
  limit,
  hint,
  icon,
  tone = "sky",
}: {
  label: string;
  used: number;
  limit: number;
  hint?: ReactNode;
  icon?: ReactNode;
  tone?: "sky" | "teal";
}) {
  const safeLimit = Math.max(1, limit);
  const clampedUsed = Math.max(0, Math.min(used, safeLimit));
  const pct = Math.round((clampedUsed / safeLimit) * 100);
  const barClass = tone === "teal" ? "bg-primary/60" : "bg-primary";
  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between gap-2 text-xs">
        <span className="flex items-center gap-1.5 font-medium text-foreground">
          {icon}
          {label}
        </span>
        <span className="font-mono tabular-nums text-muted-foreground">
          {used} / {limit}
        </span>
      </div>
      <div
        className="h-2 overflow-hidden rounded-full bg-muted"
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={safeLimit}
        aria-valuenow={clampedUsed}
      >
        <div
          className={`h-full rounded-full transition-[width] duration-300 ${barClass}`}
          style={{ width: `${pct}%` }}
        />
      </div>
      {hint ? (
        <div className="text-[11px] leading-relaxed text-muted-foreground">
          {hint}
        </div>
      ) : null}
    </div>
  );
}

export function McpPortalClient() {
  const { resolvedTheme, setTheme } = useTheme();
  const [themeMounted, setThemeMounted] = useState(false);

  const [me, setMe] = useState<MeResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [lastUpdatedMs, setLastUpdatedMs] = useState<number | null>(null);
  const [oauthMessage, setOauthMessage] = useState<string | null>(null);

  const [isVisible, setIsVisible] = useState(true);
  const [nowMs, setNowMs] = useState(0);

  const [tokenName, setTokenName] = useState("Research Agent");
  const [creating, setCreating] = useState(false);
  const [revokingId, setRevokingId] = useState<string | null>(null);
  const [loggingOut, setLoggingOut] = useState(false);
  const [newPlainToken, setNewPlainToken] = useState<string | null>(null);
  const [newPlainTokenId, setNewPlainTokenId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [needsRelogin, setNeedsRelogin] = useState(false);

  const [selectedTool, setSelectedTool] = useState(TOOL_TEMPLATES[4]?.name ?? "get_index_valuation");
  const [toolArgsText, setToolArgsText] = useState(
    JSON.stringify(TOOL_TEMPLATES[4]?.args ?? {}, null, 2),
  );
  const [testerToken, setTesterToken] = useState("");
  const [runningTool, setRunningTool] = useState(false);
  const [toolOutput, setToolOutput] = useState<string | null>(null);
  const [toolError, setToolError] = useState<string | null>(null);
  const [toolMeta, setToolMeta] = useState<ToolMeta | null>(null);

  const mountedRef = useRef(true);
  const inflightRef = useRef<AbortController | null>(null);
  const serverOffsetRef = useRef(0);
  const wasVisibleRef = useRef(true);

  const loadMe = useCallback(async (options?: { silent?: boolean }) => {
    inflightRef.current?.abort();
    const controller = new AbortController();
    inflightRef.current = controller;
    let timedOut = false;
    const timeoutId = window.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, 15_000);

    if (!options?.silent) setRefreshing(true);
    setLoadError(null);

    try {
      const res = await fetch("/api/auth/github/me", {
        method: "GET",
        cache: "no-store",
        credentials: "same-origin",
        headers: { Accept: "application/json" },
        signal: controller.signal,
      });
      if (!res.ok) {
        if (mountedRef.current && inflightRef.current === controller) {
          setLoadError("无法获取登录状态，请稍后重试");
        }
        return;
      }
      const data = (await res.json()) as MeResponse;
      if (
        !mountedRef.current ||
        inflightRef.current !== controller ||
        controller.signal.aborted
      ) {
        return;
      }
      serverOffsetRef.current = data.usage
        ? data.usage.serverEpochMs - Date.now()
        : 0;
      setMe(data);
      setLoadError(null);
      setLastUpdatedMs(Date.now());
      setNowMs(Date.now());
    } catch {
      if (!mountedRef.current || inflightRef.current !== controller) return;
      if (timedOut) {
        setLoadError("状态刷新超时，请稍后重试");
      } else if (!controller.signal.aborted) {
        setLoadError("无法获取登录状态，请稍后重试");
      }
    } finally {
      window.clearTimeout(timeoutId);
      if (inflightRef.current === controller) {
        inflightRef.current = null;
        if (mountedRef.current) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    void loadMe();
    return () => {
      mountedRef.current = false;
      inflightRef.current?.abort();
    };
  }, [loadMe]);

  useEffect(() => {
    setThemeMounted(true);
  }, []);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const err = params.get("oauth_error");
    const eligible = params.get("eligible");
    const messages: Record<string, string> = {
      state_invalid: "登录请求已过期或校验失败，请重新发起 GitHub 登录。",
      oauth_failed: "GitHub 登录未完成，请稍后重试。",
      config_missing: "服务端尚未配置 GitHub 登录，请联系站点管理员。",
      account_type: "仅支持 GitHub 个人账号（User 类型），当前账号未通过登录校验。",
    };
    if (err) {
      setOauthMessage(messages[err] ?? "GitHub 登录未完成，请重新尝试。");
    }
    if (eligible === "0") {
      setOauthMessage(
        (prev) =>
          prev ?? "已登录，但当前 GitHub 账号暂不符合 MCP 接入资格，下方会显示具体原因。",
      );
    }
    if (err || eligible === "0") {
      params.delete("oauth_error");
      params.delete("eligible");
      const query = params.toString();
      window.history.replaceState(
        null,
        "",
        `${window.location.pathname}${query ? `?${query}` : ""}${window.location.hash}`,
      );
    }
  }, []);

  useEffect(() => {
    const updateVisibility = () => {
      setIsVisible(document.visibilityState === "visible");
    };
    updateVisibility();
    document.addEventListener("visibilitychange", updateVisibility);
    return () => document.removeEventListener("visibilitychange", updateVisibility);
  }, []);

  const authenticated = Boolean(me?.authenticated);

  useEffect(() => {
    const wasVisible = wasVisibleRef.current;
    wasVisibleRef.current = isVisible;
    if (isVisible && !wasVisible && authenticated) {
      void loadMe({ silent: true });
    }
  }, [isVisible, authenticated, loadMe]);

  useEffect(() => {
    if (!authenticated || !isVisible) return;
    setNowMs(Date.now());
    const id = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [authenticated, isVisible]);

  useEffect(() => {
    if (!authenticated || !isVisible) return;
    const id = window.setInterval(() => {
      void loadMe({ silent: true });
    }, AUTO_REFRESH_MS);
    return () => window.clearInterval(id);
  }, [authenticated, isVisible, loadMe]);

  const activeTokens = useMemo(
    () => (me?.tokens ?? []).filter(tokenIsActive),
    [me],
  );

  const usage = me?.usage ?? null;
  const clockNowMs =
    (nowMs > 0 ? nowMs : Date.now()) + serverOffsetRef.current;

  const dayResetMs = usage ? Date.parse(usage.tool.day.resetAt) : Number.NaN;
  const dayResetRemaining = Number.isFinite(dayResetMs)
    ? dayResetMs - clockNowMs
    : Number.NaN;
  const nextEligibleMs = usage ? Date.parse(usage.nextEligibleAt) : Number.NaN;
  const nextEligibleRemaining =
    Number.isFinite(nextEligibleMs) && !usage?.canCall
      ? nextEligibleMs - clockNowMs
      : 0;

  const currentReason = usage?.reason ?? usage?.tool.reason ?? null;

  const handleRefresh = () => {
    void loadMe();
  };

  const handleCreateToken = async () => {
    setActionError(null);
    setNeedsRelogin(false);
    setCreating(true);
    try {
      const name = tokenName.trim() || "Research Agent";
      const res = await fetch("/api/auth/github/tokens", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ name }),
      });
      const body = (await res.json().catch(() => ({}))) as {
        token?: { token_id?: string; plain_text?: string };
        error?: string;
      };
      if (!res.ok) {
        setActionError(body.error || "创建 Token 失败，请稍后重试");
        if (res.status === 401) setNeedsRelogin(true);
        return;
      }
      if (body.token?.plain_text) {
        setNewPlainToken(body.token.plain_text);
        setNewPlainTokenId(body.token.token_id ?? null);
        setTesterToken(body.token.plain_text);
      }
      await loadMe({ silent: true });
    } catch {
      setActionError("网络异常，创建 Token 失败");
    } finally {
      setCreating(false);
    }
  };

  const handleRevokeToken = async (tokenId: string) => {
    setActionError(null);
    setNeedsRelogin(false);
    setRevokingId(tokenId);
    try {
      const res = await fetch(
        `/api/auth/github/tokens?id=${encodeURIComponent(tokenId)}`,
        {
          method: "DELETE",
          credentials: "same-origin",
          headers: { Accept: "application/json" },
        },
      );
      const body = (await res.json().catch(() => ({}))) as { error?: string };
      if (!res.ok) {
        setActionError(body.error || "撤销 Token 失败，请稍后重试");
        if (res.status === 401) setNeedsRelogin(true);
        return;
      }
      if (newPlainTokenId === tokenId) {
        setNewPlainToken(null);
        setNewPlainTokenId(null);
      }
      await loadMe({ silent: true });
    } catch {
      setActionError("网络异常，撤销 Token 失败");
    } finally {
      setRevokingId(null);
    }
  };

  const handleLogout = async () => {
    setActionError(null);
    setLoggingOut(true);
    try {
      const res = await fetch("/api/auth/github/me", {
        method: "DELETE",
        credentials: "same-origin",
        headers: { Accept: "application/json" },
      });
      if (!res.ok) {
        const body = (await res.json().catch(() => ({}))) as { error?: string };
        setActionError(body.error || "退出失败，请稍后重试");
        return;
      }
      setNewPlainToken(null);
      setNewPlainTokenId(null);
      setTesterToken("");
      setToolOutput(null);
      setToolError(null);
      setToolMeta(null);
      setOauthMessage(null);
      await loadMe({ silent: true });
    } catch {
      setActionError("网络异常，退出失败");
    } finally {
      setLoggingOut(false);
    }
  };

  const handleSelectTool = (name: string) => {
    setSelectedTool(name);
    const template = TOOL_TEMPLATES.find((item) => item.name === name);
    if (template) setToolArgsText(JSON.stringify(template.args, null, 2));
  };

  const handleRunTool = async () => {
    setToolError(null);
    setToolOutput(null);
    setToolMeta(null);

    const token = testerToken.trim();
    if (!token) {
      setToolError("请先创建或粘贴 bp_mcp_ 开头的个人令牌。");
      return;
    }

    let rawArgs: unknown;
    try {
      rawArgs = JSON.parse(toolArgsText || "{}");
    } catch {
      setToolError("参数不是有效的 JSON。");
      return;
    }
    if (!rawArgs || typeof rawArgs !== "object" || Array.isArray(rawArgs)) {
      setToolError("参数 JSON 必须是一个对象。");
      return;
    }

    setRunningTool(true);
    const started = performance.now();
    const controller = new AbortController();
    let timedOut = false;
    const timeoutId = window.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, 30_000);

    try {
      const res = await fetch("/mcp", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          Authorization: `Bearer ${token}`,
        },
        signal: controller.signal,
        body: JSON.stringify({
          jsonrpc: "2.0",
          id: Date.now(),
          method: "tools/call",
          params: { name: selectedTool, arguments: rawArgs },
        }),
      });
      const elapsed = Math.round(performance.now() - started);
      const text = await res.text();
      let parsed: unknown = null;
      try {
        parsed = JSON.parse(text);
      } catch {
        parsed = null;
      }
      if (parsed === null) {
        setToolError("服务端返回了非 JSON 响应。");
        setToolOutput(text.slice(0, 4000));
      } else {
        setToolOutput(JSON.stringify(parsed, null, 2));
      }
      setToolMeta({
        ok: res.ok,
        status: res.status,
        latencyMs: elapsed,
        dailyRemaining: res.headers.get("X-Daily-Quota-Remaining"),
        rateRemaining: res.headers.get("X-RateLimit-Remaining"),
        retryAfter: res.headers.get("Retry-After"),
      });
      if (!res.ok) {
        setToolError("MCP 请求未成功，请查看响应与限流状态。");
      }
      if (me?.authenticated) {
        await loadMe({ silent: true });
      }
    } catch {
      if (timedOut) {
        setToolError("请求超时（30 秒），未完成 tools/call。");
      } else {
        setToolError("请求失败，请检查网络或令牌。");
      }
    } finally {
      window.clearTimeout(timeoutId);
      setRunningTool(false);
    }
  };

  const isDark = themeMounted && resolvedTheme === "dark";
  const profileHref = safeProfileHref(me?.user);

  return (
    <div className="space-y-5">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="space-y-1">
          <h2 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
            <Activity className="size-5 text-sky-600 dark:text-sky-400" />
            登录状态与实时用量
          </h2>
          <p className="max-w-2xl text-xs leading-relaxed text-muted-foreground">
            查看服务端验签身份、每日配额与滚动窗口用量。已登录且页面可见时每 60 秒自动刷新，
            页面隐藏时暂停；本地倒计时仅刷新显示，不发起网络请求。
          </p>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={handleRefresh}
            disabled={refreshing || loading}
            aria-label="刷新登录状态与用量"
          >
            <RefreshCw
              className={`mr-1.5 size-3.5 ${refreshing ? "animate-spin" : ""}`}
            />
            {refreshing ? "刷新中..." : "刷新状态"}
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => setTheme(isDark ? "light" : "dark")}
            aria-label="切换深浅色主题"
          >
            {themeMounted && isDark ? (
              <Sun className="mr-1.5 size-3.5" />
            ) : (
              <Moon className="mr-1.5 size-3.5" />
            )}
            主题
          </Button>
        </div>
      </div>

      {lastUpdatedMs ? (
        <p className="text-[11px] text-muted-foreground">
          最近刷新：{formatShanghaiDateTime(new Date(lastUpdatedMs).toISOString(), true)}（北京时间）
          {!authenticated ? " · 尚未登录 GitHub" : isVisible ? "" : " · 页面已隐藏，自动刷新已暂停"}
        </p>
      ) : null}

      {oauthMessage ? (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-4 py-3 text-sm text-amber-800 dark:text-amber-200"
        >
          <AlertTriangle className="mt-0.5 size-4 shrink-0" />
          <span>{oauthMessage}</span>
        </div>
      ) : null}

      {loadError ? (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive/40 bg-destructive/10 px-4 py-3 text-sm text-destructive"
        >
          <span className="flex items-center gap-2">
            <AlertTriangle className="size-4 shrink-0" />
            {loadError}
          </span>
          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={handleRefresh}
            disabled={refreshing}
          >
            重试
          </Button>
        </div>
      ) : null}

      {loading && !me ? (
        <Card>
          <CardContent className="flex items-center gap-3 py-8 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" />
            正在检查 GitHub 登录状态...
          </CardContent>
        </Card>
      ) : !me?.authenticated ? (
        <Card className="border-sky-500/20">
          <CardHeader className="pb-3">
            <CardTitle className="flex items-center gap-2 text-lg">
              <Github className="size-4 text-sky-600 dark:text-sky-400" />
              当前未登录 GitHub
            </CardTitle>
            <CardDescription>
              MCP 入口要求携带 Authorization: Bearer bp_mcp_* 个人令牌（不支持匿名调用）；请先使用
              GitHub 登录并完成资格校验，再创建令牌并查看个人实时用量。配额按 GitHub 账号计。
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
              <div className="rounded-lg border border-border bg-bg-subtle p-3">
                <div className="text-[11px] text-muted-foreground">每秒滚动</div>
                <div className="font-mono text-sm font-medium">2 次/秒</div>
              </div>
              <div className="rounded-lg border border-border bg-bg-subtle p-3">
                <div className="text-[11px] text-muted-foreground">每分钟滚动</div>
                <div className="font-mono text-sm font-medium">15 次/分钟</div>
              </div>
              <div className="rounded-lg border border-border bg-bg-subtle p-3">
                <div className="text-[11px] text-muted-foreground">每日配额</div>
                <div className="font-mono text-sm font-medium">100 次/日</div>
                <div className="text-[11px] text-muted-foreground">北京时间 00:00 重置</div>
              </div>
              <div className="rounded-lg border border-border bg-bg-subtle p-3">
                <div className="text-[11px] text-muted-foreground">最大并发</div>
                <div className="font-mono text-sm font-medium">2 并发</div>
              </div>
            </div>

            {me && !me.configured ? (
              <p className="rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-800 dark:text-amber-200">
                当前环境尚未配置 GitHub OAuth，请联系站点管理员启用后重试。
              </p>
            ) : null}

            <div className="flex flex-col gap-3 rounded-lg border border-dashed border-border p-4 sm:flex-row sm:items-center sm:justify-between">
              <div className="space-y-1">
                <div className="text-sm font-medium">使用 GitHub 登录以创建个人 MCP 令牌</div>
                <p className="text-xs leading-relaxed text-muted-foreground">
                  服务端仅校验 GitHub 公开身份与账号资历；登录不会授予网站管理员权限。
                  个人令牌最多 2 个有效、默认 90 天到期、可随时撤销，明文仅显示一次。
                </p>
              </div>
              {me && !me.configured ? (
                <Button type="button" disabled>
                  <Github className="mr-1.5 size-4" />
                  GitHub 登录暂不可用
                </Button>
              ) : (
                <Button asChild className="shrink-0">
                  <a href={LOGIN_HREF}>
                    <Github className="mr-1.5 size-4" />
                    使用 GitHub 登录
                  </a>
                </Button>
              )}
            </div>
          </CardContent>
        </Card>
      ) : (
        <>
          <Card className="border-sky-500/20">
            <CardContent className="flex flex-col gap-4 p-4 sm:flex-row sm:items-center sm:justify-between">
              <div className="flex min-w-0 items-start gap-3">
                {me.user?.avatar_url ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img
                    src={me.user.avatar_url}
                    alt={`${me.user.login} 的 GitHub 头像`}
                    className="size-11 shrink-0 rounded-full border border-border bg-muted object-cover"
                  />
                ) : (
                  <div className="flex size-11 shrink-0 items-center justify-center rounded-full bg-muted">
                    <Github className="size-5" />
                  </div>
                )}
                <div className="min-w-0 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    {profileHref ? (
                      <a
                        href={profileHref}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-1 text-sm font-semibold hover:underline"
                      >
                        @{me.user?.login}
                        <ExternalLink className="size-3 text-muted-foreground" />
                      </a>
                    ) : (
                      <span className="text-sm font-semibold">GitHub 用户</span>
                    )}
                    {me.user?.is_eligible ? (
                      <Badge className="gap-1 border-teal-500/30 bg-teal-500/15 text-teal-700 hover:bg-teal-500/20 dark:text-teal-300">
                        <CheckCircle2 className="size-3" />
                        已通过资格校验
                      </Badge>
                    ) : (
                      <Badge variant="destructive" className="gap-1">
                        <AlertTriangle className="size-3" />
                        暂未通过资格校验
                      </Badge>
                    )}
                    <Badge variant="outline" className="gap-1 text-[10px]">
                      <ShieldCheck className="size-3" />
                      服务端签名会话
                    </Badge>
                  </div>
                  <div className="text-xs text-muted-foreground">
                    注册 {me.user?.account_age_days ?? 0} 天 · 非 Fork 公开仓库{" "}
                    {me.user?.public_repos ?? 0} 个 · 近期有意义公开活动{" "}
                    {me.user?.recent_public_events ?? 0} 条
                  </div>
                  <div className="text-[11px] text-muted-foreground">
                    服务端验签身份：GitHub ID {me.session?.github_id ?? me.user?.github_id ?? "—"}
                    {me.session?.exp
                      ? ` · 会话到期 ${formatShanghaiDateTime(
                          new Date(me.session.exp * 1000).toISOString(),
                        )}（北京时间）`
                      : ""}
                    {me.user?.last_checked_at
                      ? ` · 资格最近校验 ${formatShanghaiDateTime(me.user.last_checked_at)}`
                      : ""}
                  </div>
                </div>
              </div>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => void handleLogout()}
                disabled={loggingOut}
                className="shrink-0 text-muted-foreground"
              >
                {loggingOut ? (
                  <Loader2 className="mr-1.5 size-3.5 animate-spin" />
                ) : (
                  <LogOut className="mr-1.5 size-3.5" />
                )}
                {loggingOut ? "退出中..." : "退出 GitHub"}
              </Button>
            </CardContent>
          </Card>

          {me.user && !me.user.is_eligible ? (
            <div
              role="alert"
              className="flex items-start gap-3 rounded-lg border border-destructive/40 bg-destructive/10 p-4 text-sm text-destructive"
            >
              <AlertTriangle className="mt-0.5 size-4 shrink-0" />
              <div className="space-y-1">
                <div className="font-medium">当前资格校验未通过</div>
                <p className="text-xs leading-relaxed">
                  {me.user.eligibility_reason ||
                    "GitHub 账号需为个人账号（User）、注册满 90 天，并具备非 Fork 公开仓库或有意义的公开活动。"}
                </p>
                <p className="text-xs leading-relaxed">
                  满足条件后请重新登录 GitHub 刷新资格校验；资格校验结果会持久化，并在签发令牌时再次复核。
                </p>
              </div>
            </div>
          ) : null}

          {usage ? (
            <Card className="border-teal-500/20">
              <CardHeader className="pb-3">
                <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
                  <div className="space-y-1">
                    <CardTitle className="flex items-center gap-2 text-lg">
                      <Activity className="size-4 text-teal-600 dark:text-teal-400" />
                      个人实时用量与限流
                    </CardTitle>
                    <CardDescription>
                      数据由服务端 <code className="font-mono">readMcpUsage</code> 返回；
                      每日配额按北京时间 00:00 重置，握手请求不消耗每日配额。
                    </CardDescription>
                  </div>
                  <div className="flex flex-wrap items-center gap-3 text-[11px] text-muted-foreground">
                    <span className="inline-flex items-center gap-1.5">
                      <span className="size-2 rounded-full bg-primary" />
                      主色进度 = 已用
                    </span>
                    <span className="inline-flex items-center gap-1.5">
                      <span className="size-2 rounded-full bg-primary/60" />
                      浅蓝 = 频率上限
                    </span>
                  </div>
                </div>
              </CardHeader>
              <CardContent className="space-y-5">
                <div className="grid gap-4 md:grid-cols-2">
                  <div className="space-y-4 rounded-lg border border-border p-4">
                    <MeterBar
                      label="每日配额（tools/call）"
                      used={usage.tool.day.used}
                      limit={usage.tool.day.limit}
                      icon={<Database className="size-3.5 text-sky-600 dark:text-sky-400" />}
                      hint={
                        <>
                          剩余 {usage.tool.day.remaining} 次 · 日期 {usage.tool.day.date}（北京时间）
                          {Number.isFinite(dayResetMs)
                            ? ` · 重置时间 ${formatShanghaiDateTime(usage.tool.day.resetAt)}，${formatDuration(dayResetRemaining)} 后`
                            : ""}
                        </>
                      }
                    />
                    <MeterBar
                      label="每秒滚动窗口"
                      used={usage.tool.second.used}
                      limit={usage.tool.second.limit}
                      icon={<Clock className="size-3.5 text-sky-600 dark:text-sky-400" />}
                      hint={`恢复时间 ${formatShanghaiClock(usage.tool.second.recoverAt, true)} · 滚动窗口满额自动恢复`}
                    />
                    <MeterBar
                      label="每分钟滚动窗口"
                      used={usage.tool.minute.used}
                      limit={usage.tool.minute.limit}
                      icon={<Clock className="size-3.5 text-teal-600 dark:text-teal-400" />}
                      tone="teal"
                      hint={`恢复时间 ${formatShanghaiClock(usage.tool.minute.recoverAt, true)} · 滚动窗口满额自动恢复`}
                    />
                  </div>

                  <div className="space-y-3 rounded-lg border border-border p-4">
                    <div className="flex items-center justify-between gap-2">
                      <span className="flex items-center gap-1.5 text-xs font-medium">
                        <ShieldCheck className="size-3.5 text-teal-600 dark:text-teal-400" />
                        并发与个人令牌
                      </span>
                      <span className="font-mono text-xs text-muted-foreground">
                        {usage.concurrency.active} / {usage.concurrency.limit}
                      </span>
                    </div>
                    <div
                      className="flex flex-wrap items-center gap-1.5"
                      role="img"
                      aria-label={`并发槽位已使用 ${usage.concurrency.active} / ${usage.concurrency.limit}`}
                    >
                      {Array.from({ length: Math.max(1, usage.concurrency.limit) }).map(
                        (_, index) => (
                          <span
                            key={index}
                            className={`size-3 rounded-full border ${
                              index < usage.concurrency.active
                                ? "border-sky-500 bg-sky-500"
                                : "border-border bg-muted"
                            }`}
                          />
                        ),
                      )}
                      <span className="ml-1 text-[11px] text-muted-foreground">
                        剩余并发 {usage.concurrency.remaining}
                      </span>
                    </div>
                    <div className="text-[11px] leading-relaxed text-muted-foreground">
                      活跃个人令牌：<strong className="text-foreground">{activeTokens.length} / {MAX_ACTIVE_TOKENS}</strong>
                      {" "}（最多 2 个有效令牌；过期或已撤销不计入活跃数）
                      {usage.concurrency.earliestExpiresAt
                        ? ` · 最早并发租约到期 ${formatShanghaiClock(usage.concurrency.earliestExpiresAt, true)}`
                        : ""}
                    </div>

                    <div
                      className={`space-y-2 rounded-lg border p-3 ${
                        usage.canCall
                          ? "border-teal-500/30 bg-teal-500/5"
                          : "border-amber-500/40 bg-amber-500/10"
                      }`}
                    >
                      <div className="flex items-center gap-2 text-sm font-medium">
                        {usage.canCall ? (
                          <CheckCircle2 className="size-4 text-teal-600 dark:text-teal-400" />
                        ) : (
                          <AlertTriangle className="size-4 text-amber-600 dark:text-amber-400" />
                        )}
                        {usage.canCall
                          ? "当前可调用"
                          : `当前限流原因：${reasonLabel(currentReason)}`}
                      </div>
                      <dl className="grid grid-cols-2 gap-x-3 gap-y-2 text-[11px]">
                        <div>
                          <dt className="text-muted-foreground">下次可调用</dt>
                          <dd className="font-mono">
                            {usage.canCall
                              ? "现在"
                              : `${formatShanghaiDateTime(usage.nextEligibleAt, true)}${
                                  Number.isFinite(nextEligibleMs)
                                    ? `（${formatDuration(nextEligibleRemaining)} 后）`
                                    : ""
                                }`}
                          </dd>
                        </div>
                        <div>
                          <dt className="text-muted-foreground">当前拒绝原因</dt>
                          <dd>{usage.canCall ? "无" : reasonLabel(currentReason)}</dd>
                        </div>
                        <div>
                          <dt className="text-muted-foreground">重试等待</dt>
                          <dd className="font-mono">
                            {usage.retryAfter > 0 ? `${usage.retryAfter} 秒` : "—"}
                          </dd>
                        </div>
                        <div>
                          <dt className="text-muted-foreground">协议握手窗口</dt>
                          <dd className="font-mono">
                            {usage.protocol.second.used}/{usage.limits.protocol.perSecond} 每秒 ·{" "}
                            {usage.protocol.minute.used}/{usage.limits.protocol.perMinute} 每分钟
                          </dd>
                        </div>
                      </dl>
                    </div>
                  </div>
                </div>

                <p className="text-[11px] leading-relaxed text-muted-foreground">
                  单 GitHub 账号所有有效个人令牌共享每日配额与滚动窗口；协议握手（initialize / tools/list）
                  单独按 {usage.limits.protocol.perSecond} 次/秒、{usage.limits.protocol.perMinute} 次/分钟限制，
                  不消耗每日 {usage.limits.tool.perDay} 次配额，最大并发 {usage.limits.concurrent}。
                </p>
              </CardContent>
            </Card>
          ) : me.quota ? (
            <Card>
              <CardContent className="space-y-2 p-4">
                <div className="text-sm font-medium">当日配额</div>
                <MeterBar
                  label={`北京时间 ${me.quota.date}`}
                  used={me.quota.used}
                  limit={me.quota.limit}
                  hint={`剩余 ${me.quota.remaining} 次`}
                />
              </CardContent>
            </Card>
          ) : null}

          <Card>
            <CardHeader className="pb-3">
              <CardTitle className="flex items-center gap-2 text-lg">
                <KeyRound className="size-4 text-sky-600 dark:text-sky-400" />
                个人 MCP 令牌
              </CardTitle>
              <CardDescription>
                每个 GitHub 账号最多保留 {MAX_ACTIVE_TOKENS} 个有效个人令牌；令牌 {MCP_TOKEN_TTL_DAYS_FOR_UI} 天到期，
                可随时撤销。明文仅在创建成功时显示一次，服务端仅保存哈希，不写日志。
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              {actionError ? (
                <div
                  role="alert"
                  className="flex flex-wrap items-center gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive"
                >
                  <AlertTriangle className="size-3.5 shrink-0" />
                  <span>{actionError}</span>
                  {needsRelogin ? (
                    <a
                      href={LOGIN_HREF}
                      className="font-medium underline underline-offset-2"
                    >
                      重新登录 GitHub
                    </a>
                  ) : null}
                </div>
              ) : null}

              <div className="flex flex-col gap-2 sm:flex-row">
                <Input
                  value={tokenName}
                  onChange={(event) => setTokenName(event.target.value)}
                  placeholder="令牌备注名称，如 Claude Code"
                  maxLength={60}
                  disabled={
                    creating ||
                    !me.user?.is_eligible ||
                    activeTokens.length >= MAX_ACTIVE_TOKENS
                  }
                  aria-label="个人 MCP 令牌名称"
                />
                <Button
                  type="button"
                  onClick={() => void handleCreateToken()}
                  disabled={
                    creating ||
                    !me.user?.is_eligible ||
                    activeTokens.length >= MAX_ACTIVE_TOKENS
                  }
                  className="shrink-0"
                >
                  {creating ? (
                    <Loader2 className="mr-1.5 size-3.5 animate-spin" />
                  ) : (
                    <KeyRound className="mr-1.5 size-3.5" />
                  )}
                  {creating
                    ? "生成中..."
                    : `生成 MCP Token（${activeTokens.length}/${MAX_ACTIVE_TOKENS}）`}
                </Button>
              </div>

              {!me.user?.is_eligible ? (
                <p className="text-xs text-muted-foreground">
                  当前账号未通过资格校验，暂不能签发个人令牌；请先满足上方列出的准入条件并重新登录刷新。
                </p>
              ) : activeTokens.length >= MAX_ACTIVE_TOKENS ? (
                <p className="text-xs text-amber-700 dark:text-amber-300">
                  已达到 {MAX_ACTIVE_TOKENS} 个有效令牌上限，请先撤销旧令牌后再创建。
                </p>
              ) : null}

              {newPlainToken ? (
                <div className="space-y-3 rounded-lg border border-teal-500/40 bg-teal-500/5 p-3.5">
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="space-y-1">
                      <div className="flex items-center gap-1.5 text-xs font-medium text-teal-800 dark:text-teal-200">
                        <ShieldCheck className="size-3.5" />
                        新令牌已创建（明文仅显示一次，请立即保存）
                      </div>
                      <p className="text-[11px] text-muted-foreground">
                        关闭或刷新页面后无法再次查看明文；请放入环境变量或密码管理器，不要提交到代码仓库。
                      </p>
                    </div>
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="h-7 text-xs"
                      onClick={() => setNewPlainToken(null)}
                    >
                      我已保存并隐藏
                    </Button>
                  </div>
                  <CopyBlock
                    code={newPlainToken}
                    title="个人 MCP Bearer Token"
                    label="复制令牌"
                    wrap
                  />
                </div>
              ) : null}

              <div className="space-y-2">
                {me.tokens.length === 0 ? (
                  <p className="text-xs text-muted-foreground">
                    暂无 MCP Token。通过资格校验后可点击上方按钮创建。
                  </p>
                ) : (
                  me.tokens.map((token) => {
                    const revoked = Boolean(token.revoked_at);
                    const expired = tokenIsExpired(token);
                    const active = tokenIsActive(token);
                    return (
                      <div
                        key={token.token_id}
                        className="flex flex-col gap-3 rounded-md border border-border px-3 py-3 text-xs sm:flex-row sm:items-center sm:justify-between"
                      >
                        <div className="min-w-0 space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-medium">{token.name}</span>
                            <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-[11px]">
                              bp_mcp_{token.prefix}...
                            </code>
                            {revoked ? (
                              <Badge variant="secondary" className="text-[10px]">
                                已撤销
                              </Badge>
                            ) : expired ? (
                              <Badge variant="secondary" className="text-[10px]">
                                已过期
                              </Badge>
                            ) : active ? (
                              <Badge
                                variant="outline"
                                className="border-teal-500/30 text-[10px] text-teal-700 dark:text-teal-300"
                              >
                                有效
                              </Badge>
                            ) : (
                              <Badge variant="secondary" className="text-[10px]">
                                不可用
                              </Badge>
                            )}
                          </div>
                          <div className="text-[11px] leading-relaxed text-muted-foreground">
                            创建于 {formatShanghaiDateTime(token.created_at)}
                            {token.expires_at
                              ? ` · 到期 ${formatShanghaiDateTime(token.expires_at)}`
                              : " · 无到期时间"}
                            {token.last_used_at
                              ? ` · 最近调用 ${formatShanghaiDateTime(token.last_used_at)}`
                              : " · 尚未调用"}
                            {token.scopes.length > 0
                              ? ` · 权限 ${token.scopes.join(" / ")}`
                              : ""}
                          </div>
                        </div>
                        {!revoked ? (
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            className="h-7 shrink-0 text-destructive hover:text-destructive"
                            onClick={() => void handleRevokeToken(token.token_id)}
                            disabled={revokingId === token.token_id}
                          >
                            {revokingId === token.token_id ? (
                              <Loader2 className="mr-1 size-3.5 animate-spin" />
                            ) : (
                              <Trash2 className="mr-1 size-3.5" />
                            )}
                            {revokingId === token.token_id ? "撤销中..." : "撤销"}
                          </Button>
                        ) : null}
                      </div>
                    );
                  })
                )}
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-3">
              <CardTitle className="flex items-center gap-2 text-lg">
                <Terminal className="size-4 text-teal-600 dark:text-teal-400" />
                在线调试（tools/call）
              </CardTitle>
              <CardDescription>
                使用个人令牌向 <code className="font-mono">https://xushilu.com/mcp</code> 发起真实
                JSON-RPC 调用；每次 <code className="font-mono">tools/call</code> 会计入每日配额。
                令牌仅保存在当前页面内存，不会写入 URL 或浏览器存储。
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="grid gap-3 md:grid-cols-2">
                <div className="space-y-1.5">
                  <label className="text-xs font-medium" htmlFor="mcp-tool-select">
                    选择 MCP 工具
                  </label>
                  <select
                    id="mcp-tool-select"
                    value={selectedTool}
                    onChange={(event) => handleSelectTool(event.target.value)}
                    className="h-9 w-full rounded-md border border-border bg-background px-3 text-sm focus:outline-none focus:ring-2 focus:ring-ring"
                  >
                    {TOOL_TEMPLATES.map((template) => (
                      <option key={template.name} value={template.name}>
                        [{template.family}] {template.label}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="space-y-1.5">
                  <label className="text-xs font-medium" htmlFor="mcp-token-input">
                    Bearer Token（仅当前页面内存）
                  </label>
                  <Input
                    id="mcp-token-input"
                    type="password"
                    autoComplete="off"
                    spellCheck={false}
                    value={testerToken}
                    onChange={(event) => setTesterToken(event.target.value)}
                    placeholder="粘贴 bp_mcp_... 个人令牌"
                    className="font-mono text-xs"
                  />
                </div>
              </div>

              <div className="space-y-1.5">
                <label className="text-xs font-medium" htmlFor="mcp-tool-args">
                  工具参数（JSON 对象）
                </label>
                <textarea
                  id="mcp-tool-args"
                  value={toolArgsText}
                  onChange={(event) => setToolArgsText(event.target.value)}
                  rows={6}
                  spellCheck={false}
                  className="w-full rounded-md border border-border bg-bg-subtle p-3 font-mono text-xs focus:outline-none focus:ring-2 focus:ring-ring"
                />
              </div>

              <div className="flex flex-wrap items-center gap-3">
                <Button
                  type="button"
                  onClick={() => void handleRunTool()}
                  disabled={runningTool}
                  aria-busy={runningTool}
                >
                  {runningTool ? (
                    <Loader2 className="mr-1.5 size-3.5 animate-spin" />
                  ) : (
                    <Play className="mr-1.5 size-3.5" />
                  )}
                  {runningTool ? "执行中..." : "发起 tools/call"}
                </Button>
                <div className="text-[11px] text-muted-foreground" aria-live="polite">
                  {runningTool ? "正在请求 MCP 服务..." : toolMeta ? "" : "运行后在此显示响应与限流信息。"}
                </div>
              </div>

              {toolMeta ? (
                <div className="flex flex-wrap items-center gap-2 text-[11px]">
                  <Badge variant={toolMeta.ok ? "outline" : "destructive"}>
                    HTTP {toolMeta.status}
                  </Badge>
                  <Badge variant="secondary">耗时 {toolMeta.latencyMs} ms</Badge>
                  {toolMeta.dailyRemaining !== null ? (
                    <Badge variant="secondary">
                      今日剩余 {toolMeta.dailyRemaining}
                    </Badge>
                  ) : null}
                  {toolMeta.rateRemaining !== null ? (
                    <Badge variant="secondary">
                      当前窗口剩余 {toolMeta.rateRemaining}
                    </Badge>
                  ) : null}
                  {toolMeta.retryAfter ? (
                    <Badge variant="destructive">
                      Retry-After {toolMeta.retryAfter}s
                    </Badge>
                  ) : null}
                </div>
              ) : null}

              {toolError ? (
                <div
                  role="alert"
                  className="flex items-start gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive"
                >
                  <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
                  <span>{toolError}</span>
                </div>
              ) : null}

              {toolOutput ? (
                <pre
                  className="max-h-96 max-w-full overflow-auto rounded-lg border border-border bg-bg-subtle p-3 font-mono text-xs leading-relaxed"
                  aria-live="polite"
                >
                  {toolOutput}
                </pre>
              ) : null}
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}

const MCP_TOKEN_TTL_DAYS_FOR_UI = 90;
