# Balanced Portfolio 源码全景审计与安全、数据治理评估报告

> **审计基准日期**：2026-12-23  
> **审计范围**：`bp_ingest/`、`bp_etl/`、`bp_api/`、`web/`、`ddl/`、`scripts/`、`deploy/`  
> **基线状态**：后端 `pytest bp_api/tests -q`（883 passed, 48 skipped）；前端 `npm run typecheck && npm test`（18 files, 245 tests passed）；生产数据库 PostgreSQL **18.4** + TimescaleDB **2.28.1**（70 张表，4 张超表均未开启压缩）。

---

## 1. 现有四层架构全景梳理

Balanced Portfolio 当前采用经典的前后端分离与多进程任务架构，由以下四层构成：

```text
[公网用户 / 爬虫 F12]
        │
        ▼  (HTTPS/HTTP 80/443)
┌──────────────────────────────────────────────────────────┐
│ 网关层: deploy/nginx.conf                                │
│  - /api/session ──────────► Next.js 16 (:3000)           │
│  - /api/* (全部数据/管理) ──► Python FastAPI bp_api (:8000)│
│  - /* ────────────────────► Next.js 16 (:3000)           │
└──────────────────────────────────────────────────────────┘
        │                               │
        ▼                               ▼
┌───────────────────┐         ┌────────────────────────────┐
│ 前端展示层: web/   │         │ 服务与量化层: bp_api/       │
│ Next.js 16 + R19  │         │ FastAPI + Celery/Inline    │
│ next.config.mjs   │         │ quant/ (风险平价/MVI/OTC)  │
│ rewrite /api/* ───┼────────►│ 原始 psycopg 游标 + f-string│
└───────────────────┘         └─────────────┬──────────────┘
                                            │
        ┌───────────────────────────────────┴──────────────────────┐
        ▼                                                          ▼
┌──────────────────────────────┐                     ┌──────────────────────────────┐
│ 存储层: PostgreSQL + TimescaleDB│                  │ 采集清洗层: bp_ingest / bp_etl│
│ - 70张表 / 4张未压缩超表       │◄──────────────────┤ - 12处强依赖 akshare          │
│ - bp_stock_quote_daily 40.35M │                    │ - 东财/新浪/腾讯/雪球/中证/Binance│
│ - bp_fund_nav_daily    33.97M │                    │ - 缺跨源一致性门禁与熔断隔离    │
└──────────────────────────────┘                     └──────────────────────────────┘
```

### 1.1 各层核心实现机制

1. **数据采集与清洗层（`bp_ingest/`、`bp_etl/`、`scripts/`）**
   - `bp_ingest/` 负责全市场基础数据源拉取（`sources.py`、`csindex_value.py`、`valuation_pingan.py`、`cffex.py`、`risk_free.py`、`stock_industry.py`、`calendar.py`、`crypto_corr.py`）。
   - `bp_etl/` 封装了较新的统一调度框架（`orchestrator.py`、`registry.py`、`datasets/`、`adapters/sina.py`、`channels.py`），通过 `bp_etl_run`、`bp_etl_source_health`、`bp_etl_quality_issue`、`bp_etl_dataset_state` 记录批处理状态。
   - `scripts/` 承载衍生指标与批处理重算脚本（如 `compute_mvi.py`、`compute_fund_risk.py`、`index_quotes_free.py`、`seed_demo_basket.py`）。

2. **数据存储层（PostgreSQL 18.4 + TimescaleDB 2.28.1，`ddl/`）**
   - **体量分布**：核心行情表 `bp_stock_quote_daily`（约 4,035 万行）与公募基金净值表 `bp_fund_nav_daily`（约 3,397 万行）为普通表/非压缩表；4 张 TimescaleDB 超表（`bp_quote_clean` 1,277 chunks / 161 万行、`bp_index_quote_daily` 1,276 chunks / 173 万行、`bp_cffex_contract_daily` 496 chunks、`bp_crypto_futures_snapshot_5m` 69 chunks / 0 行）全部处于 `compression_enabled = false` 状态，不仅浪费存储空间，而且在超过 1,200 个 chunk 时极易触发锁表与查询退化（`bp_ingest/crypto_corr.py:5` 注释亦明确提及 1,200+ chunk 锁溢出隐患）。
   - **脏状态遗留**：`bp_portfolio` 中 ID 为 `25, 26, 27, 44` 的组合长期卡死在 `status = 'running'`；全部 21 个已有组合的 `risk_free_rate` 均固化为 `0.000000`；`ddl/76_drop_qfq.sql` 逻辑停用了前复权 `qfq` 抓取，导致后续无法兼顾研究展示与回测需求。

