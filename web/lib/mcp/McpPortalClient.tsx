"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "next/navigation";
import {
  Activity,
  AlertTriangle,
  Check,
  CheckCircle2,
  Copy,
  Database,
  ExternalLink,
  Github,
  KeyRound,
  LogOut,
  Play,
  RefreshCw,
  ShieldCheck,
  Sparkles,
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
import { Progress } from "@/components/ui/progress";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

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
}

interface QuotaInfo {
  date: string;
  used: number;
  limit: number;
  remaining: number;
}

interface McpTokenItem {
  token_id: string;
  name: string;
  prefix: string;
  scopes: string[];
  daily_quota: number;
  last_used_at: string | null;
  revoked_at: string | null;
  created_at: string;
}

interface MeResponse {
  authenticated: boolean;
  configured: boolean;
  user: GitHubProfile | null;
  quota: QuotaInfo | null;
  tokens: McpTokenItem[];
}

const TOOL_TEMPLATES: Array<{
  family: string;
  name: string;
  label: string;
  args: Record<string, unknown>;
}> = [
  {
    family: "A 股股票",
    name: "search_a_shares",
    label: "search_a_shares · 搜索 A 股",
    args: { q: "茅台", limit: 10 },
  },
  {
    family: "A 股股票",
    name: "get_a_share_quotes",
    label: "get_a_share_quotes · A 股日线（bfq/qfq/hfq）",
    args: { symbol: "600519", adjust: "qfq", limit: 30 },
  },
  {
    family: "A 股股票",
    name: "get_a_share_risk",
    label: "get_a_share_risk · A 股波动率与 Beta",
    args: { symbol: "600519", window: 252 },
  },
  {
    family: "指数与估值",
    name: "search_indices",
    label: "search_indices · 检索指数及最新估值",
    args: { q: "沪深300", only_with_valuation: true, limit: 10 },
  },
  {
    family: "指数与估值",
    name: "get_index_valuation",
    label: "get_index_valuation · 指数估值历史与分位",
    args: { index_code: "000300", metric: "pe_ttm", window: "5y", limit: 60 },
  },
  {
    family: "指数与估值",
    name: "get_market_mvi",
    label: "get_market_mvi · 市场估值指数 MVI",
    args: { days: 60 },
  },
  {
    family: "公募基金",
    name: "search_mutual_funds",
    label: "search_mutual_funds · 检索公募基金 / ETF",
    args: { q: "沪深300", is_etf: true, limit: 10 },
  },
  {
    family: "公募基金",
    name: "get_fund_nav_and_risk",
    label: "get_fund_nav_and_risk · 基金净值与跟踪误差",
    args: { fund_code: "510300", limit: 60 },
  },
];

function CopyButton({ text, label = "复制" }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      /* ignore */
    }
  };

  return (
    <Button
      type="button"
      size="sm"
      variant="outline"
      className="h-7 gap-1.5 text-xs"
      onClick={() => void handleCopy()}
    >
      {copied ? (
        <>
          <Check className="size-3.5 text-up" />
          已复制
        </>
      ) : (
        <>
          <Copy className="size-3.5" />
          {label}
        </>
      )}
    </Button>
  );
}

