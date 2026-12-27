# Balanced Portfolio

[![CI](https://github.com/hxlog/balanced-portfolio/actions/workflows/ci.yml/badge.svg)](https://github.com/hxlog/balanced-portfolio/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

**Balanced Portfolio** 是基于风险平价理论的多资产组合管理、回测与二级市场研究平台：指数估值与日频 MVI、风险平价/一篮子回测、CFFEX 股指期货、加密合约与因子 IC、宏观利率、OTC autocallable 定价，以及 `/api/v1` 对外数据 API 与 MCP 服务（GitHub OAuth 2.1）。仅用于研究与学习，不构成投资建议。

- 站点：<https://xushilu.com>
- 架构与治理：`docs/design/refactor-architecture-and-governance.md`、`docs/adr/`
- 对外 API 契约：`docs/API.md`　｜　数据口径：`docs/data-sources.md`
- 本轮重构进度与红蓝审计：`docs/audit/2026-12-27-refactor-progress.md`、`docs/audit/2026-12-27-data-layer-audit.md`、`docs/audit/curl-pentest-checklist.md`

## 主要功能

| 模块 | 路径 | 说明 |
|---|---|---|
| 指数估值 | `/index-valuation`、`/index-valuation/[code]` | 521 只指数的 PE/PB/股息率/ERP 多窗口分位、Valuation Band、行业热力、估值矩阵、跟踪基金与成分；日频 **MVI v2**（`mvi_daily_v2`，0.70 估值分 + 0.30 风险分，样本外门禁通过后只读发布视图 `bp_mvi_published`） |
| 风险平价组合 | `/dashboard`、`/builder` | 四象限组合四种方法（默认 `quadrant_inner_sharpe_outer_rp`）与一篮子六种方法（`risk_parity` / `max_sharpe` / `max_sortino` / `min_variance` / `equal_weight` / `risk_budget`）；扣费、换手、历史压力窗口归因、无未来函数 |
| 股指期货 | `/cffex` | IF/IH/IC/IM 与挂钩指数同交易日收盘快照、基差/年化升贴水（`basis = S − F`，正值=贴水）、历史分位与展期成本 |
| 加密货币 | `/crypto` | BTC/ETH 双币资金费率、大户多空比、OI 名义；全市场 `BINANCE_TOTAL` OI；因子前瞻 3/7/14/30D Rank IC/ICIR（公开只读 `bp_crypto_ic_published`）；滚动相关性；DXY 事后位移对照（非因果） |
| 宏观利率 | `/macro` | 中/美收益率曲线、期限利差、GZ 利差与流动性，只读 `ads.macro_*` 并经 `bp_source_policy(allow_web)` 过滤 |
| OTC 定价 | `/otc-derivatives-pricing` | 雪球/凤凰/气囊/障碍；Monte Carlo、解析/积分法（PDE 尚未实现，不静默降级）；ACT365/BUS252 双时钟；2027 官方交易日历、观察日/支付日（T+1）与 BUS252 |
| 公开数据页 | `/assets`、`/data-health`、`/data-dictionary` | 懒加载资产池检索；全局数据新鲜度/ETL 进度/待补缺口/源健康/质量问题/每日审计；表域与数据集血缘 |
| MCP / API | `/mcp`、`/api/v1/*` | 14 个只读 MCP 工具（Streamable HTTP + OAuth 2.1 / GitHub OAuth）；`/api/v1` 统一信封 `{data, meta, error}`、CSV 导出、API Token（`bp_live_*`）与每令牌 60 次/分 + 8 并发限流 |
| 方法论 | `/methodology` | 五篇可复核方法说明（估值分位、风险平价/篮子、CFFEX 基差、加密 IC、OTC 双时钟与引擎边界） |

## 系统架构

```text
公开数据源（东财/腾讯/新浪/中证/国证/中债/Binance/Yahoo/CFFEX 官网… 直连 HTTP；无 akshare 依赖）
  ├─ bp_ingest   旧链采集/清洗/估值/宏观/加密/CFFEX + 调度任务
  └─ bp_etl      统一行情 ETL：a_stock / hk_stock / etf / fund_nav / legacy_index（波次追赶 + 质量治理）
                     ▼
        PostgreSQL 18 + TimescaleDB（生产库 bp_next）── bp_quote_clean（回测唯一事实源）
                     ▲                                │
   Next.js 16 web (:3000，公网唯一入口)               │ 127.0.0.1:8000（内网回环，X-Internal-Secret）
   ├─ web/proxy.ts 网关 + bp_bff_sig Cookie + 同源/限流校验
   ├─ /api/bff/*        同源 BFF：Drizzle 或 FastAPI
   ├─ /api/v1/*         Next 自实现（Drizzle）或转发 FastAPI
   ├─ /api/mcp、/oauth/*、/.well-known/*、/api/auth/github/*
   └─ SSR："use cache" + cacheTag/cacheLife
                     ▼
            bp_api FastAPI（量化/回测/OTC/只读聚合 + /api/v1 API Token）
```

- **Nginx 只做一件事**：全部流量 `location /` → `bp_web`（`deploy/nginx.conf`）。FastAPI 只监听 `127.0.0.1:8000`，配置 `BP_INTERNAL_SECRET` 后所有 `/api/*`（除 `/api/health`）以及 `/docs`/`/openapi.json` 都要求 `X-Internal-Secret`。
- **任务**：生产用 Redis + Celery（worker/beat）；本地 `BP_TASK_MODE=inline` 走 FastAPI `BackgroundTasks`。`bp_etl` 常驻进程负责行情波次与追赶，其余采集由 `/etc/cron.d/bp-*` 调度。
- **生产进程**（PM2）：`bp-api`、`bp-web`、`bp-worker`、`bp-etl`、`bp-beat`。

## 数据口径与治理要点

- **回测单一事实源**：`bp_quote_clean`。非 CNY 资产先按 `fx_sina` 当日汇率折算人民币；以 A 股交易日历重建面板；内部缺口线性插值（`fill_flag=interp`）；保留前导空白；尾部缺口/汇率缺失抛错；基于清洗价重算收益率。
- **复权口径**：全站仅 `bfq` / `hfq`；`qfq` 已于 2026-12-27 永久移除（`ddl/100_drop_qfq.sql`），API 传入 `adjust=qfq` 返回 `400 invalid_parameter`。
- **发布门禁**：公开的派生分数只读已审批视图——日频 MVI 只走 `bp_mvi_published`（旧周频 `bp_market_valuation_index` 永不作兜底）；加密因子 IC 只走 `bp_crypto_ic_published`（研究表 `bp_crypto_factor_ic_daily` 不公开、不自动发布）。
- **来源政策默认拒绝**：`bp_source_policy` 按 `(dataset, source)` 控制 `allow_web` / `allow_mcp` 且要求 `reviewed_at IS NOT NULL`；宏观公开读取走 `ads.macro_latest` / `ads.macro_history` 并逐来源过滤；`/api/v1/market/bond-yield` 无放行来源返回 `403 source_not_allowed`。
- **数据新鲜度**：`bp_data_freshness` 是全局徽标唯一事实源（11 类数据集），`GET /api/v1/market/data-freshness` 只读表 + 60s 缓存。
- **迁移纪律**：`ddl/schema.sql` 为 01–50 合并基线；51–109 按编号单独应用（`python scripts/apply_migration.py ddl/NN_*.sql --db bp_next`），`deploy/deploy.sh` 不跑迁移。已应用历史迁移不重跑；90/95/96/97 等含 `bp_next` 库守卫。

## 技术栈

| 层 | 技术 |
|---|---|
| 前端 | Next.js 16（App Router、`cacheComponents`、`proxy.ts`）、React 19、Tailwind v4、Radix UI、ECharts 6、TanStack Query、Drizzle ORM、zod、next-themes |
| 后端 | FastAPI、psycopg3、NumPy/SciPy/pandas、PyJWT + bcrypt + pyotp（TOTP） |
| 数据 | PostgreSQL 18 + TimescaleDB、Redis（缓存/限流/Celery） |
| 任务 | Celery worker/beat（可选降级 BackgroundTasks）、PM2、cron.d |
| 数据采集 | 直连公开 HTTP 源（`bp_ingest/sources.py`、`bp_etl/`），零 akshare（个别历史 ETL 适配器仍惰性 import，属遗留目标） |
| 测试/CI | pytest（`bp_api/tests`）、Vitest（`web/lib/**/*.test.ts`）、tsc、`next build`；Python 3.13 / Node 24 |

## 本地开发

```bash
# 后端（127.0.0.1:8000）
python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
python -m pytest bp_api/tests -q
uvicorn bp_api.main:app --host 127.0.0.1 --port 8000 --reload
python -c "from bp_api.main import app; print(len(app.routes))"   # 路由导入冒烟

# 前端（:3000）
cd web && npm ci --legacy-peer-deps
npm run dev
npm run typecheck
npm test                 # vitest run（只收 web/lib/**/*.test.ts）
npm run build            # next build --turbopack

# 数据任务（需数据库/环境；迁移见上）
python -m bp_ingest ping
python -m bp_etl run --dataset a_stock --adjust hfq --json   # dataset: a_stock/hk_stock/etf/fund_nav/legacy_index
python -m bp_ingest.crypto_oi_ic            # dry-run；--apply 写库 + 新鲜度
python -m scripts.recompute_all_baskets     # dry-run；--apply 回填篮子 latest_result provenance
```

提交前 CI 同口径：`python -m pytest bp_api/tests -q`、`cd web && npm run typecheck && npm test && npm run build`。

### 关键环境变量（`.env`，不入库；模板见 `.env.example`）

- 数据库：`PGHOST/PGPORT/PGUSER/PGPASSWORD/PGDATABASE`（`bp_next`），或 Next Drizzle 的 `DATABASE_URL` / `BP_WEB_DATABASE_URL`（+ 可选 `BP_WEB_DB_NAME`、`BP_WEB_DB_POOL_MAX`）
- 安全：`BP_JWT_SECRET`（≥32 字符，必填）、`BP_INTERNAL_SECRET`（Next↔FastAPI 内部头；配置后强制生效）、`BP_BFF_SECRET`、`BP_API_TOKEN_PEPPER`、`BP_INTERNAL_REVALIDATE_TOKEN`
- 运行：`BP_TASK_MODE=celery|inline`、`BP_ETL_MODE=off|shadow|on`、`BP_ETL_L3`（默认 off）、`BP_SITE_URL`、`BP_API_BASE`、`BP_CORS_ORIGINS`（默认仅本地；`*` 会被丢弃）
- MCP/OAuth：`BP_GITHUB_CLIENT_ID`、`BP_GITHUB_CLIENT_SECRET`、`BP_GITHUB_SESSION_SECRET`
- 限流/配额：`BP_API_RATE_LIMIT_RPM`（默认 60）、MCP 配额每日 100 次/账户（`bp_mcp_quota_daily`）

## 部署与运维

详细运维速查见 `deploy/OPS.md`；生产 PM2 配置 `deploy/ecosystem.config.cjs`，Nginx 模板 `deploy/nginx.conf`。

```bash
# 服务器（/opt/balanced-portfolio；先 source .env）
cd web && npm ci --legacy-peer-deps && npm run build
pm2 restart bp-api bp-web bp-worker bp-etl bp-beat --update-env
python -m scripts.recompute_all_baskets --apply     # 部署/迁移后回填篮子 provenance
python scripts/apply_migration.py ddl/109_dataset_lineage_seed.sql --db bp_next   # 仅新迁移
```

- 定时任务：`deploy/cron.d/bp-*` 安装到 `/etc/cron.d/`（含 `bp-mvi-daily`、`bp-binance-duo`、`bp-crypto-oi-ic`、`bp-bj-stocks`、`bp-quality-resolve` 等）。
- 备份/回退：数据库保留旧库 `postgres` 回退（见 `docs/adr/0001-isolated-market-data-cutover.md`）；部署前备份现网代码树与 nginx 配置。

## 对外接口与 MCP

- `/api/v1/*`：16 个文档化端点（行情日线/最新/跨市场历史/外汇/基金净值、指数估值/分位/详情、估值快照与历史、10Y 国债收益率、风险指标、MVI、数据新鲜度与健康），统一信封与错误码，支持 `?format=csv`。完整契约、scope、错误码与限流见 **`docs/API.md`**。
- MCP：`POST /mcp`（或 `/api/mcp`）Streamable HTTP，JSON-RPC 2.0，14 个只读工具；OAuth 2.1 发现位于 `/.well-known/oauth-protected-resource/mcp` 与 `/.well-known/oauth-authorization-server`；`/mcp` 页面提供工具清单与配置示例。

## 验证状态（2026-12-28）

- 后端：`pytest bp_api/tests -q` → **1377 passed, 49 skipped**（16 subtests）。
- 前端：`npx vitest run` → **492 passed, 12 skipped**；`npm run typecheck` 通过；`npm run build` 成功。
- 生产：Playwright 45/45（15 路由 × 桌面浅色/桌面暗色/移动浅色，console error 0、4xx/5xx 0、无溢出）+ 12/12 真实暗色；curl 安全回归 28/28（`docs/audit/curl-pentest-checklist.md`）。
- 红蓝对抗审查（5 区域 46 条 findings 全部复现确认并修复）记录在 `docs/audit/2026-12-27-refactor-progress.md` §5e–5f。

## 许可与免责声明

Apache-2.0（见 `LICENSE`）。本项目仅用于研究与学习，所有数据来自互联网公开数据抓取与聚合，不保证准确性、完整性与时效性；回测/估值/定价结果不构成任何投资建议。OTC 模块术语与参数命名参考 [pricelib](https://gitee.com/lltech/pricelib)，运行时不依赖该库。