3. **服务与量化计算层（`bp_api/`）**
   - FastAPI 主应用（`bp_api/main.py`）挂载了组合管理、一篮子资产（`basket.py` / `baskets.py`）、指数估值（`valuation.py`）、股指期货（`cffex.py`）、加密货币（`crypto.py` / `crypto_futures.py`）、场外衍生品（`otc_api.py`）、个股搜索（`stocks.py`）、统一资产池（`assets_unified.py`）、数据健康（`data_health.py`）及对外 API（`public_api.py`）。
   - 数据库访问完全使用原生 `psycopg` 手写 SQL，未引入 ORM；异步回测与 OTC 定价支持 Celery 或 `BP_TASK_MODE=inline` 后台任务。

4. **前端展示与网关层（`web/`、`deploy/nginx.conf`）**
   - `web/` 基于 Next.js 16（开启 `cacheComponents: true`）与 React 19，但大量数据页面实质仍通过客户端 `fetch("/api/...")` 经由 `web/next.config.mjs:8-13` 的 rewrite 或生产环境 `deploy/nginx.conf:35-43` 直通 Python `:8000` 端口获取原始 JSON，未形成严格的服务端渲染（RSC）与 BFF 防护边界。

---

## 2. 安全、鉴权与防爬虫架构审计

本次审计发现系统在公网暴露面、权限边界、SQL 构造及抗刷限流方面存在 **6 类高危/中危安全隐患**：

### 2.1 F12 浏览器直连与核心金融数据裸奔拖库风险（高危）

- **根因定位**：
  - `deploy/nginx.conf:35-43` 将 `/api/` 全部流量（除 `/api/session` 外）直接反向代理至 `127.0.0.1:8000`（`bp_api`）。
  - `web/next.config.mjs:8-13` 同样将 `/api/:path*` 无条件重写至 `http://localhost:8000/api/:path*`。
- **无鉴权暴露清单**：超过 25 个核心数据接口仅使用 `Depends(auth.optional_user)` 或完全无任何认证依赖：
  - `bp_api/valuation.py:165, 206, 232, 274, 304, 359, 387, 403, 436, 464`：指数估值列表、历史序列、分位统计、MVI 及叠加序列。
  - `bp_api/main.py:373, 519`：`/api/assets` 与 `/api/portfolios/demo`。
  - `bp_api/stocks.py:12, 50`：`/api/stocks/search`（全 A 股主数据）与 `/api/stocks/industries`。
  - `bp_api/basket.py:279, 349` 与 `bp_api/baskets.py:172, 231`：一篮子优化与回测引擎及示例篮子。
  - `bp_api/cffex.py:551, 559, 575`：CFFEX 期现与多期历史序列（`days` 上限达 3650）。
  - `bp_api/crypto.py:260` 与 `bp_api/crypto_futures.py:43, 150, 227`：加密跨资产相关性、合约榜与 5 分钟序列。
  - `bp_api/otc_api.py:50, 65, 99, 114, 138, 149, 170, 209, 230, 244, 262`：挂钩标的、日历、历史波动率、最新收盘价及示例簿记。
- **攻击面**：任意公网访客只需打开浏览器 F12 开发者工具复制请求 URL 与参数，即可编写简单 Python 脚本循环遍历 `code`、`days`、`offset`，在零登录、零令牌、零限流条件下批量拖走全站清洗后的行情、估值与量化衍生结果。

### 2.2 `/api/v1/*` 公开接口鉴权绕过漏洞（高危）

