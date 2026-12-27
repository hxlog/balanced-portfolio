# Balanced Portfolio 全栈重构架构、数据治理与安全设计方案

> **版本**：v2.0 Architecture & Governance Design  
> **适用范围**：`web/`（Next.js 16 + React 19 + Drizzle ORM）、`bp_api/`（内网量化算力与兼容内核）、`bp_ingest/` & `bp_etl/`（零 `akshare` 多源治理引擎）、`ddl/`（PostgreSQL 18.4 + TimescaleDB 2.28.1）、`deploy/`（Nginx + PM2 腾讯云广州部署）。

---

## 1. 目标系统架构总览

重构严格贯彻**「公网零裸接口、Next.js 16 全栈 BFF 统一收敛、Drizzle 强类型参数化、TimescaleDB 分块压缩、Python 仅承载重计算与多源 ETL」**原则：

```text
                公网浏览器 (App)                    AI Agent / 外部研发 (MCP & API v1)
                       │                                        │
                       ▼ HTTPS (443)                            ▼ HTTPS (443)
┌──────────────────────────────────────────────────────────────────────────────────┐
│                     deploy/nginx.conf (唯一公网入口 :80 / :443)                    │
│      100% 流量统一反向代理至 Next.js 16 (:3000)；严格禁止外部直达 :8000 端口！        │
└──────────────────────────────────────┬───────────────────────────────────────────┘
                                       │
                                       ▼
┌──────────────────────────────────────────────────────────────────────────────────┐
│                  Next.js 16 + React 19 全栈应用层 (:3000)                         │
│  ┌────────────────────────────────────┐  ┌────────────────────────────────────┐  │
│  │ web/proxy.ts (Next.js 16 请求网关)  │  │ App Router (SSR + "use cache")      │  │
│  │ - 签发/轮换 HttpOnly HMAC BFF Cookie│  │ - Server Components + Suspense     │  │
│  │ - 透明重写 POST /mcp -> /api/mcp    │  │ - cacheTag + /api/revalidate/*     │  │
│  └─────────────────┬──────────────────┘  └─────────────────┬──────────────────┘  │
│                    ▼                                       ▼                     │
│  ┌────────────────────────────────────┐  ┌────────────────────────────────────┐  │
│  │ /api/bff/* (反爬边界路由)           │  │ /api/mcp & /api/v1/* (Token 服务)  │  │
│  │ - Origin/Referer + Sec-Fetch-Site  │  │ - GitHub OAuth (≥90天 + 公开活动)   │  │
│  │ - HMAC BFF Cookie + Redis 滑动限流  │  │ - bp_mcp_* 100次/日 + bp_live_* 共存│  │
│  │ - 严格切片上限 (limit≤50) & 字段脱敏 │  │ - 15 rpm / 最大 2 并发 / 3Y 数据窗  │  │
│  └─────────────────┬──────────────────┘  └─────────────────┬──────────────────┘  │
│                    └───────────────────┬───────────────────┘                     │
│                                        ▼                                         │
│                Drizzle ORM (node-postgres / pg, 100% 参数化 SQL)                  │
└────────────────────────┬───────────────────────────────┬─────────────────────────┘
                         │                               │ (X-Internal-Secret)
                         ▼                               ▼
┌────────────────────────────────────┐   ┌─────────────────────────────────────────┐
│ PostgreSQL 18.4 + TimescaleDB 2.28 │   │ Python bp_quant & ETL (127.0.0.1:8000)  │
│ - 4 张超表启用 compress_after=90d   │◄──┤ - 仅供 Next.js BFF/Celery 内网回环调用   │
│ - bp_stock_quote_daily 三口径索引   │   │ - 风险平价 / MVI / OTC 数值计算核心       │
│ - bp_mcp_quota_daily / bp_github_user  │ - 零 akshare 多源适配器 + Guangzhou 中继 │
└────────────────────────────────────┘   └─────────────────────────────────────────┘
```

