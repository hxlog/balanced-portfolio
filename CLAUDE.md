# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

Balanced Portfolio 是基于桥水风险平价理论的投资组合管理、回测与二级市场研究平台：风险平价/一篮子回测、指数估值与日频 MVI、CFFEX 股指期货、加密合约、宏观利率、OTC autocallables 定价，以及 `/api/v1` 数据 API 与 MCP 服务。2026-12 起处于全站重构期（目标见 `docs/design/refactor-architecture-and-governance.md`、`docs/superpowers/specs/2026-12-26-balanced-portfolio-design.md`、`docs/adr/`；未完成差距见 `docs/audit/03-web-gap-2026-12-26.md`；工作区有大量未提交改动）：

```
数据源(东财/腾讯/新浪/中证/国证/Binance/Yahoo/中债… 直连 HTTP；requirements.txt 已无 akshare)
  ├─ bp_ingest  旧链：指数/商品/汇率/CFFEX/加密/估值/宏观 + 清洗 + 调度
  └─ bp_etl     统一行情 ETL：a_stock / hk_stock / etf / fund_nav / legacy_index（波次追赶）
                     ▼
       PostgreSQL 18 + TimescaleDB（生产库已切到 bp_next，2026-12-27；旧库 postgres 保留回退，见 docs/adr/0001）
                     ▲                         │
   Next.js 16 web (:3000, 公网唯一入口)        ▼ 内网回环 127.0.0.1:8000
   ├─ web/proxy.ts 网关 + bp_bff_sig Cookie   bp_api FastAPI（量化/回测/OTC/只读聚合）
   ├─ /api/bff/* 同源守卫 → Drizzle 或 FastAPI   └─ register_routes 模块 + /api/v1(API Token)
   ├─ /api/v1/* 部分由 Next+Drizzle 自实现（web/lib/proxy-routing.ts 的 NEXT_V1_PATHS）
   ├─ /api/mcp、/api/auth/github/*、/oauth/*、/well-known/*
   └─ SSR："use cache" + cacheTag/cacheLife
```

`deploy/nginx.conf` 已把全部流量转给 Next（不再有 `/api/* -> :8000` 直通）；FastAPI 只监听 `127.0.0.1:8000`，配置 `BP_INTERNAL_SECRET` 后所有 `/api/*`（除 `/api/health`）都要求 `X-Internal-Secret`（`bp_api/internal_guard.py`；Next 服务端 fetch 经 `web/lib/session-server.ts:internalHeaders()` 附带）。生产用 Redis + Celery；本地 `BP_TASK_MODE=inline` 走 FastAPI `BackgroundTasks`。仓库**没有** `docs/architecture.md`；README/OPS 引用的 `docs/deployment.md` 也不存在（部署说明实际在 `README.md` 与 `deploy/OPS.md`）。

其他口径来源：`docs/data-sources.md`（行情/汇率）、`docs/design-system.md` 与 `docs/design/2026-11-27-unified-redesign/design-system.md`（前端规范）、`docs/design/2026-12-27-product-prototype.md`（首页/导航原型）、`docs/API.md`（对外 v1）、`docs/BASKET.md`；`web/AGENTS.md` 是 `next dev` 自动生成的 Next 16 规则（写代码前读 `web/node_modules/next/dist/docs/`）。

## Common commands

```bash
# 后端
uvicorn bp_api.main:app --host 127.0.0.1 --port 8000 --reload
python -c "from bp_api.main import app; print(len(app.routes))"   # 路由导入冒烟 (CI 也跑)

# 前端 (Next.js 16 + Turbopack, port 3000)
cd web && npm ci --legacy-peer-deps        # 或 npm install --legacy-peer-deps (必须带此参数)
cd web && npm run dev
cd web && npm run build                    # next build --turbopack (CI 也跑)
cd web && npm run typecheck                # tsc --noEmit (CI 也跑)
cd web && npm test                         # vitest run；只收 web/lib/**/*.test.ts (约 40 个)
cd web && npx vitest run lib/rebalance-calc.test.ts

# 后端测试 (合成 GBM 行情夹具, 见 bp_api/tests/conftest.py；CI 无 DB/Redis 依赖)
python -m pytest bp_api/tests -q
python -m pytest bp_api/tests/test_backtest.py -q          # 单文件
python -m pytest bp_api/tests -k no_future -q              # 关键字
# 真实 PG 语义测试按环境变量门控(不设即 skip): BP_TEST_DSN (test_asset_status/test_fx_cleaning)、
# BP_MIG_TEST_DSN / BP_MIG_TEST=1 (迁移集成测试，目标库名须含 test/mig)；流程见 deploy/OPS.md
# 前端 MCP 集成测试: BP_QUOTA_INTEGRATION=1 / BP_TOOLS_INTEGRATION=1 / BP_OAUTH_INTEGRATION=1 (需本地 PG)

# 旧链 ingest
python -m bp_ingest ping
python -m bp_ingest run                                   # 增量更新全部标的
python -m bp_ingest run --symbols 000300 HSI --no-clean
python -m bp_ingest clean                                 # 重建 bp_quote_clean
python -m bp_ingest schedule                              # 每 6h 定时调度
python -m bp_ingest cffex-backfill [--full|--recompute-premium]
python -m bp_ingest cffex-incremental

# 统一行情 ETL (bp_etl；BP_ETL_MODE=off|shadow|on 控制是否写库，默认 off)
python -m bp_etl run --dataset a_stock --adjust hfq --json   # dataset: a_stock/hk_stock/etf/fund_nav/legacy_index
python -m bp_etl run --dataset etf --waves 3 --force
python -m bp_etl service                                     # PM2 bp-etl 常驻调度(波次+无限追赶)
python -m bp_etl health [--dataset etf]
python -m bp_etl rebuild --dataset all --mode delta          # 夜窗(默认 01:00-05:00) 历史重建
python -m bp_etl verify --out /tmp/etl-verify.json

# Celery (生产; 本地 inline 模式不需要)
celery -A bp_api.workers.celery_app.celery_app worker --loglevel=INFO --concurrency=2
celery -A bp_api.workers.celery_app.celery_app beat

# 数据库
psql -h localhost -U postgres -d balanced_portfolio -f ddl/schema.sql   # 01-50 合并基线
python scripts/apply_migration.py ddl/96_mvi_evidence.sql --db bp_next  # 51-99 按编号单独应用
```