- `bp_api/public_api.py` 为 `/api/v1/*` 设计了基于 `bp_api_token` 的令牌鉴权体系（`auth.require_api_token`）及请求审计日志（`bp_api/main.py:206-223`）。
- 然而，`bp_api/valuation.py:165, 206, 232` 注册的 `/api/v1/valuation/indices`、`/api/v1/market/mvi`、`/api/v1/market/mvi/overlay` 以及 `bp_api/data_health.py:246` 的 `/api/v1/market/data-health` 均自行挂载了 `Depends(auth.optional_user)`，直接绕过了 `require_api_token` 令牌校验与配额约束，造成 `/api/v1/*` 鉴权体系名存实亡。

### 2.3 数据健康（HTTP 403）与统一资产池（HTTP 401/403 + 性能雪崩）权限错配（中危）

- **数据健康页面 403 死锁**：
  - `bp_api/data_health.py:149, 167, 190, 207, 229` 将 `/api/admin/data-health/*`（`overview`、`runs`、`sources`、`issues`、`replay`）全部锁死在 `Depends(auth.require_super_admin)`（仅匹配单一 `settings.admin_email`）。
  - 但前端 `web/app/admin/assets/page.tsx:101, 267, 518` 允许具备 `canManageAssets` 权限的普通资产管理员进入资产管理页并点击「数据健康」跳转 `/admin/market-data`，随后 `web/components/admin/DataHealthPanel.tsx:57-61` 并发请求上述 4 个接口，直接触发 **HTTP 403** 报错。同时，`bp_api/data_health.py:246` 提供的只读健康检查端点 `/api/v1/market/data-health` 未被任何前端页面消费，公网用户也无法查看平台数据健康与数据字典。
- **资产池鉴权与首屏全量查询**：
  - `bp_api/assets_unified.py:21` 将只读检索端点 `/api/assets/unified` 绑定为 `Depends(auth.require_asset_editor)`，普通研究用户或匿名用户访问即返回 401/403。
  - 同时 `web/components/UnifiedAssetsPanel.tsx:41-68` 在组件挂载后 250ms 自动以 `q=""`、`limit=60` 触发请求，强制 PostgreSQL 执行横跨股票（8,000+）、指数（500+）、基金（28,000+）、ETF（1,300+）的四表 `UNION ALL` + `count(*)` 全量扫描，严重消耗数据库 I/O。

### 2.4 原生 SQL f-string 拼接脆弱性（高危）

虽然当前业务代码大多在值的位置使用了 `%s` 占位符，但多处查询仍采用 Python f-string 动态拼接表名、列名、排序子句或 `WHERE` 条件：
- `bp_api/baskets.py:182-218`：`cur.execute(f"SELECT {_BASKET_LIST_COLUMNS} FROM bp_basket ... {_ALL_ORDER}")`
- `bp_api/stocks.py:28-36`：`cur.execute(f"SELECT ... FROM bp_stock_master WHERE {where} ORDER BY stock_code LIMIT %s OFFSET %s", ...)`
- `bp_api/market_risk.py:85-88`：`cur.execute(f"SELECT {column}, adjust, source, trade_date, close FROM {table} WHERE {column} = ANY(%s) ...")`
- `bp_api/repositories_otc.py:345, 376`：`cur.execute(f"SELECT {_DEAL_COLS} FROM bp_otc_deal ...")`

该模式缺乏编译期类型检查与 ORM AST 隔离，后续维护一旦将用户输入混入结构化模板极易演变为严重 SQL 注入漏洞。

### 2.5 进程内限流缺陷与注册弹窗遗留凭证泄露风险（中危）

- **进程内内存限流**：`bp_api/rate_limit.py:19-50` 仅通过模块级全局字典 `_hits: Dict[str, Deque[float]]` 记录 60 秒滑动窗口。在生产环境多 Worker 或进程重启场景下，限流状态无法跨实例共享，也无法支持单日 100 次硬配额（Quota）计数与原子扣减。
- **前端泄露测试账号文案**：`web/components/Navbar.tsx:626` 的 `RegisterDialog` 弹窗仍硬编码提示 `"测试公共账户名和密码都是test1"`，暴露了开发态弱测试凭证并误导公网用户。
- **缺失 GitHub OAuth 与防空号校验**：系统目前仅有邮箱+密码+TOTP 登录（`bp_api/main.py:233`），缺少针对 AI/MCP 开发者群体的 GitHub OAuth 2.0 流程，也无法核验「注册满 90 天 + 具备公开活动」等反机器号注册风控门槛。