### 1.1 运行时职责切分与双轨鉴权共存

| 层级 | 技术栈 | 承载职责 | 边界约束 |
|---|---|---|---|
| **公网网关** | Nginx (`deploy/nginx.conf`) | TLS 终结、Gzip/Brotli、静态缓存、100% 流量转发至 `:3000` | **移除 `/api/` -> `:8000` 转发**；`:8000` 仅监听 `127.0.0.1` |
| **前端与业务 API** | Next.js 16 + React 19 + Drizzle ORM (`web/`) | 全站 SSR 页面、`/api/bff/*`、`/api/session`、`/api/auth/github/*`、`/api/mcp`、`/api/v1/*` | `cacheComponents: true` 下禁止在 `"use cache"` 内调用 `cookies()`/`headers()`；全面消灭裸 SQL f-string |
| **内部量化与 ETL** | Python 3.12 + FastAPI/Celery (`bp_api/`, `bp_ingest/`, `bp_etl/`) | `quant/basket`、四象限回测、`quant/otc`、MVI/Crypto IC 批处理、多源爬虫 | 当 `BP_INTERNAL_SECRET` 非空时强制校验 `X-Internal-Secret`；全仓**零 `akshare`** |
| **身份鉴权体系** | 邮箱+密码+TOTP (`/api/session`) + GitHub OAuth (`/api/auth/github`) | 前者负责组合/篮子/OTC 簿记/管理后台；后者专责 `/mcp` 开发者接入与配额签发 | 清理 `Navbar.tsx:626` 中的 `test1` 历史提示文案 |

---

## 2. 安全加固与反 F12 拖库防护体系

### 2.1 反 F12 刮削四重防御（`web/proxy.ts` + `/api/bff/*`）

1. **网关物理隔离**：撤销 `web/next.config.mjs` 的 `/api/:path* -> :8000` 重写规则与 Nginx 的直通规则，浏览器永远无法触及 Python 底层接口。
2. **`web/proxy.ts` 动态签名令牌**：采用 Next.js 16 官方 `proxy.ts` 规范（替代已弃用的 `middleware.ts`），在页面响应时下发短期（如 15 分钟 TTL）HMAC-SHA256 签名的 `HttpOnly; SameSite=Strict` BFF 会话 Cookie（`bp_bff_sig`），绑定时间戳与 UA 摘要。
3. **`/api/bff/*` 严格来源与频率门禁**：
   - 校验请求头 `Origin` / `Referer` 匹配 `BP_SITE_URL`，生产环境校验 `Sec-Fetch-Site: same-origin`；
   - 校验 `bp_bff_sig` HMAC 签名有效性；
   - 接入 Redis 滑动窗口限流（替代进程内字典 `bp_api/rate_limit.py`）：匿名访客 `60 req/min`，登录用户 `180 req/min`，触发超限返回 `HTTP 429` + `Retry-After`；
   - **强制响应切片与脱敏**：所有列表与检索接口强制 `limit <= 50`，严禁 `days=0` 或全量无分页倾倒；剥离内部 `calc_src`、原始数据源细节与未公开元数据。
4. **修复历史权限裂口**：
   - **关闭 `/api/v1/valuation/*` 与 `/api/v1/market/mvi` 未授权后门**，统一纳入 `bp_api_token`（`bp_live_*` 与 `bp_mcp_*`）令牌校验与审计日志；
   - **消除 HTTP 403**：向公众开放只读的脱敏数据健康摘要 `/api/bff/data-health`（读取 `bp_data_audit_daily`、`bp_etl_dataset_state`、`bp_index_quote_health`）及用户级资产搜索 `/api/bff/assets/search`；仅将触发重放 `POST /api/admin/data-health/replay` 与全局配置修改保留在超级管理员权限内。

### 2.2 Drizzle ORM 零 SQL 注入规范