提交前必跑：`python -m pytest bp_api/tests -q`、`cd web && npm run typecheck`、`cd web && npm test`、`cd web && npm run build`（CI 同口径，见 `.github/workflows/ci.yml`：Python **3.13** / Node **24**；backend 另跑 `python -m bp_ingest --help` 与 FastAPI app 导入冒烟）。

## 数据流与行情口径（修改回测/行情前必读）

- **回测单一事实源仍是 `bp_quote_clean`**：组合回测只读它，绝不直接读原始表。原始行情按资产来源分表：旧链指数在 `bp_index_quote_daily`（TimescaleDB hypertable，键含 `(symbol, source, adjust, trade_date)`），v3 资产在 `bp_stock_quote_daily` / `bp_etf_quote_daily` / `bp_fund_nav_daily`（配套主数据 `bp_index_master`/`bp_stock_master`/`bp_etf_master`/`bp_fund_master`；`bp_index_master.status` + `bp_index_alias` 管别名与退役）。
- **v3 → 回测的桥接**：`ddl/77` 给 `bp_index_config` 加 `managed_by='bp_etl'`，`scripts/seed_etl_assets.py` 为 v3 资产生成 `symbol@etl_a_stock|etl_hk_stock|etl_etf` 等配置 key；`quant/cleaning.py` 的 `_ETL_RAW_TABLE` 把 `etl_*` source 映射到 v3 原始表（如 `etl_etf`→`bp_etf_quote_daily.etf_code`），清洗结果仍写 `bp_quote_clean`。L3（v3 资产接入清洗/回测）总开关 `BP_ETL_L3` 默认 **off**（避免旧 ingest 全量清洗时扫 9,430 只）。旧 source（`etf_em`/`etf_tx`/`cn_index_sina`…）清洗时会合并同表 fallback source 的增量行（配置 source 落后时补齐，见 `_LEGACY_RAW_TABLE`）。
- **清洗规则**（`bp_api/quant/cleaning.py`，由 `bp_ingest clean` 或 ingest/ETL 钩子刷新）：**非 CNY 资产先按当日新浪汇率折算成人民币**（`fx_rate` 审计列；`fx_sina` 唯一汇率口径，不与中行聚合）→ 以 A 股交易日历重建面板 → 有左右锚点的内部缺口线性插值（`fill_flag=interp`）→ 保留前导空白（由回测 effective_start 处理）→ 尾部无右端锚点的缺口/汇率尾部缺失抛 `MissingFxRate` 报错 → 基于清洗价重算收益率，保证协方差/净值/回撤/归因同口径。插值价 ≠ 可成交价。无汇率日不产出清洗行；`crypto_yfinance`/`dxy_em`/`gold_comex_em` 恒不折算（原生 USD 即 `/crypto` 口径）；VND 无可用汇率对，该资产清洗表被清空。**本地跑完 `clean` 后若未发布生产，生产旧版本会在下个增量周期把折算结果覆写回原币口径**（处置见 `deploy/OPS.md`）。
- **复权口径**：回测/清洗只用 `bp_index_config.adjust` 指定的**回测主口径（hfq）**；全站只保留 bfq/hfq 两种口径，**qfq 已于 2026-12-27 彻底停止使用并删除**（代码/枚举/数据/`bp_qfq_state`/`bp_qfq_anchor` 全部移除，见 `ddl/100_drop_qfq.sql`；历史 qfq 行备份在 `/root/qfq_backup_20261227/` 与 `*_qfq_bak_20261227` 备份表）。港股/ETF 的 hfq 基准由锚定源 + 重锚保证（见下节）。
- **收盘确认**：盘中今日行不入库；A 股/ETF 上海时区 15:10（`BP_CLOSE_CONFIRM_HHMM`）后、港股 16:15 后、`/crypto` 用 `BP_CRYPTO_CLOSE_CONFIRM_HHMM=1600`（ET）后才认当日收盘。CFFEX 快照要求期货品种与挂钩指数同交易日齐全且收盘已确认。
- **COUNT 分级不变式**：`bp_asset_data_status.raw_rows/clean_rows` 仅由 `refresh_asset_status(with_count=True)` 校准（ingest 推进日门控 + 管理端「刷新状态」）；probe/保存/单资产 sync 等热路径 `with_count=False` 仅 MAX（`first_clean_date` 也只由 `with_count=True` 写），不得重新引入 COUNT。
- **币种/可添加性**：`bp_index_config.currency` 是非 CNY 资产 builder 沉底+确认弹窗的依据；`bp_data_source.is_addable=FALSE`（如 `futures_cffex`）不可从 admin 添加。资产 key 全栈通用：`{symbol}@{source}`（如 `000300@cn_index_em`）。
- **数据新鲜度**：`bp_data_freshness` 是 8 类数据（a_stock/hk_stock/etf/fund_nav/cffex/index_quotes/index_valuation/mvi）全局徽标唯一事实源，由任务完成时写入；`GET /api/v1/market/data-freshness`（`bp_api/freshness.py`，匿名可读）只读表 + 60s 进程内缓存，按交易日历 expected_date 判 ok/lagging/stale。
- **发布门禁**：对外公开的派生分数只读已审批视图 —— 日频 MVI 只走 `bp_mvi_published`（`ddl/88`/`96`），加密因子 IC 只走 `bp_crypto_ic_published`；未过样本外检验/未审批的研究表（`bp_mvi_daily`、`bp_crypto_factor_ic_daily`）只在后台可见，**旧周频 `bp_market_valuation_index` 永不作公开兜底**。宏观公开读取（`ads.macro_latest`/`ads.macro_history`）须经 `bp_source_policy` 过滤（`allow_web=true AND reviewed_at IS NOT NULL`，默认拒绝，见 `ddl/90`/`94`）。

## 回测与优化引擎（`bp_api/quant/`）