---

## 3. 多源金融数据治理与质量审计

### 3.1 `akshare` 强耦合清点（共 12 个核心模块）

通过全仓静态扫描，以下 **12 个生产代码与运维脚本** 直接 `import akshare`：

| 序号 | 文件路径 | 行号 | 依赖用途 | 主要缺陷与隐患 |
|---|---|---|---|---|
| 1 | `bp_ingest/calendar.py` | 18 | `ak.tool_trade_date_hist_sina()` | 2027 年日历来源缺失，未对齐国务院最新休市安排 |
| 2 | `bp_ingest/cffex.py` | 31 | `ak.get_futures_daily()` | 强耦合第三方封装，易受网页结构变化影响 |
| 3 | `bp_ingest/risk_free.py` | 142 | `ak.bond_zh_us_rate()` | 反爬波动频繁，单点 429 阻断 10Y 国债收益率入库 |
| 4 | `bp_ingest/sources.py` | 18, 343, 822, 1171 | 股票/指数/外汇/期货多源适配器 | 单进程导入常驻内存膨胀 200–300MB；`90.{s}` 映射导致严重数据污染 |
| 5 | `bp_ingest/stock_industry.py` | 38 | 申万一级行业分类抓取 | 依赖东方财富/申万隐式封装，缺校验回退 |
| 6 | `bp_etl/adapters/sina.py` | 125, 208, 222 | 港股/美股/A 股新浪适配器 | 新框架仍未摆脱 `akshare` 底层包装 |
| 7 | `bp_api/repositories_otc.py` | 54 | `_load_akshare_trading_days()` | **Web API 运行路径直接 import `akshare`**，冷启动延迟与内存爆炸 |
| 8 | `scripts/backfill_cn_10y.py` | 35 | 10Y 国债历史回填 | 一次性回填脚本强依赖 `akshare` |
| 9 | `scripts/etf_quotes.py` | 109, 161, 202, 236 | ETF 历史与实时行情补采 | 多函数重复懒加载 `akshare` |
| 10 | `scripts/hk_stock_quotes.py` | 194 | 港股行情补充脚本 | 易因单 IP 限频中断 |
| 11 | `scripts/local_backfill_stocks.py` | 116 | 本地股票行情回填 | 新浪历史接口包装冗余 |
| 12 | `scripts/validate_candidates.py` | 31 | 候选池枚举校验 | 依赖外部实时接口做静态列表校验 |

### 3.2 `931743` 等指数历史点位污染与 78%+ 跟踪误差根因链

这是本平台当前最严重的生产级数据事故，呈现典型的**「上游代码映射错位 → 无交叉校验入库 → 下游按行数盲选数据源」**三级放大链条：

1. **一级根因（`secid` 前缀错配）**：
   `bp_ingest/sources.py:173-185` 的 `_static_cn_index_secid()` 将所有 `930`、`931`、`932`、`H30` 开头的指数硬编码映射为 `90.{s}`（例如 `931743` 被映射为 `90.931743`）；而 `scripts/index_quotes_free.py` 中的候选探测逻辑证实东财对中证半导体材料设备指数 `931743` 的正确 `secid` 为 `2.931743`（或走中证官网 `csindex_perf`）。
   - **量级灾难**：`90.931743` 在东财拉回的是另一个完全无关的标的，2026-07-29 至 2026-11-20 共写入 77 条错误 `cn_index_em` 数据，点位区间仅为 **759.80 ~ 1,026.95**；而同期中证官网 `csindex_perf` 与 `cn_index_xueqiu` 的真实点位为 **5,884.52 ~ 8,009.16**（2026 年高点达 **13,246.87**），产生 **8~10 倍的量级污染**。同类映射错误也污染了 `931790`（`cn_index_em` 误报 `732~853`，真实点位 `7,016~8,473`）。