在 `web/lib/db/schema.ts` 与 `web/lib/db/index.ts` 中使用 `drizzle-orm/node-postgres` + `pg` 连接池构建全站数据库 Schema 映射。所有动态查询条件（如股票关键字 `ilike`、市场/行业筛选、排序字段映射）一律通过 Drizzle 类型安全查询构建器与绑定参数实现，彻底淘汰任何形式的 SQL f-string 拼接。

---

## 3. 存储架构优化与 PostgreSQL/TimescaleDB 治理

### 3.1 TimescaleDB 分块压缩与关键索引（`ddl/87_timescale_compression.sql`）

针对当前 4 张超表（总分片超过 3,100 个）未开启压缩的问题：
- 对 `bp_quote_clean`、`bp_index_quote_daily`、`bp_cffex_contract_daily`、`bp_crypto_futures_snapshot_5m` 开启 `timescaledb.compress`，按 `(symbol, source)`（或 `contract_code`）分段、`trade_date DESC`（或 `captured_at DESC`）排序，设置 `add_compression_policy(..., INTERVAL '90 days')`，预计可缩减 70%–85% 历史存储占用并大幅缓解 chunk 锁竞争。
- 为高频 MCP/BFF 查询大表建立覆盖索引：`idx_stock_quote_code_adj_date ON bp_stock_quote_daily (symbol, adjust, trade_date DESC)` 与 `idx_fund_nav_code_date ON bp_fund_nav_daily (fund_code, trade_date DESC)`。

### 3.2 存量数据修复与新增 Schema（`ddl/83_*.sql` ~ `ddl/86_*.sql`）

1. **`ddl/83_data_repairs.sql`**：
   - 清除 `931743`、`931790`、`930914`、`932456`、`980030`、`980017` 中来自 `cn_index_em` 且与 `csindex_perf`/`cni_index` 偏差 $> 30\%$ 的污染行情行；清空并重算受影响的 `bp_fund_risk` 行；
   - 按 `国办发明电〔2026〕10号` 全面校准 2027 年 `bp_trading_calendar`（`2027-02-05` 设 `false`；`04-06, 04-07, 06-10, 06-11, 09-16, 09-17` 设 `true`；标记 `confidence = 'official'`）；
   - 将 `bp_portfolio` 卡死任务（ID `25, 26, 27, 44`）由 `'running'` 重置为 `'error'` 并标注提示，默认 `risk_free_rate` 列变更为 `0.015000`；
   - 在 `bp_index_master` 中新增 `status` 与规范别名表 `bp_index_alias`，将 `SGASIATECP`、`721638` 等 17 只无源断更指数标记为 `retired`（从活跃健康报警中剥离）；为 `bp_fund_master` 增加 `benchmark TEXT`；`bp_index_config`/回测与 `bp_quote_clean` 严格使用 `bfq`/`hfq`（qfq 已于 2026-12-27 彻底删除）。
2. **`ddl/84_admin_and_mvi.sql`**：新增 `bp_admin_settings`（预置 `default_risk_free_rate = 0.015`）与日频 `bp_market_valuation_daily`（记录 `mvi`、`valuation_score`、`risk_score`、`factors`、`weights` 及实时滚动 `ic_val_1y`、`ic_risk_1y`、`ic_mvi_1y`、`icir_1y`）。
3. **`ddl/85_crypto_oi_ic.sql`**：新增 `bp_crypto_oi_daily`（存储 `BINANCE_TOTAL` 全市场名义持仓量与主流币大户多空账户比/持仓比）与 `bp_crypto_factor_ic_daily`（存储 `3D/7D/14D/30D` 前瞻收益因果 IC/ICIR）。**严禁截断 `bp_crypto_top_ratio_history`，全量保留现有 76,979 行历史。**
4. **`ddl/86_github_mcp.sql`**：新增 `bp_github_user`、`bp_mcp_quota_daily`、`bp_mcp_call_log`，并扩展 `bp_api_token` 支持 `github_id` 与 `daily_quota`。

---

## 4. 多源金融数据聚合、交叉验证与熔断隔离设计

### 4.1 彻底去除 `akshare` 的直连适配器矩阵

