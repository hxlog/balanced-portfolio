import type { Metadata } from "next";
import {
  ArrowRight,
  BookOpen,
  CheckCircle2,
  Clock,
  Database,
  FileText,
  Github,
  KeyRound,
  Server,
  ShieldCheck,
  Terminal,
  Users,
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
import { CopyBlock, McpPortalClient } from "@/lib/mcp/McpPortalClient";

export const metadata: Metadata = {
  title: "MCP 公开金融数据服务",
  description:
    "面向个人学习、学术研究与 AI Agent 实验的公开金融数据 MCP 服务，支持 Streamable HTTP 接入，覆盖 A 股、指数估值（含日频 MVI）、公募基金 / ETF、股指期货与宏观利率。",
};

const MCP_ENDPOINT = "https://xushilu.com/mcp";
const LOGIN_HREF = "/api/auth/github/login?returnTo=%2Fmcp";

const TOC = [
  { href: "#quickstart", label: "快速开始" },
  { href: "#portal", label: "登录与用量" },
  { href: "#oauth", label: "GitHub 资格" },
  { href: "#clients", label: "客户端接入" },
  { href: "#tools", label: "工具与示例" },
  { href: "#policy", label: "使用规范" },
] as const;

const TOOL_GROUPS = [
  {
    title: "A 股股票",
    icon: Database,
    description: "股票检索、日线 OHLCV 行情（不复权 / 后复权）及相对沪深 300 的波动率与 Beta。",
    tools: ["search_a_shares", "get_a_share_quotes", "get_a_share_risk"],
  },
  {
    title: "指数、估值与 MVI",
    icon: RotatingIcon,
    description: "指数主数据检索、最新估值快照、历史分位与估值序列、指数点位，以及已审阅发布的日频 MVI（单次最多 3 年 / 500 行）。",
    tools: ["search_indices", "get_index_valuation", "get_index_levels", "get_market_mvi"],
  },
  {
    title: "公募基金 / ETF",
    icon: Users,
    description: "基金与 ETF 检索、阶段业绩、跟踪误差 / 信息比率与净值历史；ETF 主数据与日线行情。",
    tools: ["search_mutual_funds", "get_fund_nav_and_risk", "search_etfs", "get_etf_quotes"],
  },
  {
    title: "股指期货",
    icon: Database,
    description: "中金所 IF / IH / IC / IM 合约日线行情与基差（现货价、期货价、升贴水率）。",
    tools: ["get_cffex_futures", "get_cffex_basis"],
  },
  {
    title: "宏观利率",
    icon: Database,
    description: "中美国债收益率、实际利率、期限利差、信用利差与美元流动性（支持 as_of 时点 PIT 查询）。",
    tools: ["get_macro_rates"],
  },
] as const;

function RotatingIcon({ className }: { className?: string }) {
  return <Clock className={className} />;
}

const SAMPLE_CALLS = [
  {
    title: "示例 1：查询沪深 300 估值序列",
    code: `curl -sS ${MCP_ENDPOINT} \\
  -H "Authorization: Bearer $XUSHILU_MCP_TOKEN" \\
  -H "Content-Type: application/json" \\
  -H "Accept: application/json" \\
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"get_index_valuation","arguments":{"index_code":"000300","metric":"pe_ttm","window":"5y","limit":10}}}'`,
  },
  {
    title: "示例 2：搜索 A 股基础信息",
    code: `curl -sS ${MCP_ENDPOINT} \\
  -H "Authorization: Bearer $XUSHILU_MCP_TOKEN" \\
  -H "Content-Type: application/json" \\
  -H "Accept: application/json" \\
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"search_a_shares","arguments":{"q":"600519","limit":5}}}'`,
  },
] as const;

const CLIENT_CONFIGS = [
  {
    key: "claude-code",
    title: "Claude Code",
    description:
      "使用官方 HTTP MCP 添加命令接入；在 Claude Code 会话中输入 /mcp 查看连接状态或按客户端提示完成授权。",
    blocks: [
      {
        title: "添加 HTTP MCP 服务器",
        code: `claude mcp add --transport http xushilu ${MCP_ENDPOINT}`,
        wrap: false,
      },
      {
        title: "在 Claude Code 会话中",
        code: "/mcp",
        wrap: false,
      },
    ],
    note: "如需使用个人令牌，请按客户端支持的方式通过环境变量或安全配置引用请求头，不要把明文令牌写入仓库、截图或命令历史。",
  },
  {
    key: "codex",
    title: "OpenAI Codex",
    description:
      "可通过 CLI 添加并登录，或在 config.toml 中通过 bearer_token_env_var 引用环境变量中的个人令牌。",
    blocks: [
      {
        title: "方式 A：CLI 添加并登录",
        code: `codex mcp add xushilu --url ${MCP_ENDPOINT}\ncodex mcp login xushilu`,
        wrap: false,
      },
      {
        title: "方式 B：~/.codex/config.toml 引用环境变量",
        code: `[mcp_servers.xushilu]\nurl = "${MCP_ENDPOINT}"\nbearer_token_env_var = "XUSHILU_MCP_TOKEN"`,
        wrap: false,
      },
    ],
    note: "请在 shell 或密钥管理工具中设置 XUSHILU_MCP_TOKEN 环境变量，不要把真实令牌直接写入 config.toml。",
  },
  {
    key: "deepseek",
    title: "DeepSeek / 兼容 Harness",
    description:
      "DeepSeek 侧未提供本文档可依赖的原生命令行 MCP 参数；请使用兼容 Claude Code 的 Harness，或客户端通用 MCP HTTP 配置，并通过环境变量引用令牌。",
    blocks: [
      {
        title: "兼容 Claude Code 的 Harness",
        code: `claude mcp add --transport http xushilu ${MCP_ENDPOINT}\n/mcp`,
        wrap: false,
      },
      {
        title: "通用 MCP HTTP 配置（环境变量引用）",
        code: `{
  "mcpServers": {
    "xushilu": {
      "type": "http",
      "url": "${MCP_ENDPOINT}",
      "headers": {
        "Authorization": "Bearer \${XUSHILU_MCP_TOKEN}"
      }
    }
  }
}`,
        wrap: false,
      },
    ],
    note: "上述 ${XUSHILU_MCP_TOKEN} 为环境变量引用示例；具体插值语法以所用客户端为准。切勿在配置、URL 或日志中直接写入明文令牌。",
  },
] as const;

const POLICY_ITEMS = [
  "仅用于个人学习、学术研究与教育用途；所有内容不构成任何投资建议。",
  "数据来自公开渠道抓取与多源聚合，仅提供聚合后的公开数据查询；禁止商业转售、批量转载、镜像分发或其他大规模再分发。",
  "请合理控制调用频率，遵守每秒 2 次、每分钟 15 次、每日 100 次（北京时间 00:00 重置）、最多 2 并发以及单次最多 3 年 / 500 行的限制。",
  "OAuth 资格校验、短期签名 Cookie、PKCE、事务锁与限流用于降低滥用风险，但不能保证绝对阻止机器人、自动化脚本或虚假账号。",
  "个人令牌请保存在环境变量或密钥管理工具中；如发现泄露请立即在门户撤销并重新创建。",
] as const;

export default function McpPage() {
  return (
    <div className="container mx-auto max-w-[1400px] px-4 py-8 sm:px-6">
      <div className="grid gap-6 lg:grid-cols-[200px_minmax(0,1fr)] lg:items-start">
        <aside className="lg:sticky lg:top-24">
          <nav
            aria-label="页面目录"
            className="rounded-xl border border-border bg-card p-2"
          >
            <div className="hidden px-2 py-1.5 text-[11px] font-medium text-muted-foreground lg:block">
              本页目录
            </div>
            <ul className="flex gap-1 overflow-x-auto lg:flex-col lg:overflow-visible">
              {TOC.map((item) => (
                <li key={item.href} className="shrink-0 lg:shrink">
                  <a
                    href={item.href}
                    className="flex items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-xs text-muted-foreground transition hover:bg-muted hover:text-foreground"
                  >
                    <span>{item.label}</span>
                    <ArrowRight className="hidden size-3 text-muted-foreground/70 lg:block" />
                  </a>
                </li>
              ))}
            </ul>
          </nav>
        </aside>

        <div className="min-w-0 space-y-8">
          <header
            id="top"
            className="scroll-mt-24 space-y-5 rounded-xl border border-border bg-card p-5 sm:p-7"
          >
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant="secondary" className="gap-1.5 text-xs">
                <Server className="size-3.5 text-sky-600 dark:text-sky-400" />
                公开金融数据 MCP
              </Badge>
              <Badge variant="outline" className="font-mono text-xs">
                Streamable HTTP · JSON-RPC 2.0
              </Badge>
              <Badge variant="outline" className="font-mono text-xs">
                主入口 /mcp
              </Badge>
            </div>

            <div className="space-y-2">
              <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">
                公开金融数据 MCP 服务
              </h1>
              <p className="max-w-3xl text-sm leading-relaxed text-muted-foreground sm:text-base">
                面向个人学习、学术研究与 AI Agent 实验的公开金融数据工具接口，覆盖 A 股、
                指数估值与日频 MVI、公募基金 / ETF、股指期货与宏观利率。通过标准 HTTP MCP 接入，主入口为{" "}
                <code className="rounded bg-background/70 px-1.5 py-0.5 font-mono text-xs text-foreground">
                  {MCP_ENDPOINT}
                </code>
                。
              </p>
            </div>

            <div className="flex flex-wrap gap-2 text-[11px] text-muted-foreground">
              <span className="rounded-md border border-border bg-background/70 px-2.5 py-1 font-mono">
                每账号 2 次/秒
              </span>
              <span className="rounded-md border border-border bg-background/70 px-2.5 py-1 font-mono">
                15 次/分钟
              </span>
              <span className="rounded-md border border-border bg-background/70 px-2.5 py-1 font-mono">
                100 次/日 · 北京时间 00:00 重置
              </span>
              <span className="rounded-md border border-border bg-background/70 px-2.5 py-1 font-mono">
                最多 2 并发
              </span>
            </div>

            <div className="flex flex-wrap gap-2">
              <Button asChild size="sm">
                <a href="#portal">
                  <Github className="mr-1.5 size-4" />
                  登录 / 查看实时用量
                  <ArrowRight className="ml-1 size-3.5" />
                </a>
              </Button>
              <Button asChild variant="outline" size="sm">
                <a href="#clients">查看客户端接入配置</a>
              </Button>
            </div>

            <p className="text-xs leading-relaxed text-muted-foreground">
              仅用于教育与研究；数据来自公开渠道聚合，不构成投资建议，禁止大规模转载或再分发。
            </p>
          </header>

          <section id="quickstart" className="scroll-mt-24 space-y-4">
            <div className="flex items-center gap-2">
              <BookOpen className="size-5 text-sky-600 dark:text-sky-400" />
              <h2 className="text-xl font-semibold tracking-tight">快速开始</h2>
            </div>
            <div className="grid gap-3 md:grid-cols-3">
              <Card className="border-sky-500/20">
                <CardHeader className="pb-2">
                  <CardTitle className="flex items-center gap-2 text-base">
                    <span className="flex size-6 items-center justify-center rounded-full bg-sky-500/15 font-mono text-xs text-sky-700 dark:text-sky-300">
                      1
                    </span>
                    选择 MCP 入口
                  </CardTitle>
                </CardHeader>
                <CardContent className="space-y-2 text-xs leading-relaxed text-muted-foreground">
                  <p>
                    使用 Streamable HTTP 地址{" "}
                    <code className="break-all font-mono text-foreground">{MCP_ENDPOINT}</code>
                    。所有请求（含 initialize / tools/list）都必须携带个人令牌：
                    <code className="font-mono text-foreground">Authorization: Bearer bp_mcp_*</code>
                    。先通过 GitHub 登录并完成资格校验，再创建令牌。
                  </p>
                  <p className="font-mono text-[11px] text-foreground">
                    2 次/秒 · 15 次/分钟 · 100 次/日 · 2 并发
                  </p>
                </CardContent>
              </Card>

              <Card className="border-teal-500/20">
                <CardHeader className="pb-2">
                  <CardTitle className="flex items-center gap-2 text-base">
                    <span className="flex size-6 items-center justify-center rounded-full bg-teal-500/15 font-mono text-xs text-teal-700 dark:text-teal-300">
                      2
                    </span>
                    GitHub OAuth 登录
                  </CardTitle>
                </CardHeader>
                <CardContent className="space-y-2 text-xs leading-relaxed text-muted-foreground">
                  <p>
                    通过 GitHub OAuth 校验账号资历：仅支持个人账号（User）、注册满 90 天，
                    且至少具备 1 个非 Fork 公开仓库或 1 条近期有意义的公开活动记录。
                  </p>
                  <a
                    href={LOGIN_HREF}
                    className="inline-flex items-center gap-1 font-medium text-sky-700 hover:underline dark:text-sky-300"
                  >
                    <Github className="size-3.5" />
                    发起 GitHub 登录
                  </a>
                </CardContent>
              </Card>

              <Card className="border-sky-500/20">
                <CardHeader className="pb-2">
                  <CardTitle className="flex items-center gap-2 text-base">
                    <span className="flex size-6 items-center justify-center rounded-full bg-sky-500/15 font-mono text-xs text-sky-700 dark:text-sky-300">
                      3
                    </span>
                    创建令牌并接入客户端
                  </CardTitle>
                </CardHeader>
                <CardContent className="space-y-2 text-xs leading-relaxed text-muted-foreground">
                  <p>
                    资格校验通过后最多可创建 2 个有效个人令牌（默认 90 天到期，可随时撤销）。
                    明文仅显示一次，请放入环境变量，再按下方 Claude Code、Codex 或通用 HTTP 配置接入。
                  </p>
                  <a
                    href="#clients"
                    className="inline-flex items-center gap-1 font-medium text-teal-700 hover:underline dark:text-teal-300"
                  >
                    查看接入配置
                    <ArrowRight className="size-3.5" />
                  </a>
                </CardContent>
              </Card>
            </div>
          </section>

          <section id="portal" className="scroll-mt-24">
            <McpPortalClient />
          </section>

          <section id="oauth" className="scroll-mt-24 space-y-4">
            <div className="flex items-center gap-2">
              <ShieldCheck className="size-5 text-teal-600 dark:text-teal-400" />
              <h2 className="text-xl font-semibold tracking-tight">GitHub OAuth 资格与令牌说明</h2>
            </div>
            <Card className="border-teal-500/20">
              <CardContent className="grid gap-4 p-4 text-sm md:grid-cols-2">
                <div className="space-y-2">
                  <div className="flex items-center gap-2 font-medium">
                    <CheckCircle2 className="size-4 text-teal-600 dark:text-teal-400" />
                    登录与授权安全
                  </div>
                  <ul className="list-disc space-y-1.5 pl-5 text-xs leading-relaxed text-muted-foreground">
                    <li>
                      GitHub OAuth 使用 state 绑定 HttpOnly / Secure / SameSite=Lax 短期 Cookie，
                      并使用 PKCE S256 校验码与 verifier Cookie，服务端与回调都会验证。
                    </li>
                    <li>
                      仅请求公开身份信息（<code className="font-mono">read:user</code>），不会请求仓库写入权限，
                      也不会授予网站管理员权限。
                    </li>
                    <li>
                      登录会话由服务端使用强密钥签名并带随机会话标识，短有效期；OAuth state 一次性消费以防止重放。
                    </li>
                    <li>
                      生产环境只信任 <code className="font-mono">BP_SITE_URL</code>（默认{" "}
                      <code className="font-mono">https://xushilu.com</code>），不信任转发的主机或协议头。
                    </li>
                  </ul>
                </div>
                <div className="space-y-2">
                  <div className="flex items-center gap-2 font-medium">
                    <KeyRound className="size-4 text-sky-600 dark:text-sky-400" />
                    资格、令牌与持久化
                  </div>
                  <ul className="list-disc space-y-1.5 pl-5 text-xs leading-relaxed text-muted-foreground">
                    <li>
                      仅支持 GitHub 个人账号（User 类型），拒绝 Bot / Organization；
                      注册需满 90 天，并核实非 Fork 公开仓库或有意义的公开活动（提交、PR、Issue、发布等）。
                    </li>
                    <li>
                      资格校验结果会持久化保存；签发令牌时在 PostgreSQL 事务中锁定账号行，
                      复核资格与校验新鲜度，并检查最多 2 个有效个人令牌。
                    </li>
                    <li>
                      个人令牌仅保存哈希，不记录明文日志；明文只向令牌所有者显示一次。
                      令牌默认 90 天到期，可随时撤销，权限仅限 quotes / valuation / percentile。
                    </li>
                    <li>
                      资格校验与限流用于降低滥用风险，但不承诺绝对阻止自动化或虚假账号；
                      请合理使用公开数据并遵守使用规范。
                    </li>
                  </ul>
                </div>
              </CardContent>
            </Card>
          </section>

          <section id="clients" className="scroll-mt-24 space-y-4">
            <div className="flex items-center gap-2">
              <Terminal className="size-5 text-sky-600 dark:text-sky-400" />
              <h2 className="text-xl font-semibold tracking-tight">客户端接入配置</h2>
            </div>
            <p className="text-xs leading-relaxed text-muted-foreground">
              所有客户端统一使用 HTTP MCP 地址{" "}
              <code className="font-mono text-foreground">{MCP_ENDPOINT}</code>。
              令牌请通过环境变量或安全配置引用，不要直接输入到公开文档、URL 或日志中。
            </p>
            <div className="space-y-4">
              {CLIENT_CONFIGS.map((client) => (
                <Card key={client.key} className="border-sky-500/20">
                  <CardHeader className="pb-3">
                    <CardTitle className="text-base">{client.title}</CardTitle>
                    <CardDescription className="text-xs leading-relaxed">
                      {client.description}
                    </CardDescription>
                  </CardHeader>
                  <CardContent className="space-y-3">
                    {client.blocks.map((block) => (
                      <CopyBlock
                        key={`${client.key}-${block.title}`}
                        title={block.title}
                        code={block.code}
                        wrap={block.wrap}
                      />
                    ))}
                    <p className="text-[11px] leading-relaxed text-muted-foreground">
                      {client.note}
                    </p>
                  </CardContent>
                </Card>
              ))}
            </div>
          </section>

          <section id="tools" className="scroll-mt-24 space-y-4">
            <div className="flex items-center gap-2">
              <Database className="size-5 text-teal-600 dark:text-teal-400" />
              <h2 className="text-xl font-semibold tracking-tight">工具与真实示例</h2>
            </div>
            <div className="grid gap-3 md:grid-cols-3">
              {TOOL_GROUPS.map((group) => {
                const Icon = group.icon;
                return (
                  <Card key={group.title} className="border-border">
                    <CardHeader className="pb-2">
                      <CardTitle className="flex items-center gap-2 text-base">
                        <Icon className="size-4 text-sky-600 dark:text-sky-400" />
                        {group.title}
                      </CardTitle>
                      <CardDescription className="text-xs leading-relaxed">
                        {group.description}
                      </CardDescription>
                    </CardHeader>
                    <CardContent>
                      <div className="flex flex-wrap gap-1.5">
                        {group.tools.map((tool) => (
                          <code
                            key={tool}
                            className="rounded bg-bg-subtle px-1.5 py-0.5 font-mono text-[11px] text-foreground"
                          >
                            {tool}
                          </code>
                        ))}
                      </div>
                    </CardContent>
                  </Card>
                );
              })}
            </div>
            <p className="text-xs leading-relaxed text-muted-foreground">
              完整工具清单与参数 Schema 以 MCP <code className="font-mono">tools/list</code>{" "}
              返回为准；单次查询最多返回 3 年 / 500 行。演示中的股票代码与指数代码均为通用示例。
            </p>
            <div className="space-y-3">
              {SAMPLE_CALLS.map((sample) => (
                <CopyBlock
                  key={sample.title}
                  title={sample.title}
                  code={sample.code}
                  label="复制示例"
                />
              ))}
            </div>
          </section>

          <section id="policy" className="scroll-mt-24 space-y-4">
            <div className="flex items-center gap-2">
              <FileText className="size-5 text-sky-600 dark:text-sky-400" />
              <h2 className="text-xl font-semibold tracking-tight">使用规范与数据声明</h2>
            </div>
            <Card className="border-sky-500/20 bg-sky-500/[0.02]">
              <CardContent className="space-y-3 p-4">
                <div className="flex items-start gap-2 text-sm font-medium">
                  <ShieldCheck className="mt-0.5 size-4 shrink-0 text-teal-600 dark:text-teal-400" />
                  教育与研究用途 · 公开数据聚合 · 禁止大规模再分发
                </div>
                <ul className="list-disc space-y-2 pl-5 text-xs leading-relaxed text-muted-foreground">
                  {POLICY_ITEMS.map((item) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              </CardContent>
            </Card>
          </section>

          <footer className="border-t border-border pt-4 text-[11px] leading-relaxed text-muted-foreground">
            主入口：<code className="font-mono">{MCP_ENDPOINT}</code> · 登录与用量请前往{" "}
            <a href="#portal" className="underline underline-offset-2">
              登录与用量面板
            </a>
            。公开数据服务可能因上游数据源维护而短暂波动，请合理重试并遵守限流。
          </footer>
        </div>
      </div>
    </div>
  );
}