2. **二级放大（读侧无清洗去重与断档校验）**：
   - `bp_api/repositories_valuation.py` 直接读取 `bp_index_quote_daily`，缺乏基于权威源（`csindex_perf` / `cni_index`）的偏离度熔断（如单日跨源偏离 >15% 隔离）。
   - `scripts/compute_fund_risk.py` 在为挂钩基金选择基准指数行情源时，按 `ORDER BY count(*) DESC, source` 挑选历史行数最多的源，导致其选中了已断更的 `cn_index_xueqiu`（停留在 2026-11-12）或被污染的 `cn_index_em`，在拼接收益率时产生虚构的 **-88% / +800% 单日假跳变**。

3. **三级爆发（基金跟踪误差全线失真）**：
   受上述基准污染影响，`bp_fund_risk.tracking_error_1y` 在所有挂钩 `931743` 的 ETF（`SH560780`、`SH562590`、`SZ159516`、`SZ159558`、`SZ159327`）上全部飙升至 **78.75% ~ 79.01%**；挂钩 `930914` 的基金跟踪误差飙升至 **381% ~ 413%**；`932456`、`931790`、`980030`、`980017` 相关基金跟踪误差高达 **71% ~ 83%**，彻底丧失投研可信度。

### 3.3 中证全指（`000985`）历史估值缺失与公募基金全市场覆盖缺口

- **`000985` 估值断层**：尽管 `bp_index_quote_daily` 已存有自 2017-01-01 起的 2,424 个交易日点位（`csindex_perf`），但 `bp_index_valuation_daily` 与 `bp_index_valuation_series` 中 `000985` 仅有 **38 行**（`2026-11-02 ~ 2026-12-23`），原因在于：
  1. 主估值适配器 `bp_ingest/valuation_pingan.py` 未覆盖 `000985`；
  2. 备选源 `bp_ingest/csindex_value.py:29-33` 依赖中证官网 `indicator.xls`（仅滚动保留最近 20 个交易日），且官方文件不包含 `PB` 与 `ROE`，导致 `000985` 长期呈现 `pb = NULL`、`roe_ttm = NULL`、`pe_static` 断档，无法参与全市场估值矩阵与 MVI 历史长周期回测。
- **公募基金主数据与净值**：`bp_fund_master` 缺少统一的 `benchmark`（业绩比较基准）字段，且 28,000+ 只公募基金的基金经理、最新份额规模及全量复权净值（`unit_nav` / `acc_nav`）缺乏去 `akshare` 化的高频增量治理通道。

### 3.4 断更、缺失与双编号指数未治理

- 通过对 `bp_index_quote_health` 的审计，当前存在：
  - **1 只长期断更指数**：`721638`（自 2026-11-20 起彻底停止更新）；
  - **16 只永久缺失或不可用指数**：包括用户明确指出的 **`SGASIATECP`（新交所泛东南亚科技指数）**，以及 `SGEMASIAUP`、`SGESHAU`、`FIGPCSP006`、`FIGPCCH003`、`FI888888`、`FIWISAUNT`、`HSBBAC`、`FAG`、`FIMCI`、`CZC000201`、`DCEDCESMFI`、`INESC`、`SPGOGUP`、`TPX`、`VN30`。由于主数据表未区分「活跃指数」与「已退市/无上游源退役指数（`status = 'retired'`）」，健康监控面板长期将其误报为系统故障。
  - **双编号与跨平台映射缺失**：同一指数在沪深两市（如 `000xxx` 与 `399xxx`）或中证/国证不同代码体系下的别名映射缺失，尚未建立规范化的 `bp_index_alias` 别名表。

### 3.5 2027 年 A 股交易日历与国务院办公厅通知冲突

审计 `bp_trading_calendar`（`market = 'CN'`）发现：`2019-01-01 ~ 2026-12-31` 为 `official` 状态，而 `2027-01-01 ~ 2028-12-21` 仍为基于启发式规则生成的 `estimated` 状态。经逐日核对国务院办公厅 **2027 年部分节假日安排通知（`国办发明电〔2026〕10号`）**，存在 **7 处关键日期错误**：