通过 AST 静态检查测试（`test_no_akshare_imports`）强制约束生产包与脚本零 `akshare` 导入，全部切换为轻量级可控 HTTP 会话适配器（`requests`/`httpx` + 代理池/退避限流）：

| 数据资产域 | 主数据源（Direct HTTP） | 交叉校验 / 兜底备选源 | 关键治理要点 |
|---|---|---|---|
| **A 股全部股票** | 新浪（`money.finance.sina.com.cn`）、腾讯（`web.ifzq.gtimg.cn`） | 东方财富（`push2his.eastmoney.com`） | 全量存储 **`bfq`（不复权）、`hfq`（后复权）** 两口径（qfq 已于 2026-12-27 删除）；回测与清洗表强制仅用 `hfq` |
| **A 股全部指数** | 中证官网（`csindex.com.cn` API/OSS `perf.xls`）、国证（`cnindex.com.cn`） | 东财（修正 `930/931/932/H30 -> 2.{sym}`）、腾讯、新浪、雪球 | 建立 `bp_index_alias` 处理沪深双代码；补全 `000985` ≥5 年估值（谐波 PE/PB/股息率/ROE） |
| **全部公募基金** | 东财基金（`pingzhongdata/{code}.js`、`api.fund.eastmoney.com/f10/lsjz`、`fundf10`） | 基金/ETF 场内后复权行情兜底 | 补齐 28,000+ 基金 `manager`、`fund_scale`、`benchmark`、净值序列及重算 `bp_fund_risk` |
| **交易日历与宏观** | 深交所日历 API + `holidays_cn.py`（国务院 `国办发明电〔2026〕10号`） | 中债登/东财 10Y 国债、中金所（CFFEX）官网 ZIP/XML、申万行业接口 | 2027 日历精度 100%；自动识别节假日前后收盘确认 |
| **加密货币合约** | **广州节点 $\to$ `relay_sg` / `relay_prologue` 中继** $\to$ Binance FAPI | 增量 `ON CONFLICT DO UPDATE` 持久化 | 每日聚合 `BINANCE_TOTAL` OI；5 分钟/小时级增量防 30 天窗口数据过期 |

### 4.2 跨源一致性校验与质量隔离门禁（`bp_etl/validators.py`）

- **单日量级偏离熔断**：当同一标的在同日存在 $\ge 2$ 个数据源报价时，以权威源（指数：`csindex_perf` / `cni_index`；股票：双源一致中位数）为锚计算 $\left|\frac{P_{\text{cand}}}{P_{\text{ref}}} - 1\right|$。若偏差 **$> 15\%$**（如 `90.931743` 发生的 8 倍量级错配），立即拒绝写入 `bp_quote_clean` 与 `bp_fund_risk`，并将异常记录打入 `bp_etl_quality_issue`（`kind = 'scale_mismatch'`）。
- **源优先级与新鲜度校验**：读侧与指标重算统一严格优先级 `csindex_perf > cni_index > cn_index_em > cn_index_sina > cn_index_tx > cn_index_xueqiu`，并剔除任何最新交易日落后超过 5 个交易日的陈旧数据源（杜绝选中截断源导致拼接假跳变）。

---

## 5. AI-Native 公开金融数据服务（`/mcp`）技术规范

### 5.1 GitHub OAuth 准入风控与配额机制

1. **防空号与防机器号校验（`/api/auth/github/callback`）**：
   - 接入 GitHub OAuth 2.0（PKCE + `state` 防 CSRF）；
   - 拉取 `GET /user` 与 `GET /user/events/public?per_page=30`，强制校验：
     * **账号年龄**：`now() - github_created_at >= 90 days`；
     * **公开活跃度**：`public_repos >= 1` **或** `recent_public_events >= 1`；
   - 不满足条件则返回明确中文提示（HTTP 403），拒绝签发 MCP 密钥。