export function McpPortalClient() {
  const searchParams = useSearchParams();
  const [me, setMe] = useState<MeResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [tokenName, setTokenName] = useState("Research Agent");
  const [creating, setCreating] = useState(false);
  const [newPlainToken, setNewPlainToken] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const [selectedTool, setSelectedTool] = useState(TOOL_TEMPLATES[3]!.name);
  const [toolArgsText, setToolArgsText] = useState(
    JSON.stringify(TOOL_TEMPLATES[3]!.args, null, 2),
  );
  const [testerToken, setTesterToken] = useState("");
  const [runningTool, setRunningTool] = useState(false);
  const [toolOutput, setToolOutput] = useState<string | null>(null);
  const [toolLatency, setToolLatency] = useState<number | null>(null);
  const [origin, setOrigin] = useState("https://xushilu.com");

  useEffect(() => {
    if (typeof window !== "undefined") {
      setOrigin(window.location.origin);
    }
  }, []);

  const loadMe = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetch("/api/auth/github/me", { cache: "no-store" });
      if (res.ok) {
        const data = (await res.json()) as MeResponse;
        setMe(data);
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadMe();
  }, [loadMe]);

  const oauthError = searchParams.get("oauth_error");
  const activeTokens = useMemo(
    () => (me?.tokens ?? []).filter((t) => !t.revoked_at),
    [me],
  );

  const handleCreateToken = async () => {
    setActionError(null);
    setCreating(true);
    try {
      const res = await fetch("/api/auth/github/tokens", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: tokenName.trim() || "Research Agent" }),
      });
      const body = (await res.json().catch(() => ({}))) as {
        token?: { plain_text: string };
        error?: string;
      };
      if (!res.ok) {
        setActionError(body.error || "创建 Token 失败");
        return;
      }
      if (body.token?.plain_text) {
        setNewPlainToken(body.token.plain_text);
        setTesterToken(body.token.plain_text);
      }
      await loadMe();
    } finally {
      setCreating(false);
    }
  };

  const handleRevokeToken = async (tokenId: string) => {
    setActionError(null);
    const res = await fetch(
      `/api/auth/github/tokens?id=${encodeURIComponent(tokenId)}`,
      { method: "DELETE" },
    );
    if (!res.ok) {
      const body = (await res.json().catch(() => ({}))) as { error?: string };
      setActionError(body.error || "撤销 Token 失败");
      return;
    }
    await loadMe();
  };

  const handleLogout = async () => {
    await fetch("/api/auth/github/me", { method: "DELETE" });
    setNewPlainToken(null);
    await loadMe();
  };

  const handleSelectTool = (name: string) => {
    setSelectedTool(name);
    const tpl = TOOL_TEMPLATES.find((t) => t.name === name);
    if (tpl) {
      setToolArgsText(JSON.stringify(tpl.args, null, 2));
    }
  };

  const handleRunTool = async () => {
    setToolOutput(null);
    setToolLatency(null);
    if (!testerToken.trim()) {
      setToolOutput(
        JSON.stringify(
          { error: "请先在下方输入或创建您的 bp_mcp_... Bearer Token" },
          null,
          2,
        ),
      );
      return;
    }
    let parsedArgs: Record<string, unknown> = {};
    try {
      parsedArgs = JSON.parse(toolArgsText || "{}") as Record<string, unknown>;
    } catch {
      setToolOutput(JSON.stringify({ error: "参数 JSON 格式错误" }, null, 2));
      return;
    }

    setRunningTool(true);
    const t0 = performance.now();
    try {
      const res = await fetch("/mcp", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          Authorization: `Bearer ${testerToken.trim()}`,
        },
        body: JSON.stringify({
          jsonrpc: "2.0",
          id: Date.now(),
          method: "tools/call",
          params: {
            name: selectedTool,
            arguments: parsedArgs,
          },
        }),
      });
      setToolLatency(Math.round(performance.now() - t0));
      const payload = await res.json().catch(() => ({ status: res.status }));
      setToolOutput(JSON.stringify(payload, null, 2));
      await loadMe();
    } catch (err) {
      setToolOutput(
        JSON.stringify(
          { error: err instanceof Error ? err.message : "请求失败" },
          null,
          2,
        ),
      );
    } finally {
      setRunningTool(false);
    }
  };

  const mcpEndpoint = `${origin}/mcp`;
  const displayToken = newPlainToken || "bp_mcp_your_token_here";

  const claudeCodeConfig = `# 方式 A：CLI 一键添加 Streamable HTTP MCP
claude mcp add --transport http balanced-portfolio ${mcpEndpoint} \\
  --header "Authorization: Bearer ${displayToken}"

# 方式 B：项目级 .mcp.json
{
  "mcpServers": {
    "balanced-portfolio": {
      "type": "http",
      "url": "${mcpEndpoint}",
      "headers": {
        "Authorization": "Bearer ${displayToken}"
      }
    }
  }
}`;

  const codexConfig = `# ~/.codex/config.toml
[mcp_servers.balanced_portfolio]
url = "${mcpEndpoint}"
http_headers = { "Authorization" = "Bearer ${displayToken}" }
startup_timeout_sec = 15
tool_timeout_sec = 30`;

  const deepseekHarnessConfig = `{
  "mcpServers": {
    "balanced-portfolio": {
      "transport": "streamable-http",
      "url": "${mcpEndpoint}",
      "headers": {
        "Authorization": "Bearer ${displayToken}",
        "MCP-Protocol-Version": "2025-03-26"
      }
    }
  }
}

# Python / DeepSeek Harness 直接调用示例：
# POST ${mcpEndpoint}
# Authorization: Bearer ${displayToken}
# {"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"get_index_valuation","arguments":{"index_code":"000300"}}}`;

  const quotaPct = me?.quota
    ? Math.min(100, Math.round((me.quota.used / Math.max(1, me.quota.limit)) * 100))
    : 0;

  return (
    <div className="container mx-auto max-w-[1400px] px-4 py-8 sm:px-6 space-y-6">
      {/* Header & Positioning */}
      <div className="flex flex-col gap-3 md:flex-row md:items-end md:justify-between">
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="secondary" className="gap-1.5 text-xs">
              <Sparkles className="size-3.5 text-primary" />
              AI-Native 公开二级市场金融数据服务
            </Badge>
            <Badge variant="outline" className="text-xs font-mono">
              Streamable HTTP · JSON-RPC 2.0
            </Badge>
          </div>
          <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">
            Balanced Portfolio MCP Server
          </h1>
          <p className="max-w-3xl text-sm text-muted-foreground leading-relaxed">
            面向全网量化研究者、开发者与 AI Agent 的标准化金融数据工具集，覆盖
            <span className="font-medium text-foreground"> A 股全市场日线与风险</span>、
            <span className="font-medium text-foreground"> 指数估值与日频 MVI</span>、
            <span className="font-medium text-foreground"> 全市场公募基金净值与跟踪误差</span>。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            variant="outline"
            size="sm"
            onClick={() => void loadMe()}
            disabled={loading}
          >
            <RefreshCw className={`mr-1.5 size-3.5 ${loading ? "animate-spin" : ""}`} />
            刷新状态
          </Button>
        </div>
      </div>

      {/* Research & Public Data Attribution Banner */}
      <Card className="border-primary/25 bg-primary/[0.03]">
        <CardContent className="flex flex-col gap-3 py-4 sm:flex-row sm:items-start sm:justify-between">
          <div className="flex items-start gap-3">
            <ShieldCheck className="mt-0.5 size-5 shrink-0 text-primary" />
            <div className="space-y-1 text-sm">
              <div className="font-medium text-foreground">
                数据来源声明与合规使用公约（仅用于研究与学习）
              </div>
              <p className="text-xs leading-relaxed text-muted-foreground">
                本服务所有行情、指数估值与公募基金净值数据均来自
                <strong className="text-foreground"> 互联网公开渠道抓取与多源交叉聚合</strong>
                （中证/国证指数官网、交易所公开披露、东方财富、腾讯/新浪财经等），
                <strong className="text-foreground"> 仅限个人学习、学术研究与 AI Agent 实验使用</strong>，
                不构成任何投资建议，严禁用于商业转售或高并发全量拖库。
              </p>
            </div>
          </div>
          <div className="flex shrink-0 flex-wrap gap-2 text-xs text-muted-foreground">
            <span className="rounded-md border border-border bg-background px-2.5 py-1 font-mono">
              100 次/日 (CST)
            </span>
            <span className="rounded-md border border-border bg-background px-2.5 py-1 font-mono">
              15 次/分钟
            </span>
            <span className="rounded-md border border-border bg-background px-2.5 py-1 font-mono">
              最大 2 并发
            </span>
          </div>
        </CardContent>
      </Card>

      {oauthError ? (
        <div className="flex items-center gap-2 rounded-lg border border-destructive/40 bg-destructive/10 px-4 py-3 text-sm text-destructive">
          <AlertTriangle className="size-4 shrink-0" />
          <span>GitHub 登录失败：{oauthError}</span>
        </div>
      ) : null}

      {/* Main Grid: Auth/Quota/Tokens + Policy */}
      <div className="grid gap-6 lg:grid-cols-12">
        {/* Left: GitHub OAuth + Quota + Token Management */}
        <Card className="lg:col-span-7">
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-lg">
              <KeyRound className="size-4 text-primary" />
              开发者鉴权与 MCP Token 管理
            </CardTitle>
            <CardDescription>
              通过 GitHub OAuth 验证账号资历（注册满 90 天且具备公开仓库/公开活动）后，可签发最多 2 个个人 MCP 令牌。
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-5">
            {!me?.authenticated ? (
              <div className="flex flex-col items-start justify-between gap-4 rounded-lg border border-dashed border-border p-5 sm:flex-row sm:items-center">
                <div className="space-y-1">
                  <div className="font-medium">使用 GitHub 账号登录以获取 MCP Token</div>
                  <p className="text-xs text-muted-foreground">
                    我们将校验您的 GitHub 注册时长（≥ 90 天）与近期公开活动，防止空号及机器号刷量。
                  </p>
                  {me && !me.configured ? (
                    <p className="text-xs text-warning">
                      当前环境尚未配置 BP_GITHUB_CLIENT_ID / BP_GITHUB_CLIENT_SECRET，请联系管理员启用 OAuth。
                    </p>
                  ) : null}
                </div>
                <Button asChild disabled={me !== null && !me.configured}>
                  <a href="/api/auth/github/login?returnTo=/mcp">
                    <Github className="mr-2 size-4" />
                    GitHub 登录授权
                  </a>
                </Button>
              </div>
            ) : (
              <>
                {/* GitHub Identity & Eligibility */}
                <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-bg-subtle p-4">
                  <div className="flex items-center gap-3">
                    {me.user?.avatar_url ? (
                      <img
                        src={me.user.avatar_url}
                        alt={me.user.login}
                        className="size-10 rounded-full border border-border"
                      />
                    ) : (
                      <div className="flex size-10 items-center justify-center rounded-full bg-muted">
                        <Github className="size-5" />
                      </div>
                    )}
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <a
                          href={me.user?.html_url || "#"}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="font-medium hover:underline inline-flex items-center gap-1"
                        >
                          @{me.user?.login}
                          <ExternalLink className="size-3 text-muted-foreground" />
                        </a>
                        {me.user?.is_eligible ? (
                          <Badge className="gap-1 bg-up/15 text-up hover:bg-up/20 border-up/30">
                            <CheckCircle2 className="size-3" />
                            已通过准入校验
                          </Badge>
                        ) : (
                          <Badge variant="destructive" className="gap-1">
                            <AlertTriangle className="size-3" />
                            未满足准入条件 (403)
                          </Badge>
                        )}
                      </div>
                      <div className="mt-1 text-xs text-muted-foreground">
                        注册 {me.user?.account_age_days ?? 0} 天 · 公开仓库{" "}
                        {me.user?.public_repos ?? 0} 个 · 近期公开活动{" "}
                        {me.user?.recent_public_events ?? 0} 条
                      </div>
                    </div>
                  </div>
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => void handleLogout()}
                    className="text-muted-foreground"
                  >
                    <LogOut className="mr-1.5 size-3.5" />
                    退出 GitHub
                  </Button>
                </div>

                {!me.user?.is_eligible ? (
                  <div className="rounded-lg border border-destructive/40 bg-destructive/10 p-3.5 text-xs text-destructive leading-relaxed">
                    {me.user?.eligibility_reason}
                  </div>
                ) : null}

                {/* Daily Quota Meter */}
                {me.quota ? (
                  <div className="space-y-2 rounded-lg border border-border p-4">
                    <div className="flex items-center justify-between text-xs">
                      <span className="font-medium flex items-center gap-1.5">
                        <Activity className="size-3.5 text-primary" />
                        今日工具调用配额（北京时间 {me.quota.date}）
                      </span>
                      <span className="font-mono">
                        {me.quota.used} / {me.quota.limit} 次（剩余 {me.quota.remaining}）
                      </span>
                    </div>
                    <Progress value={quotaPct} className="h-2" />
                    <p className="text-[11px] text-muted-foreground">
                      仅 <code className="font-mono">tools/call</code> 计入每日配额；
                      <code className="font-mono">initialize</code> 与{" "}
                      <code className="font-mono">tools/list</code> 握手不消耗配额。
                    </p>
                  </div>
                ) : null}

                {/* Create Token */}
                <div className="space-y-3">
                  <div className="flex flex-col gap-2 sm:flex-row">
                    <Input
                      value={tokenName}
                      onChange={(e) => setTokenName(e.target.value)}
                      placeholder="Token 备注名称，如 Claude Code"
                      maxLength={60}
                      disabled={!me.user?.is_eligible || activeTokens.length >= 2}
                    />
                    <Button
                      onClick={() => void handleCreateToken()}
                      disabled={
                        creating ||
                        !me.user?.is_eligible ||
                        activeTokens.length >= 2
                      }
                      className="shrink-0"
                    >
                      {creating ? "生成中..." : `生成 MCP Token (${activeTokens.length}/2)`}
                    </Button>
                  </div>

                  {actionError ? (
                    <p className="text-xs text-destructive">{actionError}</p>
                  ) : null}

                  {newPlainToken ? (
                    <div className="space-y-2 rounded-lg border border-up/40 bg-up/5 p-3.5">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-medium text-up">
                          Token 已创建（明文仅展示一次，请立即保存）：
                        </span>
                        <CopyButton text={newPlainToken} label="复制 Token" />
                      </div>
                      <code className="block break-all rounded bg-background px-2.5 py-1.5 font-mono text-xs border border-border">
                        {newPlainToken}
                      </code>
                    </div>
                  ) : null}

                  {/* Active & Revoked Token List */}
                  <div className="space-y-2">
                    {me.tokens.length === 0 ? (
                      <p className="text-xs text-muted-foreground">
                        暂无 MCP Token，请先点击上方按钮生成。
                      </p>
                    ) : (
                      me.tokens.map((tok) => (
                        <div
                          key={tok.token_id}
                          className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border px-3 py-2 text-xs"
                        >
                          <div className="space-y-0.5">
                            <div className="flex items-center gap-2">
                              <span className="font-medium">{tok.name}</span>
                              <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-[11px]">
                                bp_mcp_{tok.prefix}...
                              </code>
                              {tok.revoked_at ? (
                                <Badge variant="secondary" className="text-[10px]">
                                  已撤销
                                </Badge>
                              ) : (
                                <Badge variant="outline" className="text-[10px] text-up border-up/30">
                                  有效 · {tok.daily_quota}/日
                                </Badge>
                              )}
                            </div>
                            <div className="text-[11px] text-muted-foreground">
                              创建于 {tok.created_at.slice(0, 10)}
                              {tok.last_used_at
                                ? ` · 最近调用 ${tok.last_used_at.slice(0, 16).replace("T", " ")}`
                                : " · 尚未调用"}
                            </div>
                          </div>
                          {!tok.revoked_at ? (
                            <Button
                              size="sm"
                              variant="ghost"
                              className="h-7 text-destructive hover:text-destructive"
                              onClick={() => void handleRevokeToken(tok.token_id)}
                            >
                              <Trash2 className="mr-1 size-3.5" />
                              撤销
                            </Button>
                          ) : null}
                        </div>
                      ))
                    )}
                  </div>
                </div>
              </>
            )}
          </CardContent>
        </Card>

        {/* Right: Capabilities & Rate-Limit Rules */}
        <Card className="lg:col-span-5">
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-lg">
              <Database className="size-4 text-primary" />
              三大核心数据工具域（8 个工具）
            </CardTitle>
            <CardDescription>
              所有查询经 Drizzle ORM 严格参数化执行，单次最多返回 3 年 / 500 行，防止拖库与注入。
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4 text-xs">
            <div className="rounded-lg border border-border p-3 space-y-1">
              <div className="font-medium text-sm">1. A 股股票（A-Share Stocks）</div>
              <p className="text-muted-foreground">
                <code className="font-mono text-foreground">search_a_shares</code>、
                <code className="font-mono text-foreground">get_a_share_quotes</code>（bfq/qfq/hfq）、
                <code className="font-mono text-foreground">get_a_share_risk</code>（年化波动率 & Beta）
              </p>
            </div>
            <div className="rounded-lg border border-border p-3 space-y-1">
              <div className="font-medium text-sm">2. 指数与估值（Indices & MVI）</div>
              <p className="text-muted-foreground">
                <code className="font-mono text-foreground">search_indices</code>、
                <code className="font-mono text-foreground">get_index_valuation</code>（PE/PB/股息率/ERP + 分位）、
                <code className="font-mono text-foreground">get_market_mvi</code>（日频 MVI + IC/ICIR）
              </p>
            </div>
            <div className="rounded-lg border border-border p-3 space-y-1">
              <div className="font-medium text-sm">3. 公募基金（Mutual Funds & ETF）</div>
              <p className="text-muted-foreground">
                <code className="font-mono text-foreground">search_mutual_funds</code>（2.8 万+全市场基金）、
                <code className="font-mono text-foreground">get_fund_nav_and_risk</code>（净值序列 + 跟踪误差）
              </p>
            </div>
            <div className="rounded-lg bg-muted/60 p-3 text-[11px] leading-relaxed text-muted-foreground">
              <strong className="text-foreground">配额与安全规则：</strong>
              单 GitHub 账号所有令牌共享每日 <strong>100 次</strong>调用上限（支持单次 20–100 步复杂投研任务），
              每分钟限流 <strong>15 次</strong>、最大 <strong>2 并发</strong>；超限返回 HTTP{" "}
              <code className="font-mono">429</code>（JSON-RPC <code className="font-mono">-32029</code>）并附带{" "}
              <code className="font-mono">X-RateLimit-*</code> 响应头。
            </div>
          </CardContent>
        </Card>
      </div>

      {/* Agent Integration Config Examples */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-lg">
            <Terminal className="size-4 text-primary" />
            主流 AI Agent 一键接入配置
          </CardTitle>
          <CardDescription>
            Endpoint: <code className="font-mono text-foreground">{mcpEndpoint}</code>（支持 Streamable HTTP POST JSON-RPC 2.0）
          </CardDescription>
        </CardHeader>
        <CardContent>
          <Tabs defaultValue="claude-code">
            <TabsList className="mb-3">
              <TabsTrigger value="claude-code">Claude Code</TabsTrigger>
              <TabsTrigger value="codex">OpenAI Codex</TabsTrigger>
              <TabsTrigger value="deepseek">DeepSeek Harness</TabsTrigger>
            </TabsList>

            <TabsContent value="claude-code" className="space-y-2">
              <div className="flex justify-end">
                <CopyButton text={claudeCodeConfig} />
              </div>
              <pre className="overflow-x-auto rounded-lg border border-border bg-bg-subtle p-4 font-mono text-xs leading-relaxed">
                {claudeCodeConfig}
              </pre>
            </TabsContent>

            <TabsContent value="codex" className="space-y-2">
              <div className="flex justify-end">
                <CopyButton text={codexConfig} />
              </div>
              <pre className="overflow-x-auto rounded-lg border border-border bg-bg-subtle p-4 font-mono text-xs leading-relaxed">
                {codexConfig}
              </pre>
            </TabsContent>

            <TabsContent value="deepseek" className="space-y-2">
              <div className="flex justify-end">
                <CopyButton text={deepseekHarnessConfig} />
              </div>
              <pre className="overflow-x-auto rounded-lg border border-border bg-bg-subtle p-4 font-mono text-xs leading-relaxed">
                {deepseekHarnessConfig}
              </pre>
            </TabsContent>
          </Tabs>
        </CardContent>
      </Card>

      {/* Interactive Tool Tester */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-lg">
            <Play className="size-4 text-primary" />
            在线 MCP 工具调试台
          </CardTitle>
          <CardDescription>
            填入您的 <code className="font-mono">bp_mcp_...</code> 令牌后可直接调试 JSON-RPC{" "}
            <code className="font-mono">tools/call</code> 请求（会消耗当日 100 次配额中的 1 次）。
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="grid gap-3 md:grid-cols-2">
            <div className="space-y-1.5">
              <label className="text-xs font-medium">选择 MCP 工具</label>
              <select
                value={selectedTool}
                onChange={(e) => handleSelectTool(e.target.value)}
                className="h-9 w-full rounded-md border border-border bg-background px-3 text-sm"
              >
                {TOOL_TEMPLATES.map((tpl) => (
                  <option key={tpl.name} value={tpl.name}>
                    [{tpl.family}] {tpl.label}
                  </option>
                ))}
              </select>
            </div>
            <div className="space-y-1.5">
              <label className="text-xs font-medium">Bearer Token（bp_mcp_...）</label>
              <Input
                type="password"
                value={testerToken}
                onChange={(e) => setTesterToken(e.target.value)}
                placeholder="粘贴 bp_mcp_... 明文令牌"
                className="font-mono text-xs"
              />
            </div>
          </div>

          <div className="space-y-1.5">
            <label className="text-xs font-medium">工具参数（JSON）</label>
            <textarea
              value={toolArgsText}
              onChange={(e) => setToolArgsText(e.target.value)}
              rows={5}
              className="w-full rounded-md border border-border bg-bg-subtle p-3 font-mono text-xs focus:outline-none focus:ring-2 focus:ring-ring"
            />
          </div>

          <div className="flex items-center gap-3">
            <Button onClick={() => void handleRunTool()} disabled={runningTool}>
              <Play className="mr-1.5 size-3.5" />
              {runningTool ? "执行中..." : "发起 tools/call"}
            </Button>
            {toolLatency !== null ? (
              <span className="text-xs font-mono text-muted-foreground">
                耗时 {toolLatency} ms
              </span>
            ) : null}
          </div>

          {toolOutput ? (
            <pre className="max-h-96 overflow-auto rounded-lg border border-border bg-bg-subtle p-4 font-mono text-xs leading-relaxed">
              {toolOutput}
            </pre>
          ) : null}
        </CardContent>
      </Card>
    </div>
  );
}