- **四象限组合**四种优化方法，前端 `web/lib/api.ts` 的 `METHOD_OPTIONS` 必须与后端一致：`quadrant_inner_sharpe_outer_rp`（默认，象限内最大 sharpe/sortino × 象限间 ERC）、`all_risk_parity`、`all_max_sharpe`、`sharpe_sq_risk_budget`。ERC/风险预算用 Spinu 循环坐标下降(CCD)；最大比率用 SLSQP（支持 cov/mean 预算 + 上次权重热启动 `x0`）；`_regularize_cov` 做收缩+ridge 防退化协方差。
- **一篮子组合**（`quant/basket.py`，不划象限）六种方法：`risk_parity`、`max_sharpe`、`max_sortino`、`min_variance`、`equal_weight`、`risk_budget`（默认风险预算=等风险贡献）。回测 `run_basket_backtest` 复用 `backtest.py` 的再平衡语义，并按换手扣交易成本（默认佣金 0.03%、滑点 0.10%、卖出印花税 0.10%）。持久化表 `bp_basket`（含 `is_demo` 示例篮子，`ddl/70`/`78`）；`bp_api/basket.py` 是**无状态** optimize/backtest 端点（`/api/basket/optimize|backtest`），`bp_api/baskets.py` 是存储 CRUD（`/api/baskets*`）。
- **无未来函数**：`backtest.py` 用前缀和(cum1/cum2)做滚动增量矩（每日窗口预算 O(n²)）；当日 NAV 用当日收益更新，次日才用新权重。`test_backtest.py` 固定约束：篡改某日之后的收益不得改变该日之前的净值/持仓。`test_mvi_no_leak.py` 锁定估值/MVI 的 PIT 不泄露。
- 成分逐步纳入：不足 `min_window`（默认 60）历史的品种权重为 0，不拖后整体 effective_start。
- **「行情未覆盖」判定的唯一来源是 `quant/coverage.py`**（`compute_coverage`）：某标的首个「真正拿到权重」的交易日 = 滚动窗口攒够 `min_window` 个真实收盘日的那天，`covered_at_start = first_covered_date <= effective_start`；复用 `backtest._union_calendar` + 窗口判据，并有断言锁死「自己算的 effective_start == 引擎算的」——**禁止**在前端或别处用 `first_clean_date > effective_start` 近似。三处消费：落库 `bp_backtest_coverage`（`run_and_save`，method 无关）、`GET /api/portfolios/{id}` 顶层 `coverage`、`POST /api/coverage/preview`（不落库）。
- 再平衡：任一品种漂移偏离目标 > `rebalance_band`（绝对值，默认 5pp，两位小数显示 5.00%）→ 整体回到当日最优目标。
- 组合默认无风险利率取 `bp_admin_settings.default_risk_free_rate`（缺省 0.015 = 1.50%，超管经 `/api/bff/admin/settings` 修改，`repositories.get_default_risk_free_rate`）；组合行上的参数为唯一执行口径，允许显式 0。
- 对比基准注册表在 `repositories.BENCHMARKS`：bond6040 / HSI / 000300 / 000510 / 000905 + 三只人民币计价 QDII ETF 基准 `sp500_etf`(513500) / `ndx100_etf`(513100) / `n225_etf`(513520)。回测内部基准按注册表全腿**按日再平衡合成**；落库预计算全部注册基准净值（`bp_backtest_benchmark`）与 method×benchmark 归因。前端 `web/lib/api.ts` 的 `BENCHMARK_OPTIONS`/`BENCHMARK_COMPOSITION` 必须同步。
- **历史压力窗口**（`quant/stress.py`）：固定 2015/2020/2022/2024 四段；逐项亏损归因 = 资产贡献 + 费用贡献 + residual（V0 取窗口首日前收），百分比为百分点。
- **MVI 日频研究方法**（`quant/mvi_daily.py`，版本锁定 `mvi_daily_v1`）：4 宽基等权估值分 + 风险分 → `MVI = 0.70*(100-valuation)+0.30*(100-risk)`（高分=机会好）；标签用 000985 bfq 未来 252 有效交易日收益；按标签成熟年块做 purged folds 的 IC/ICIR/bootstrap 检验，阈值硬编码写证据；PIT 不完整的标 retrospective 永不通过；**只写研究证据 `bp_mvi_daily`/证据表，绝不自行审批**。
- 指数估值分位纯函数在 `quant/valuation.py`（midrank 分位 `(count(<x)+0.5*count(==x))/N*100`，缺失不补零，样本门槛 `MIN_SAMPLE_BY_WINDOW`：1y=40 / 其余 120）。

## 预计算看板、估值与宏观（请求路径永不计算）

所有看板同一形态：定时/钩子任务算出结果 → 落预计算表 → 失效缓存 → API 只读表组装。请求路径不做指标计算。