2. **多维限流与日配额（Redis + PostgreSQL）**：
   - 每个 GitHub 账号最多签发 2 个 `bp_mcp_*` Bearer Token（SHA-256 哈希落库）；
   - **每日调用上限 100 次**（按北京时间 `Asia/Shanghai` 零点重置，`bp_mcp_quota_daily` + Redis `INCR` 原子计数，超限返回 HTTP 429 与 JSON-RPC `-32029` 错误码）；
   - **速率与并发保护**：`15 req/min`，单账号最大 **2 并发**查询；单次历史行情/净值查询时间跨度上限 **3 年（1095 天）**、单次返回最多 **500 行**。

### 5.2 Streamable HTTP MCP 协议与三大核心工具族

- **路由架构**：`web/app/mcp/page.tsx`（`GET /mcp` 渲染开发者控制台、配额进度条、工具在线调试及 **Claude Code / OpenAI Codex / DeepSeek Harness** 复制即用配置）；`web/app/api/mcp/route.ts` 实现标准 Streamable HTTP MCP（JSON-RPC 2.0：`initialize`、`ping`、`tools/list`、`tools/call`）；`web/proxy.ts` 将客户端直连 `POST /mcp`（或携带 `Accept: application/json`/`text/event-stream`）无缝重写至 `/api/mcp`。

| 工具族 | 工具名称 | 核心入参（Zod 强校验） | 结构化出参摘要 |
|---|---|---|---|
| **A 股研究** | `search_a_shares` | `query`, `industry_l1?`, `include_delisted?`, `limit<=30` | 代码、简称、市场、申万一级行业、ST/退市状态、可用复权口径 |
| | `get_a_share_quotes` | `symbol`, `adjust` (`bfq`/`hfq`), `start_date`, `end_date`（≤3年） | 标准化 OHLCV、涨跌幅、成交额（参数化查询覆盖索引） |
| | `get_a_share_risk` | `symbol`, `window` (`60d`/`252d`) | 年化波动率、市场 Beta、最大回撤、数据截止日 |
| **指数与估值** | `search_indices` | `query`, `category?`, `limit<=30` | 规范代码、别名、市场、编制机构、挂钩基金数 |
| | `get_index_valuation` | `index_code`, `window` (`1y`/`3y`/`5y`/`10y`/`all`), `days<=500` | 最新及历史 `pe_ttm`、`pb`、`dividend_yield_ttm`、`roe_ttm`、`erp` 及对应分位数 |
| | `get_market_mvi` | `days<=252` | 最新及历史日频 `MVI`、估值分、风险分、区间标签及因果 IC/ICIR |
| **公募基金** | `search_mutual_funds` | `query`, `fund_type?`, `is_etf?`, `limit<=30` | 基金代码、名称、类型、基金经理、最新规模、业绩基准 |
| | `get_fund_nav_and_risk` | `fund_code`, `start_date`, `end_date`（≤3年） | 单位/累计净值序列、区间收益、最大回撤、夏普、1Y 跟踪误差 |

---

## 6. 全站统一 UI/UX 与图表设计规范

### 6.1 设计令牌与过渡动效规范（`web/app/globals.css` & `web/components/`）

- **排版比例尺**：统一全局标题与数据字体体系（`h1: 28px/600`、`h2: 20px/600`、`h3: 16px/600`、`body: 14px/400`、`meta/table: 12px`，全部数字强制 `tabular-nums`，彻底消除内联 `9px/10px` 不可读字号）。
- **色彩与图表令牌**：统一浅色/深色语义色盘——低估/看多/健康（`#10b981` 翡翠绿）、中性/均值基准（`#f59e0b` 琥珀金与 `#38bdf8` 天空蓝）、高估/风险/警示（`#ef4444` 珊瑚红）；所有 ECharts 组件统一采用响应式 `grid` 留白（`left >= 52, bottom >= 40`）与 `containLabel: true`，杜绝坐标轴名称与刻度碰撞。
- **平滑过渡动效**：Tab、指数切换、分位窗口与指标切换均采用基于 CSS Transition / Framer-lite CrossFade（180ms `cubic-bezier(0.22, 1, 0.36, 1)`）与平滑 ECharts `animationDurationUpdate: 280`，消除数据切换闪屏。