| 日期 | 星期 | 当前数据库状态 (`is_trading`) | 国务院 `国办发明电〔2026〕10号` 真实安排 | 应修正状态 | 对系统的直接影响 |
|---|---|---|---|---|---|
| `2027-02-05` | 周五 | `true`（误作交易日） | **春节除夕休市**（春节连休 02-05 ~ 02-13） | **`false`** | 2027 春节后 OTC 敲出观察日顺延、BUS252 天数计算少减 1 天 |
| `2027-04-06` | 周二 | `false`（误作休市） | 清明节仅 `04-03 ~ 04-05` 放假，**04-06 开市** | **`true`** | 清明节后首个观察日错误顺延至 04-08 |
| `2027-04-07` | 周三 | `false`（误作休市） | **正常交易日** | **`true`** | 影响 `BUS252` 计息与敲出日期序列 |
| `2027-06-10` | 周四 | `false`（误作休市） | 端午节仅 `06-09` 放假 1 天，**06-10 开市** | **`true`** | 端午节周交易日数少算 2 天 |
| `2027-06-11` | 周五 | `false`（误作休市） | **正常交易日** | **`true`** | 同上 |
| `2027-09-16` | 周四 | `false`（误作休市） | 中秋节仅 `09-15` 放假 1 天，**09-16 开市** | **`true`** | 中秋节周交易日数少算 2 天 |
| `2027-09-17` | 周五 | `false`（误作休市） | **正常交易日** | **`true`** | 同上 |

*(注：2027 年周末调休上班日 `01-31`、`02-14`、`05-08`、`09-26`、`10-09` 虽为国家调休工作日，但沪深交易所休市，仍维持 `is_trading = false`。)*

### 3.6 加密货币管线停滞与 Binance 30 天留存危机

1. **全链路数据停滞**：`bp_crypto_corr_daily` 与 `bp_crypto_price_daily`（含 `dxy_em`）自 `2026-12-15` 起断更；`bp_crypto_futures_snapshot_5m`（69 个超表分片）目前为 **0 行**；`bp_crypto_contract_daily`（2026-10-16 ~ 2026-11-28，共 2,228 行）中 **100% 的 `oi_notional_close` 字段为 `NULL`**。
2. **30 天滚动留存风险**：`bp_crypto_top_ratio_history` 仅更新至 `2026-11-30`，存量保有 **76,979 行**极有价值的跨期历史记录。由于 Binance Futures Open Interest History 与 Top Trader Long/Short Ratio 接口仅开放最近 30 天窗口，**任何全量删表重跑（TRUNCATE）操作都将不可逆地销毁 30 天前的历史数据**，必须强制实施增量 `UPSERT` 永久保留历史并配合腾讯云广州经新加坡/香港中继节点（`relay_sg` / `relay_prologue`）高时效拉取。

---

## 4. UI/UX 与前后端交互缺陷摘要

1. **页面结构与命名割裂**：估值页面位于 `/valuation` 而非规范路径 `/index-valuation`；`/dashboard` 缺乏左侧 TOC 目录且强行将「示例组合/示例篮子」置顶；`/crypto` 顶部堆积 5 张无实际挖掘价值的汇总卡片。
2. **视觉与字体规范混乱**：`web/app/globals.css:133-138` 与各页面内联字号（如 `valuation-v2.tsx:591` 使用 `fontSize={9}`）冲突严重；图表存在标签重叠（如 PE 轴标题与刻度重叠、红利图表轴碰撞）；切换指数与窗口时直接硬切（`animation: false`），缺乏平滑过渡动画。
3. **冗余文案与内部术语泄露**：
   - `/valuation` 残留 `"数据截至 2026-12-22 估值自 2026-11 起"`、`"样本 N 点 · 均值 ..."`、`"虚线为 P20 / P50 / P80"`、`"周频 · 双仪表盘 · 每日 23:50 更新"` 等大量噪点文案；
   - `/builder`（`BasketAssets.tsx:88, 124, 144`）频繁向普通投资者暴露 `"待拉取"`、`"后复权 hfq"` 等工程内部实现术语。
4. **方法论单薄**：`web/app/methodology/page.tsx:44` 仅渲染单篇 `methodology.mdx`，无法系统承载「指数估值、风险平价、股指期货、加密货币、场外衍生品定价」五大核心量化板块。