- `/cffex`：`bp_cffex_contract_daily`/`bp_cffex_premium_daily`，路由在 `bp_api/cffex.py`。
- `/crypto`（`/crypto-futures` 已重定向到 `/crypto`）：`bp_ingest/crypto_corr.py:compute_and_store_crypto_corr` 全量重算 4 方法 × 4 窗口（3M/6M/9M/12M）× 4 资产对，写 `bp_crypto_corr_daily` + `bp_crypto_price_daily` + `bp_crypto_meta`，再 `cache.invalidate_crypto_cache()`；`bp_api/crypto.py` 只读表组装。每次调用**全量重算并幂等 upsert**（任一底层新数据影响其后所有滚动日）。加密合约看板：`bp_crypto_contract(_daily)`、`bp_crypto_futures_snapshot_5m`（含 top_account_ratio 等）、`bp_crypto_oi_daily`（`BINANCE_TOTAL` 名义 OI + 大户多空比）、`bp_crypto_factor_ic_daily`（3D/7D/14D/30D 因果前瞻 IC/ICIR），路由 `bp_api/crypto_futures.py`（`/api/crypto/futures/*`），数据来自 Binance FAPI 经 relay（`bp_ingest/crypto_futures.py`、`binance_duo.py`；`bp_binance_*` 表见 `ddl/98`）。`bp_crypto_top_ratio_history` 历史行禁止截断。
- `/index-valuation`（规范页；`/valuation` 308 跳转，见 `web/next.config.mjs`）：估值域表 `bp_index_master`、`bp_index_valuation_daily`、`bp_index_valuation_series`、`bp_index_valuation_latest`（快照，`ddl/80-81`）、`bp_index_percentile`（窗口 1y/3y/5y/10y/all，`ddl/63`）、`bp_index_quote_extremes`、`bp_index_fund_scale`、`bp_index_constituent`、`bp_index_tracker_fund`；数据访问 `repositories_valuation.py`，路由 `bp_api/valuation.py`（`/api/valuation/*` 给 SSR/浏览器，`/api/v1/valuation/*` 与 `/api/v1/market/mvi*` 必须 API Token）。估值源优先级 `CANONICAL_INDEX_SOURCE_PRIORITY = csindex_perf > cni_index > cn_index_em > cn_index_sina > cn_index_tx > cn_index_xueqiu`（陈旧源剔除；`calc_src` 不按日混源）。采集：`bp_ingest/valuation_ingest.py`/`csindex_value.py`/`valuation_pingan.py`/`valuation_job.py`。
- `/macro`：`bp_macro_observation`/`bp_macro_catalog`/`bp_macro_ingest_checkpoint`（版本化观测，`ddl/94`）→ `ads.macro_latest`/`ads.macro_history` 只读视图（PIT as-of 函数）；`web/lib/macro-data.ts` 直接用 Drizzle `pool.query` 读 `ads.*` 并按 `bp_source_policy` 过滤；采集 `bp_ingest/macro_curves.py`、`scripts/sync_macro_curves.py`、`risk_free.py`（10Y：chinabond→akshare→sina）。
- **effective_td 原子性（/crypto、/cffex 共用）**：`pick_effective_trade_date` 要求当日标的齐全才推进（NaN 过滤），否则 hold-back 卡在上一个完整日。放宽它会制造「假新鲜」——曾因此修过一次。
- **缓存失效链**：`web/lib/cached-data.ts` 等处的 `"use cache"` + `cacheLife` + `cacheTag`（`assets`、`crypto`、`demo-result`、`valuation`、`macro-rates`、`cffex-dashboard`、`crypto-futures`、`home-experiment`）。`/api/revalidate`（会话 Bearer，查 FastAPI `/api/auth/me` 定权限，默认 tag=assets，见 `web/lib/revalidate-guard.ts`）；`/api/revalidate/crypto` 与 `/api/revalidate/valuation` 用 `X-Internal-Token` = `BP_INTERNAL_REVALIDATE_TOKEN`。**Next 16 的 `revalidateTag(tag, profile)` 第二参数必须与对应 `cacheLife` profile 一致**（hours 档传 `"hours"`；`crypto-futures` 用 `{stale:30,revalidate:60,expire:3600}` 的 60s 档，故意不用 hours）。这些是 Next 拥有路由（`proxy-routing.ts` 的 `isNextOwnedApi`），不会被转给 FastAPI。
- `/crypto` 与 `/cffex` 表恒用原生 USD 口径，不参与 CNY 折算。
- `scripts/backfill_btc_cme.py` 是**一次性缺口修补**脚本（Yahoo 限流致 BTC-USD 停更时，用 `btc_cme_sina` 期货价重锚到库中最后现货收盘，`ON CONFLICT DO NOTHING` 只补缺失日期）；日常由 ingest 聚合链兜底。

## 任务模型（`bp_api/tasking.py` / `workers/` / `tasks.py`）

- API 先写 `bp_task` 行（`tasking.create_task`），**事务提交后**再派发，避免 worker 看不到未提交行。
- `enqueue_task` 在 `BP_TASK_MODE=inline` 或 `send_task` 失败时返回 `None`，调用方降级到 `BackgroundTasks`（`tasks.run_*_background`）。Redis/Celery 全程是「可选增强」，缺失不阻断核心功能。
- Celery 任务（`bp_api/workers/jobs.py`）：`bp_api.backtest`、`bp_api.ingest_all`、`bp_api.asset_ingest`、`bp_api.price_otc`、`bp_api.refresh_calendar`、`bp_api.refresh_crypto`、`bp_api.enqueue_ready`。
- beat（`workers/celery_app.py`，时区 Asia/Shanghai）：每 20 分钟 `bp_api.enqueue_ready`（T-1 组合自动更新巡检）、每周 `bp_api.refresh_calendar`、每日 05:30 `bp_api.refresh_crypto`。
- `bp_api/daily_update.py` 是**行情刷新后的 T-1 组合自动更新编排**（`refresh_all_asset_status` + `enqueue_ready_portfolios`），被 ingest 收尾、Celery jobs 与管理端共用；也是 COUNT 不变式的默认入口（默认 `with_count=False`）。
- worker 启动时硬化 HTTP 会话 + 预热 EM 代码映射（`worker_process_init`），否则 ingest 走 Celery 时 push2his 会被掐断。
- 组合状态：`pending → running → done/error`；`running` 时编辑返回 409。结果按 `method`/`benchmark` 用 `cache.set_json` 缓存（带 result version 的 ETag）。
- 免重算编辑：`PATCH /api/portfolios/{id}/meta` 接受完整参数（只落定义、不触发回测；running 且含回测字段变更→409，仅 name/description 任何状态可改）；回测成功时写参数快照 `bp_portfolio.last_run_params`，与当前参数不一致即 `params_stale`。
- `POST /api/admin/portfolios/recompute-all`（超管）：强制重算全部组合（含 demo）。`bp_user.portfolio_limit`：NULL=无限（admin 恒无限；建用户/改上限支持显式 null）。

## API 层（`bp_api/`）