### 6.2 核心页面重构矩阵

1. **指数估值（`/index-valuation`，`/valuation` 308 重定向）**：
   - 右上角仅保留简洁的各数据源更新截止时间，下方升级 5 大宽基估值卡片；清理所有冗余说明文本；
   - **Valuation Band**：双 Y 轴同步绘制估值线 + 指数收盘价折线，明确标注黄色虚线均值线与蓝色虚线中位数线，Hover 联动提示；指数详情增加编制方法摘要/PDF 链接，日收益率分布图改为与 `/dashboard` 一致的半透明多色重叠直方图；
   - **行业热力**：采用 3 年 `PE + PB` 加权综合分位 + 连续平滑色彩渐变，去掉 `"多少只"` 标注；
   - **红利吸引力**：围绕「股息率 vs ROE 补偿」重绘气泡散点图，支持切换颜色维度（PE/PB）与绝对/相对分位；
   - **估值矩阵**：将 `ROE × PE` 升级为 **`ROE × PB`（市赚率视角）**，与 `PB 分位 × 股息率` 并列高亮高性价比与高危区间；
   - **日频 MVI 仪表盘**：修正方向（越靠左越便宜），展示估值分/风险分/总分、底层指标快照及因果历史回测 IC/ICIR。
2. **风险平价看板（`/dashboard` & `/builder`）**：
   - 取消四象限与篮子的割裂布局，统一为**「左侧（或浮动）TOC 目录 + 主区卡片流」**，**示例组合/示例篮子恒定置底**；
   - 每张篮子卡片紧凑呈现：核心指标（年化收益、最大回撤、夏普、近一年、YTD）+ 前 5 大权重饼图 + 净值曲线；
   - 新建/编辑去除 `"待拉取"`、`"后复权 hfq"` 等内部术语；默认无风险利率 `1.50%`（超管后台可调）、再平衡阈值带固定两位小数显示 **`5.00%`**；升级净值明细表交互（日期冻结列、区间快捷筛选、Hover 高亮）。
3. **加密货币看板（`/crypto`）**：
   - 删除顶部 5 张无意义汇总卡片，建立与 `/dashboard` 同构的左侧 TOC；
   - 聚焦 **Binance 全市场总 OI（USD）+ BTC/ETH 大户多空账户比/持仓比 + 币价联动多面板 ECharts**，以及基于因果前瞻 `3D/7D/14D/30D` 收益率的 **IC/ICIR 数据挖掘看板**；优化滚动相关性与 DXY 领先滞后图交互。
4. **场外衍生品（`/otc-derivatives-pricing`）**：接入双日历时钟、Barrier `rebate_mode` 切换与 Airbag 参数对齐，内置按 `国办发明电〔2026〕10号` 校准的 **2027 全年可视化交易日历矩阵**（含节假日徽章与任意两日 `BUS252` 交易日计数器）。
5. **方法论、资产池、数据字典与健康、首页**：
   - `/methodology`：左侧文章目录 + **5 篇独立专题 MDX**（`指数估值`、`风险平价`、`股指期货`、`加密货币`、`场外衍生品定价`），内嵌 KaTeX 公式与交互式示例图表；
   - `/assets`：改名「资产池」，去除冗余说明，全用户只读可用，**首屏 0 请求**，严格由用户输入搜索词（$\ge 2$ 字符）或筛选标签触发懒检索；
   - `/data-dictionary` & `/data-health`：面向公众开放真实可用的字段字典、血缘口径与实时健康巡检（无 403）；
   - **首页（`/`）**：重构为全站投研中枢门户，Suspense 流式直出实时市场脉冲（MVI、CFFEX 基差、Crypto OI/IC），清晰串联核心量化模块与 AI-Native `/mcp`。