- `main.py` 是 FastAPI 入口，各模块用 `register_routes(app)` 自注册：`cffex`、`freshness`、`crypto`、`otc_api`、`valuation`、`assets_unified`、`public_api`、`market_last`、`market_extra`、`market_risk`、`data_health`、`stocks`、`basket`、`baskets`、`crypto_futures`。所有路由前缀 `/api/`。
- `db.py`：psycopg3 `ConnectionPool`（min 1 / max 8，`autocommit=False`）。`with db.get_conn() as conn:` 取连接，**提交必须显式 `conn.commit()`**。
- `repositories.py`（~2200 行）是主数据访问层：资产清单、价格面板、组合 CRUD、`run_and_save` 编排回测（4 种方法并行，`ProcessPoolExecutor`；Celery 守护进程内回退 `ThreadPoolExecutor`）。`repositories_otc.py`（OTC 交易/定价历史/日历）、`repositories_valuation.py`（估值域；函数签名 `(conn, ...)`、不 commit、幂等 upsert）。
- `public_api.py`（`/api/v1/*` 只读端点）统一信封 `{"data","meta","error"}`、支持 `?format=csv`；鉴权 `auth.require_api_token(scope)`（`bp_api_token` 的 `bp_live_*`/`bp_mcp_*`，明文只显示一次，库存 hash）；端点 scope 见 `docs/API.md`。注意 `/api/v1/*` **一部分由 Next 自实现**（`web/app/api/v1/*` + `web/lib/proxy-routing.ts` 的 `NEXT_V1_PATHS`：market/daily、index/valuation、index/percentile、index/detail、market/bond-yield、market/data-freshness、market/data-health、market/mvi(/overlay)、market/risk、valuation/indices、valuation/{code}/history），其余走 FastAPI——改契约时两处都要看。
- **双运行时 token 哈希必须一致**：Python `bp_api/api_tokens.py` 与 TS `web/lib/bff/api-token.ts` 同为 `sha256(secret + pepper)`，pepper 优先 `BP_API_TOKEN_PEPPER`，否则从 `BP_JWT_SECRET` 以同一前缀派生。
- `internal_guard.py`：配置 `BP_INTERNAL_SECRET` 后所有 `/api/*`（除 `/api/health`）要求 `X-Internal-Secret`，未配置时放行（pytest `TestClient` 与本地无需配置）。Next 服务端访问 FastAPI 一律经 `web/lib/session-server.ts:internalHeaders()` 附带该头。
- **NaN/Inf 必须清洗**：所有 `Json()` 实参走 `repositories._json_safe`，权重走 `_round`（psycopg 拒绝 NaN/Infinity token）。
- `auth.py`：JWT + 管理员强制 TOTP。依赖：`optional_user` / `require_user` / `require_admin` / `require_super_admin` / `require_asset_editor` / `require_api_token(scope)`。
- `assets_unified.py`（`/api/assets/unified`）：懒检索守卫——`q` ≥2 字符或显式过滤（type/market）才允许查询，`limit <= 30`（超 422）。
- `data_health.py`：`/api/admin/data-health/{overview,runs,sources,issues}`（资产编辑者可读）+ `/api/admin/data-health/replay`（仅超管）；另有 `/api/data-health/summary`、`/api/v1/market/data-health`。
- `cache.py`：Redis 封装，缺失时全部降级为 miss。`settings.py`：`load_settings()` 在 `main.py` import 时执行一次；`BP_JWT_SECRET` 必填且 ≥32 字符，否则启动报错。

## 全栈网关、BFF、MCP 与 OAuth（`web/` 的 Next.js 侧）

- **`web/proxy.ts` 是公网网关**（Next 16 `proxy.ts`），路由判定全在 `web/lib/proxy-routing.ts`：`isNextOwnedApi`（`/api/bff*`、`/api/session*`、`/api/auth/github*`、`/api/mcp*`、`/api/revalidate*`、`NEXT_V1_PATHS`）交给 Next；`FASTAPI_RULES` 白名单内的路径改写转发到 `BP_API_BASE`（非 `public` 规则先过 `guardBffRequest`）；未登记方法/路径 405/404；`POST /mcp`（或带 MCP 协议头）改写为 `/api/mcp`；`/.well-known/*` 改写；页面导航签发/续期 `bp_bff_sig` Cookie（HMAC-SHA256，2h TTL，15min 后刷新，密钥 `BP_BFF_SECRET` 或回退 `BP_JWT_SECRET`）。**新增浏览器要用的 FastAPI 路由必须同时在 `FASTAPI_RULES` 登记**。
- **`guardBffRequest`**（`web/lib/bff/guard.ts`，所有 `/api/bff/*` 必调）：生产环境拒可疑 UA；同源校验（Origin/Referer 对应 Host/`BP_SITE_URL`，生产必须存在其一）；校验 `bp_bff_sig`；按**客户端 IP** 滑动窗口限流（默认 60 次/分；`web/lib/rate-limit.ts` 有 `REDIS_URL` 时用最小 RESP 客户端，否则进程内 Map）；`requireAuth` 选项 + `resolveSessionUser`（拿 `bp_session` 调 FastAPI `/api/auth/me`）。响应必须切片（`clampLimit` 上限 50），剥离 `calc_src`/`raw`（`sanitizePublicRecord`）。
- BFF 路由两种实现：① 直接 Drizzle 查库（`web/lib/bff/queries-dashboard.ts` / `queries-market.ts` / `queries-ops.ts` / `queries-valuation.ts`，如 `/api/bff/dashboard/summary`、`/api/bff/valuation/*`、`/api/bff/crypto/ic`、`/api/bff/data-health`、`/api/bff/data-dictionary`、`/api/bff/home`）；② 带 `X-Internal-Secret` 转发 FastAPI（如 `/api/bff/assets/search`、`/api/bff/otc/price`、`/api/bff/portfolios/run`）。公开 MVI 读取统一走 `web/lib/bff/published-mvi.ts`（只读 `bp_mvi_published`，表缺失/校验失败返回空，不回退旧周频）。
- **Drizzle**：`web/lib/db/index.ts`（node-postgres 池，`DATABASE_URL` 或 `BP_WEB_DATABASE_URL` + 可选 `BP_WEB_DB_NAME`，`BP_WEB_DB_POOL_MAX`，`BP_DB_STATEMENT_TIMEOUT_MS`）；表映射在 `web/lib/db/schema.ts`（~1350 行）。**新代码禁止 f-string SQL，一律 Drizzle 参数化**。`cacheComponents: true`（`web/next.config.mjs`）：`"use cache"` 函数内禁止调用 `cookies()`/`headers()`，动态区块用 `<Suspense>` + `await connection()` 包裹（参考 `web/app/index-valuation/page.tsx`）。
- **MCP**（`/mcp` 说明页 + `POST /api/mcp` → `web/lib/mcp/server.ts`）：Streamable HTTP、JSON-RPC 2.0（`initialize`/`ping`/`tools/list`/`tools/call`），协议版本 2025-03-26/2025-06-18/2025-11-25；14 个工具定义在 `web/lib/mcp/tools.ts`（A 股检索/行情/风险、指数检索/估值、市场 MVI、公募基金搜索/净值风险、ETF 搜索/行情、指数点位、CFFEX 期货/基差、宏观利率）。配额在 `web/lib/mcp/quota.ts`：每 GitHub 账户 每秒 2 / 每分钟 15 / 每日 100（北京时间零点重置，`bp_mcp_quota_daily`）/ 最多 2 并发；协议发现不计日额度（5/s、30/min）；单次历史 ≤3 年（1095 天）、≤500 行；`MCP_SCOPE=market.read`，token 需带 quotes/valuation/percentile scope。
- **GitHub OAuth 与 OAuth 2.1**：`web/app/api/auth/github/{login,callback,me,tokens}` + `web/lib/auth-github.ts`——PKCE+state，账号注册 ≥90 天且有公开仓库或公开活动才签发（否则 403），每账号最多 2 个有效 token，token 为 `bp_mcp_*`；`web/app/oauth/{authorize,register,token,revoke}` 与 `web/app/well-known/{auth-server,mcp-resource}` 是 MCP 的 OAuth 2.1 授权服务（`ddl/93`）。需要 `BP_GITHUB_CLIENT_ID`/`BP_GITHUB_CLIENT_SECRET`/`BP_GITHUB_SESSION_SECRET`。
- 前端调用约定：BFF 用 `web/lib/bff-client.ts:fetchBffJson`（同源 Cookie）；旧页面仍走 `web/lib/api.ts`（`localStorage["bp_token"]` + `/api/session/refresh` 续期）经 `proxy.ts` 的 FastAPI 白名单转发，两类客户端并存。

## 鉴权与前端 Session（容易踩坑）

- 浏览器登录时，**Next.js Route Handler `web/app/api/session/route.ts` 写 httpOnly `bp_session` Cookie**（`web/lib/session-server.ts`），FastAPI 没有 `/api/session` 路由（POST 登录、GET 探测、DELETE 登出；GET 未登录返回 200 + `authenticated:false`）。`/api/session/refresh` 用 Bearer 续期。
- 替代旧「Nginx 路由顺序」规则：Nginx 现在只有单一 `location /` → `bp_web`。`deploy/OPS.md` 的 Nginx 章节仍是旧的三条路由文案，以 `deploy/nginx.conf` + `web/proxy.ts` 为准。
- `BP_API_BASE` 默认 `http://127.0.0.1:8000`；FastAPI 的 CORS 仅本地直连有用（生产只经 Next 同源）。

## 前端（`web/`）

- Next.js 16 App Router + React 19 + TanStack Query + Tailwind v4 + Radix UI + ECharts 6 + KaTeX + Drizzle ORM + pg + zod + motion；`npm run build` = `next build --turbopack`。
- `web/lib/api.ts` 是旧类型化 API 客户端，**也是四象限方法/基准/OTC 产品的常量源**：`METHOD_OPTIONS`、`BENCHMARK_OPTIONS`、`BENCHMARK_COMPOSITION`、`OTC_PRODUCTS`、`OTC_ENGINES` 等，改动需与后端同步。一篮子方法常量在 `web/lib/basket-types.ts`/`basket-api.ts`。
- 主要路由：`/`（首页）、`/index-valuation` + `/index-valuation/[code]`（旧 `/valuation` 308 跳转）、`/dashboard`（四象限 + 一篮子 `DashboardModeGate`）、`/builder`（`?mode=basket` 篮子构建）、`/cffex`、`/crypto`、`/macro`、`/otc-derivatives-pricing`（`/otc-pricing` 重定向）、`/methodology`、`/mcp`、`/admin/{assets,users,market-data}`；`/crypto-futures` 重定向到 `/crypto`。**没有 `/docs` 路由**，也还没有 `/assets`、`/data-health`、`/data-dictionary` 路由（`/data-health`、`/data-dictionary` 按 2026-12-27 决定 Q3 将建公开只读页；见 `docs/design/2026-12-27-alignment-decisions.md`）。`mdx.tsx`/`docs-toc.tsx` 只被 `/methodology` 使用；导航链接表在 **`web/lib/nav-links.ts`** 的 `NAV_LINKS`（`Navbar.tsx` 消费）。
- `web/lib/asset-range.ts` 是行情日期区间文案与配色的唯一来源（`formatRangeCN` 出「2020年1月4日 - 2026年9月25日」，`rangeTone` 四种语气：滞后=`text-destructive`、未覆盖=`text-warning`、无数据/正常=`text-muted-foreground`）。`web/lib/annual-columns.ts` 是年度收益表列推导（`YTD → 各年降序 → 年化`，当年由 YTD 承担）。两处都有 vitest。
- 设计规范：`docs/design-system.md`（sky 主色、绿涨红跌 `text-up`/`text-down` 仅限方向性涨跌、success/warning、四象限色 过热=warning/滞胀=destructive/复苏=success/衰退=weak；图表颜色一律经 `web/lib/chart-theme.ts`；反馈用 sonner toast、危险确认用 AlertDialog，禁止 window.alert/confirm）；新版看板规范见 `docs/design/2026-11-27-unified-redesign/design-system.md`，首页已确认布局见 `docs/design/2026-12-27-product-prototype.md`。
- 客户端/SSR 取数缓存函数集中在 `web/lib/cached-data.ts`、`valuation-detail-data.ts`、`macro-data.ts`、`cffex-data.ts`、`crypto-futures-data.ts`（`"use cache"` + `cacheTag`）；服务端 fetch 一律 `apiBase()` + `internalHeaders()` + 超时。

## 数据源、ingest 与 ETL（`bp_ingest/`、`bp_etl/`）

- **`bp_ingest/sources.py` 是多源直连 HTTP 适配器注册表**（不是 akshare 封装）：每个 source 归一化到标准列 schema（`trade_date, open, high, low, close, volume, amount, turnover_rate, pct_change`，close 必须存在）；`fetch_with_fallback` 在东财(em)连接级错误时按 `AGGREGATE_CHAINS` 降级到 sina/tx 并按重叠日收盘比重锚（不混用绝对价）；`_is_conn_error` 判反爬掐断；`UnreachableSourceError`（可重试/反爬）与 `SymbolNotFoundError`（代码不存在）严格区分，`classify_probe_error` 决定 admin 探测是 `ok`/`unreachable`（可先保存后补拉）/`invalid`（拦截）；`prewarm_em_code_maps` 预热 secid 映射。
- 汇率 `fx_sina` 不注册 `AGGREGATE_CHAINS`（单一事实源）；`btc_cme_sina`（新浪内盘可达的 CME 比特币期货）作为 `crypto_yfinance` 的降级源（只对 BTC-USD 生效），Yahoo 429 依赖 `_conn_exc` 中 import-guarded 的 `YFRateLimitError`+`HTTPError`；库锚点重锚支持周末锚点（≤anchor_date 最近行，7 天容差）。
- `http_session.py` 用 curl-cffi 硬化指纹绕反爬（仅 TLS 指纹）；`ingest.py` 首拉成功回写 `bp_index_config.start_date`（见迁移纪律）。
- CFFEX 直接下载中金所 ZIP/XML（零 akshare），`cffex-backfill`/`cffex-incremental`；`crypto_corr.py`、`crypto_futures.py`、`valuation_ingest.py`、`market_valuation.py`、`macro_curves.py`、`risk_free.py`、`calendar.py` + `holidays_cn.py`（2027 官方日历，`bp_trading_calendar.confidence`）、`issuer_indices.py`、`cni_public.py`、`bao_archive.py`、`binance_duo.py`、`fund_catalog.py`。
- **`bp_etl`（统一行情 ETL，2026-11 起，逐步取代旧链行情职责）**：`registry.py` 声明 dataset/source/channel 契约——每个 `(dataset, adjust)` 只有一个锚定源（a_stock: bfq=tencent_qt、hfq=sina_kline[bfq×新浪 hfq 因子]；hk_stock: bfq=sina_hk_kline、hfq=tencent_hk_kline；etf: bfq=tencent_qt、hfq=tencent_kline；fund_nav: em_rankhandler；legacy_index: legacy_multi），回退源必须先重锚到锚定基准（`anchors.py`），写 `source='{fallback}:anchored'`。通道 `direct`/`relay_sg`/`relay_prologue`（EM push2his 只许 relay）；`rate_limit.py` 通道级限速 + 退避；`orchestrator.py` 按 dataset 分波次、未达标退避到 `bp_etl_backlog` 无限追赶、启动恢复，`bp_etl_run/source_health/quality_issue/dataset_state/backlog` 落库；`guard.py` 全局 `heavy_lock`（同时只允许 1 个重 ETL 进程）+ `require_memory()`（`BP_ETL_MIN_MEM_MB`）。`BP_ETL_MODE`：`off`（默认）/`shadow`（只拉取校验不写）/`on`。生产调度：PM2 `bp-etl` + `deploy/cron.d/*`。
- **遗留注意**：`bp_etl/adapters/sina.py` 的港股/ETF 路径仍惰性 `import akshare`（新浪 klc 需 V8 解码；缺失依赖时抛 `SourceUnavailable`），部分 `scripts/` 也仍有 akshare——「零 akshare」是目标态，不是现状。
- `scripts/` 是运维/回填/同步脚本集合（~80 个，不参与 API 运行，生产部分由 `deploy/cron.d/` 调度）；`scripts/README.md` 只覆盖最早的资产池脚本。`candidates.json`/`validated_candidates.json` 本地维护、不入 git。

## 数据库迁移纪律

- `ddl/schema.sql` 是 **01-32 + 34-50 的合并基线**（30 张表，含 demo seed；`bp_index_quote_daily` 是 hypertable），全新环境先执行它。**51-101 尚未合并进 schema.sql**，按编号单独应用（`python scripts/apply_migration.py ddl/NN_*.sql --db <db>`）；**`deploy/deploy.sh` 不跑迁移**。已应用的历史迁移不要重跑、不要改。`ddl/` 没有 91 号。
- **90/95/96/97 号只允许在 `bp_next` / `bp_next_*` 库执行**（SQL 内有 `current_database()` 守卫，误连会 RAISE）。新库 `bp_next` 已于 2026-12-27 集中切换到生产（`/opt/balanced-portfolio/.env` 的 `PGDATABASE=bp_next`；旧库 `postgres` 保留回退），背景见 `docs/adr/0001`，对账与切换记录见 `docs/audit/2026-12-27-bp-next-verification.md`、`docs/audit/2026-12-27-bp-next-cutover.md`；相关脚本 `scripts/migrate_next_db.py`、`scripts/copy_market_database.py`。
- **51-101 按域速查**（细节读各文件头注释）：
  - 行情表：51/53 行情 `adjust` 列 + 主键/row_hash 重建（53 必须与新版代码同窗口发布）；58/71 A 股全量 `bp_stock_quote_daily`；73 场内基金 `bp_etf_quote_daily` + `bp_etf_master`；76 旧链 qfq 逻辑停用；100 qfq 彻底删除（备份后清理 adjust='qfq' 行情与元数据、drop `bp_qfq_state`/`bp_qfq_anchor`、约束收敛 bfq/hfq）；68 `bp_fund_nav_daily` + `bp_fund_risk`；74 SGDCNY；87/89 TimescaleDB 压缩策略与三张大表超表化（89 拒绝转换非空普通表，须在空表/导入前执行）；98 `bp_binance_*`。
  - 估值/宏观/MVI：52 估值域四表；54 全市场估值 + 宏观；60/61 中证官网 / 雪球源；62 行业分类；63 分位窗口；64 行情极值；65 基金规模；67 旧周频 MVI；80/81 估值最新快照 + ROE；84 `bp_admin_settings` + `bp_mvi_daily`；88 发布边界（`bp_mvi_publication` + `bp_mvi_published`/`bp_crypto_ic_published` 视图）；94 宏观曲线版本化（`ads.macro_*`）；96 MVI 研究证据 + 严格发布（旧批准撤销）；97 基金目录/净值。
  - 主数据/基金/跟踪：55 成分股/跟踪基金/质量日志/收藏；66 基金全字段 + 业绩 + 行情健康；83 数据修复（指数污染、2027 日历、组合默认 rf=0.015、`bp_index_alias`/retired）；95 跟踪误差对齐证据；101 修正 `ads.fund_tracking_latest` 取最新已审阅证据的顺序为 `created_at DESC`（成功证据 as_of_date=最后匹配日，旧按 as_of_date 会被更晚的失败证据遮蔽）。
  - ETL/治理/鉴权：70 `bp_basket`；72 `bp_asset_coverage`；75 ETL 五表；77 ETL 资产桥接（`managed_by`）；78 示例篮子；79 `bp_data_freshness`；82 `bp_data_audit_daily` + 中证 OSS 源；90 市场治理（`bp_fund_alias`、`bp_etl_observation*`、`bp_source_policy` 默认拒绝、`ods`/`dwd`/`ads` 视图、`bp_dataset_lineage`）；56/86/92/93 API token、GitHub OAuth、MCP 配额/授权（`bp_mcp_quota_daily`、`bp_mcp_call_log`、`bp_mcp_account_policy` 等）。
  - Timescale 压缩治理：99 `ddl/99_timescale_compression_policies.sql`（7 张超表 hourly compression policy `compress_after=30 days`；活跃 chunk 与关闭未满 30 天的 chunk 保持未压缩，避免对压缩 chunk 的 UPDATE 触发 `max_tuples_decompressed_per_dml_transaction`）；2.28.3 上 `CREATE TABLE AS SELECT *` 扫压缩 chunk 会 segfault（timescaledb#10655），备份/迁移用 `SET timescaledb.enable_bulk_decompression = off` 或 `CREATE TABLE (LIKE) + INSERT ... SELECT`。
- **`start_date` 不是 schema 可 seed 的列**：生产库来自 ingest 首拉成功后的回写（`bp_ingest/ingest.py`，`start_date IS NULL` 时写首个行情日）；schema.sql 不跑 ingest 故全新环境为 NULL，不要硬编码日期，也不要用 `MIN(trade_date)` 回填。
- 主要表：行情（`bp_index_quote_daily` / `bp_stock_quote_daily` / `bp_etf_quote_daily` / `bp_fund_nav_daily` / `bp_quote_clean`）、组合（`bp_portfolio`/`bp_portfolio_asset`/`bp_backtest_*`）、篮子（`bp_basket`）、任务（`bp_task`）、资产状态（`bp_asset_data_status`）、CFFEX、加密合约、交易日历（`bp_trading_calendar`）、OTC（`bp_otc_deal`/`bp_otc_deal_price_history`）、鉴权（`bp_admin_user`/`bp_user`/`bp_admin_settings`/`bp_audit_log`/`bp_api_token`/`bp_github_user`）、ETL（`bp_etl_*`）、治理视图（`ods`/`dwd`/`ads`）。
- demo 组合由 schema.sql 末尾 seed；`/api/portfolios/demo` 公开可读。

## 环境与运行模式

- `.env` 不入 git（模板 `.env.example` 落后于重构，缺下面若干项）。必填：`PGPASSWORD`、`BP_JWT_SECRET`（≥32 字符）、`BP_ADMIN_INITIAL_PASSWORD`（首次建管理员后可移除）。
- 重构新增（代码已读但 `.env.example` 未列）：`BP_INTERNAL_SECRET`（FastAPI 内部头守卫，非空即启用）、`BP_BFF_SECRET`（BFF 签名 Cookie，缺省回退 `BP_JWT_SECRET`）、`DATABASE_URL` 或 `BP_WEB_DATABASE_URL`（Next Drizzle 连接，可加 `BP_WEB_DB_NAME`）、`BP_API_TOKEN_PEPPER`（缺省由 `BP_JWT_SECRET` 派生，须与 Python 同值/同派生）、`BP_GITHUB_CLIENT_ID`/`BP_GITHUB_CLIENT_SECRET`/`BP_GITHUB_SESSION_SECRET`、`BP_ETL_MODE`、`BP_ETL_L3`（默认 off）。
- `BP_TASK_MODE`：`celery`（生产，默认）/ `inline`（本地，无 Redis 降级）。`BP_ETL_MODE`：`off`（默认）/ `shadow` / `on`。弱机降并发：`BP_CELERY_CONCURRENCY=1`、`BP_BACKTEST_METHOD_WORKERS=1`。
- 生产拓扑：PM2 五进程 `bp-api` / `bp-web` / `bp-worker` / `bp-etl` / `bp-beat`（`bp-ingest` 常驻调度已退役，由 `bp-etl` + `deploy/cron.d/*` + Celery beat 取代；`deploy/deploy.sh` 与 `deploy/OPS.md` 里仍残留 `bp-ingest` 字样）。配置见 `deploy/ecosystem.config.cjs`、`deploy/nginx.conf`（全量 → Next :3000）；运维速查 `deploy/OPS.md`；部署说明在 `README.md`（`docs/deployment.md` 缺失）。
- 全站运行/重构状态追踪：`docs/audit/`（01 安全审计、02 量化方法学批评、03 Web 差距、2026-12-26 生产基线）、`docs/superpowers/specs/2026-12-26-balanced-portfolio-design.md`、`docs/superpowers/plans/2026-12-26-balanced-portfolio.md`。

## 本地参考目录（gitignored，非生产代码）

`vendor/`、`autocallables-pricing-master/`、`Balanced Portfolio Prototype Design Figma/`、`.claude/`、`风险平价理论资料/`、`.superpowers/`、`.playwright-mcp/` 是本地参考/原型/脚手架，不参与构建，勿提交。工作区里 `var/`、`pytest-of-*`、`build/`（已被 `build/` 规则忽略）是本地运行产物，不是代码。
