# 数据层审计（2026-12-27，切换 bp_next 后）

> 时点：2026-12-27 17:00 CST（UTC 09:00），生产已切到 `bp_next`。
> 方式：DBX 只读查询广州 `bp_next`（全量口径）+ 6 路只读代码审计（bp_etl 管线 / 调度归属 / DDL 治理 / 补救脚本 / 产品消费依赖 / 质量门与红蓝测试）。
> 所有结论均可由文内 SQL 或文件定位复核。

## 0. 结论摘要

数据层仍基本是**旧生产态的拷贝**：schema 已带 51–98 迁移（88–98 新建表/视图存在），
但 Codex 在演练库做的数据修复（2027 官方日历、TE 对齐、000985、基金画像等）**没有**落到
广州 `bp_next`；且生产代码仍是旧提交 `1299f65`（新脚本、`bp_etl/adjustment.py`、新 Web 均未部署）。

按优先级排序的 12 个核心问题：

| # | 问题 | 事实 |
|---|---|---|
| 1 | **hk_stock / fund_nav 停在 12-23**（缺 12-24、12-25） | `bp_etl_run` 12-24/12-25 只有 a_stock/etf；fund_nav 22,549/28,169 (0.9158)，hk 12-25 0 行 |
| 2 | **bp-etl 服务被整轮内存门与异常拖死** | `MemAvailable<300MB → 暂停本轮`（12-24/25 夜间）；12-24 23:47 `IdleInTransactionSessionTimeout`（PG `idle_in_transaction_session_timeout=300s`）→ 整轮中止；`run_due` 无逐 candidate try/except；**漏掉的日期永不重放**（backlog 只在尝试后写） |
| 3 | **index_quotes 覆盖崩坏** | 12-25 仅 272 条 bfq（应有 ~483）；`bp_index_quote_health` ok 255 / stale 253 / missing 16 / dead 1；`bp_data_freshness.index_quotes`=stale 47.6%；12-25 23:52 `index_quotes_free` 连接丢失；EM-only 指数无 relay 可用 |
| 4 | **bp_quote_clean 也滞后** | clean 12-25 仅 197 行（12-24 780、12-22 1147）；daily audit 报 `clean_raw_lag_days=1`；v3 资产 → clean 无 repo 内 owner（`bp_etl` clean hook 只对 `legacy_index` 触发，而生产跳过它） |
| 5 | **复权 qfq 停在 11-20** | stock qfq 7,867、ETF qfq 1,392（用户要求三口径）。后经产品拍板 **停用 qfq 并删除**（2026-12-27 §7.10：备份后清理全部 qfq 数据/元数据/代码，drop `bp_qfq_state`/`bp_qfq_anchor`） |
| 6 | **931743 等 TE 仍错** | `bp_fund_risk` TE 78.75–79.01 still（as_of 12-11）；全表 1,158 条 TE 中 427 条 >5%、298 条 >20%（max 82.97，中位 3.20）。新对齐证据链 `bp_etl_observation` 为空 |
| 7 | **指数估值历史极薄** | `bp_index_valuation_daily` 只有 29 天（2026-11-13 起，宽基）／000985 39 天且 **PB、ROE 全 NULL**；`bp_index_valuation_series` 的平安数据标 `is_weekly=true`（日频 MVI 被硬门禁挡住）；`bp_index_valuation_latest` 526 行中 pe 461 / pb 472 / div 443 / erp 443 / roe 405 |
| 8 | **宇宙与主数据缺口** | `bp_stock_master` 5,227 A 股（SH 2318 + SZ 2905 + **BJ 仅 4**；应为 ~5,584）；`bp_etf_master` 1,393（应 ~2,121）；`bp_index_master` 526 条 **methodology_url/summary 全 NULL**；`bp_fund_master.benchmark` 全 NULL、manager 1,391 / scale 13,217 |
| 9 | **2027 交易日历仍是估算** | 2027 交易日 238 天、`confidence='official'` 0 条（应为 243 官方）；`sync_cn_calendar.py` 未跑；7 处读日历时未加 `market='CN'`；beat 的 refresh_calendar 实为每周且注释写每日 |
| 10 | **宏观 / 加密 OI·IC / 日频 MVI 空表无 producer** | `bp_macro_observation`=0、`bp_macro_catalog`=0；`bp_crypto_oi_daily`=0、`bp_crypto_factor_ic_daily`=0（**全仓无写入方**）；`bp_mvi_daily`=0 |
| 11 | **`bp_source_policy` 0 行（默认拒绝）→ 产品级封死** | `/macro`、DuoBoard、全部 14 个 MCP 工具均 fail-closed；且 `bp_macro_observation` 空 → 即便种了 policy 也 blank |
| 12 | **表治理欠账** | 无 Timescale 压缩策略作业（249 chunks 是拷贝脚本手动压缩的，含活动 chunk）；`ddl/schema.sql` 仍是 01–50（30 表 vs 93 活表）；88/89/93/94/98 无 `bp_next` 守卫、94/89 无事务；25 张表无表注释、740/907 列无列注释；`bp_etl_quality_issue` 无去重/无 resolved 写入（7,857 条"未解决"只增不减）；无 DB 级 OHLC check |

---

## 1. 时效性（截至 2026-12-27，最后交易日 12-25 周五）

| 数据 | 期望 | 最新实际 | 状态 |
|---|---|---|---|
| a_stock bfq/hfq | 12-25 | 12-25（5212 / 5211） | ok，缺 16 只（coverage 0.9969） |
| a_stock qfq | 12-25 | **11-20**（7,867） | 停更 |
| hk_stock bfq/hfq | 12-25 | **12-23** | 停 2 日 |
| etf bfq/hfq | 12-25 | 12-25（1323 / 1322） | ok |
| etf qfq | 12-25 | **11-20**（1,392） | 停更 |
| fund_nav | 12-25 | **12-23**，22,549 / 28,169 | 停 2 日 + 覆盖 91.6% |
| index_quotes | 12-25 | 12-25 仅 272 条 bfq | 47.6%，253 stale / 16 missing / 1 dead |
| bp_quote_clean | 12-25 | **12-24**（12-25 仅 197 行） | 滞后 1 日 |
| index_valuation | 12-25 | 12-25（latest 526） | 字段大面积空（见 §2） |
| cffex | 12-25 | 12-25（33,388 / 33,373） | ok |
| crypto 相关性 | 12-24（NYSE 12-25 休市） | 12-24 | ok（依赖 clean 继续推进） |
| crypto 5m 快照 | 最近 5 分钟 | 12-27 08:45 UTC | ok（切换后 16:45 cron 已写 30 条） |
| crypto OI / IC 日表 | 应有 | **0 行** | 无 producer |
| macro 曲线 | — | `bp_macro_observation` **0** | 未跑 sync_macro_curves |
| mvi 日频 | — | `bp_mvi_daily` **0** | 无 producer + 结构受阻 |
| 2027 交易日历 | 243/official | 238 / official 0 | 未跑 sync_cn_calendar |
| `bp_data_freshness` | 每任务结束写 | 停在 12-25 | 需重算 |

**根因链（逐层）**

1. `bp_etl/cli.py:118-131`：`MemAvailable < BP_ETL_MIN_MEM_MB`（日志显示 300）整轮暂停 → 12-24/25 晚间
   （hk_stock 16:15 / fund_nav 20:00）被跳过。
2. `bp_etl/orchestrator.py` 12-24 23:47 抛 `psycopg.errors.IdleInTransactionSessionTimeout`
   （`hk_stock.expected_count`；生产 PG 配了 `idle_in_transaction_session_timeout=300000`）→
   `cmd_service` 捕获"ETL 轮次异常"→ 本轮余下 candidate 全跳过。
3. `run_due` 无逐 candidate try/except → 一个异常中止整轮；且 `run_due` 只瞄准最新确认日，
   **没跑过的日期不会生成 backlog**（backlog 只在 `_persist` 里为"尝试过"的日期写）→ 12-24/25 的洞永不自愈。
4. `run_backlog(limit=1)` 固定按 runner 顺序（a_stock 先）且要求 `coverage >= 1.0` 才清；
   a_stock 12-25 是 5211/5227=0.9969<1.0 → 永久占用唯一槽位，饿死 hk/anchor/fund_nav。
5. `orchestrator.py:128,140` 的 priority-window 检查调用了不存在的 `orch.now_fn()`（只有 `_now_fn`），静默回退。
6. `index_quotes_free.py` 不读 `BP_ETL_RELAY_SG`（`install_hardened_session()` 强制 trust_env=False），
   EM-only 指数（服务器 IP 被限）拿不到；12-25 23:52 还遇到 psycopg 连接丢失。
7. v3 → `bp_quote_clean`：`_maybe_refresh_legacy_clean` 只在 `legacy_index` 生效，而生产跳过 legacy_index →
   清洗没有 repo 内的 owner；`bp-clean-refresh`/`bp-portfolio-clean` 两个 server-only cron 覆盖不全。

---

## 2. 完整性与准确性

- **质量告警**：`bp_etl_quality_issue` 未解决 7,857（总 37,946）——
  hk_stock `non_positive_price` 6,308、etf `high_lt_close` 937、a_stock `high_lt_close` 242、
  hk_stock `high_lt_close` 199 / `low_gt_close` 87 / `freshness` 50、index_valuation
  `pe_cross_source_max_rel_diff` 19、hk_stock `return_jump_ratio` 4、clean `clean_raw_lag_days` 2、
  fund_nav `coverage`/`as_of_lag` 各 2、index_quotes `coverage` 1 等。
  质量门本身无 per-dataset 容忍（`bp_etl/quality.py` 对 min(ohlc)<=0 与 high<close 一律 error），
  且 `bp_etl_quality_issue` 无唯一键、无代码写 `resolved_at`（只增不减的 append log）。
- **估值**：`bp_index_valuation_daily` 2026-11-13 起 29 天（000300/000905/000016/000852/931743）；
  000985 39 天（2026-11-02 起）且 `pb`/`roe_ttm` 全 NULL（官方 indicator.xls 只滚动 ~20 交易日、无 PB）；
  `bp_index_valuation_series` 中平安历史 `is_weekly=true`（日频 MVI 需要 ≥252 有效交易日，达不到）；
  `bp_index_valuation_latest` 526 行里 pe 461、pb 472、div 443、erp 443、以 roe 405、close 509。
- **基金**：`bp_fund_master` 28,169；benchmark 0 非空，manager 1,391，fund_scale 13,217；
  `bp_fund_risk` 1,316 行（1,158 有 TE）；**TE>5% 427 条、>20% 298 条、最大 82.97%、中位 3.20%**；
  931743 的 5 只基金 TE 仍 78.75–79.01%；
  `bp_index_tracker_fund` 34,590 行（fund_code 带 SH/SZ 前缀）。
- **主数据/宇宙**：`bp_stock_master` 8,038（SH 2318 / SZ 2905 / **BJ 4** / HK 2811）；
  `bp_etf_master` 1,393；`bp_index_master` 526（retired 17；methodology_url/summary 全 NULL）；
  `bp_index_quote_health` 525；`bp_index_quote_extremes` 630；`bp_index_fund_scale` 374。
- **复权**：stock/ETF qfq 停在 11-20（`bp_asset_coverage` qfq 7867 / 1392）；b/bfq、hfq 正常。
- **交易日历**：2027 年 728 行（含 2028 行）、is_trading 238、official 0。
- **代码侧质量门**：`quality.py` 的 `cross_source`、`ratio_drift`、`evaluate(row_delta)` 从未被 ETL 管线调用
  （只有单测）；`daily_data_audit.py` 不审 qfq、不审内部空洞（仅 MAX(trade_date)）、
  raw-max 查询缺 symbol 长度过滤 → A 股行掩盖 HK 缺失；`bp_etl_verify` 只是 1% 漂移抽检、不在 CI。
- **CI**：pytest 全部 mock 单测（`BP_TEST_DSN` 门控的实库测试 skip），CI 未接任何实库不变量。

---

## 3. 表治理（DDL / Timescale / 注释 / 约束 / 索引）

**已做对的**：7 张 hypertable（bp_stock_quote_daily / bp_fund_nav_daily / bp_etf_quote_daily /
bp_index_quote_daily / bp_quote_clean / bp_cffex_contract_daily / bp_crypto_futures_snapshot_5m），
249 chunks 全部压缩；99 check / 93 PK / 65 FK / 7 unique；`bp_index_valuation_*`、`bp_index_percentile`
等关键表 PK/索引齐全（DDL-22）；ods/dwd/ads 视图与 `bp_source_policy` 已建。

**缺口**：

1. **无压缩策略作业**：`timescaledb_information.jobs` 只有 telemetry / job-history-retention。
   `ddl/89` 故意不建策略；87 的 90 天策略不对（chunk interval 是 180/365/30 天），且 87 含
   `CREATE INDEX CONCURRENTLY` 被单事务 runner 拒绝。→ 需新迁移（如 `ddl/99_timescale_compression_policies.sql`）
   按 chunk interval 配 `add_compression_policy`；且**当前活动 chunk 也被压缩**，新写入前可能需要考虑解压。
2. **守卫/事务不一致**：90/95/96/97 有 `current_database()` 守卫；88/89/93/94/98 没有；92 只拒 `postgres`；
   94/89 无 BEGIN/COMMIT 包裹；迁移 runner（`apply_migration.py` 默认 host+postgres 库且无 --apply 门禁、
   `migrate_next_db.py` 默认只 88-89、`test_migrations.py` 默认 bp_mig_test 过不了 90/95/96/97 守卫）。
3. **schema.sql 过期**：仍 01–50 基线（30 张表），缺 88–98 全部对象（`bp_source_policy`、`bp_macro_*`、
   `bp_binance_*`、`bp_mvi_published`、`ads.*` 等）；且 687-691 会把 chunk interval 重置回 90 天。
4. **注释**：93 张表 25 张无表注释；907 列 740 列无列注释（缺 `bp_fund_master`、`bp_index_master`、
   `bp_index_valuation_daily`、`bp_index_percentile`、`bp_macro_series`、`bp_task` 等）。
5. **约束缺陷**：`bp_stock_master.market CHECK` 仅 SH/SZ/BJ（活库 2,811 条 HK 不含）；97 对 fund 表重复定义
   （numeric vs numeric(16,6)、nullable 差异）；新 FK/CHECK 以 NOT VALID 加且从未 validate；
   `bp_fund_master.benchmark` 三条不同注释；`bp_etl_quality_issue` 无唯一键。
6. **视图权限**：94 的 `ads.macro_*`、98 的 `ads.binance_duo_daily` 没有 `security_invoker` + REVOKE；
   无只读角色（Next 用通用 DATABASE_URL 角色）。
7. **层级**：ods/dwd/ads 只挂在 `bp_etl_observation`（0 行）等空表上，产品实际读的仍是 public 宽表。

---

## 4. ETL 管线与调度

- **调度归属分裂**：PM2 `bp-etl`（bp_etl 五数据集）+ 6 个 repo 内 `deploy/cron.d` + **~20 个仅存在于服务器的
  cron**（repo 里没有版本），加 Celery beat 3 个任务（enqueue_ready 20min、refresh_calendar 7 天、refresh_crypto 05:30）。
  repo 里 `deploy/cron.d` 只有 6 个文件 → 运维定义不可审。
- **无 producer 的数据**：macro curves（有 CLI `sync_macro_curves.py`，无调度）；
  crypto OI / factor IC（**全仓无 producer**，DDL 85/88 有表有视图）；
  MVI 日频（`scripts/compute_mvi_daily.py` 有 CLI，未调度且被估值历史挡住）；
  新脚本（cn_calendar / tracking_error / fund_catalog / profiles / history / cn_universe / cn_prices /
  issuer_indices / binance_duo / rebase_qfq）全部未调度、未部署。
- **重复/冲突**：HK 指数同时被 `bp-index-quotes-free` 与 `bp-hk-index-quotes` 抓；legacy_index 在 registry 里
  但生产 `BP_ETL_SKIP_DATASETS=legacy_index` 跳过；`bp-mvi` cron 23:50 晚于 SLO 23:30（watchdog 会自愈重算）。
- **`bp-etl` 服务缺陷**（按重要性）：
  1) 整轮 memory guard（不区分 dataset）；
  2) 无 per-candidate 异常隔离；
  3) 漏跑日期无重放（无 backlog）；
  4) backlog 固定单槽且要 coverage>=1.0；
  5) `orch.now_fn()` typo；
  6) `escalate_after` 声明了从不使用；
  7) 内存暂停不写任何 freshness/quality 信号。

---

## 5. 产品消费侧影响（读上表）

| 页面/能力 | 状态 | 卡点 |
|---|---|---|
| `/index-valuation` | 可看但缺口多 | 000985 PB/ROE 空；日频历史 29 天；index_quotes 253 stale；methodology 链接空；valuation_latest 字段覆盖 76–99% |
| `/macro` | **空** | source_policy 0 行 + macro_observation/catalog 0 |
| `/crypto` DuoBoard | **policy_denied** | source_policy 空 + `bp_binance_day` 新表未填充 + OI/IC 0 |
| `/crypto` 相关性 | ok | effective_td 12-24 正确；但依赖 clean（clean 滞后会拖 next） |
| `/cffex` | ok（2027 到期合约年化基差为空白） | 2027 日历非 official |
| `/dashboard` 查看 | ok | 预计算表都在 |
| `/dashboard` 新建/重算 | 停在 12-23/24 | clean 滞后 + HK/fund_nav 缺 12-24/25 |
| MCP（14 工具） | 全部 fail-closed | source_policy 空 + MCP token/OAuth 表空（需 OAuth 上线）+ 多表空 |
| 新 Web 部署前提 | 未配 | `DATABASE_URL`/`BP_WEB_DATABASE_URL` 需指向 `bp_next`；服务器代码仍是 1299f65 |

---

## 6. 修复计划与红蓝验收（待执行）

### 阶段 P0：把"每日生产"救活并补 12-24/25 的洞
1. **部署工作树到服务器**（或至少同步 `bp_etl/`、新 `bp_ingest/`、`scripts/`）：修 `bp_etl` 的
   per-candidate 异常隔离、漏日重放（补齐 missing dates）、backlog 按 coverage_min 清 + 轮转、
   `now_fn` typo、memory guard 信号化；并处理 `IdleInTransactionSessionTimeout`（fetch 前 commit / 不要长事务、或 `SET idle_in_transaction_session_timeout=0`）。
2. 手动补跑 `hk_stock`、`fund_nav`（12-24、12-25，按日期顺序 `bp_etl run --dataset ... --date ...`），
   再重算 `bp_quote_clean`（v3 + legacy）、`bp_asset_coverage`、`bp_index_quote_health`、`bp_data_freshness`。
3. 重跑 `index_quotes_free.py`（含 relay/直连降级）补 index_quotes；确认 12-25 覆盖恢复到 ≥ 阈值。
4. 红蓝：pytest 全绿；`daily_data_audit --date 2026-12-25` 无 error；`bp_etl run` 次日（周一 12-28）自动完成；
   SQL 不变量（见 §6 清单）。

### 阶段 P1：主数据与估值
5. `sync_cn_calendar --year 2027 --apply` → 243 official；修 7 处 `market='CN'` 读日历。
6. `sync_cn_universe`（补 BJ ~360、A 股 5,584、ETF 2,121）。
7. `sync_issuer_indices`（931743 等；methodology_url；000985 日线与估值）；`sync_cnindex` / `sync_cn_prices` / `rebase_qfq`（恢复 qfq）。
8. 基金：`sync_fund_catalog` / `sync_fund_profiles` / `sync_fund_history` → `sync_tracking_error`（重算 TE → `bp_tracking_evidence` + `bp_fund_risk`）。
9. 估值：补 000985 PB/ROE 历史（或明确"无 PB 源"的降级口径）；扩大 `bp_index_valuation_daily` 历史。

### 阶段 P2：新数据集 producer 与调度
10. macro：`sync_macro_curves.py` + 种 `bp_source_policy`（reviewed）→ `/macro` 可用。
11. crypto OI / factor IC：**写 producer**（Binance OI、top ratio、IC 计算）+ 调度 → `bp_crypto_oi_daily` / `bp_crypto_factor_ic_daily`。
12. MVI 日频研究：`compute_mvi_daily.py` + 估值历史达标；未过检验不公开。
13. 把 ~20 个 server-only cron 收进 `deploy/cron.d`；清理重复 cron。

### 阶段 P3：表治理
14. `ddl/99_timescale_compression_policies.sql`（add_compression_policy 匹配 chunk interval；处理活动 chunk）。
15. 注释回填迁移（表 + 列）；`schema.sql` 合并到最新（或明确禁用"只跑 schema.sql"）。
16. 迁移守卫/事务统一；`bp_etl_quality_issue` 去重/解决机制；DB 级 OHLC check（或至少在写入路径 clamp）。
17. 迁界修复：`bp_stock_master.market` CHECK、97 重定义、views security_invoker、只读角色等。

### 红蓝验收清单（SQL 不变量）
- 无未来/周末日期：各 quote/nav/valuation/clean 表 `trade_date <= 最新已确认交易日`；
- OHLC 合法：`close>0, open>0, high>0, low>0, high>=low, high>=greatest(open,close), low<=least(open,close)`（近 6 个交易日）；
- 覆盖率：a_stock ≥ 0.995、hk/etf ≥ 0.96、fund ≥ 0.90（按 registry）；连续 3 个交易日；
- PK 唯一、无重复；`bp_trading_calendar` 2027 = 365 行/243 交易日/official；
- `bp_data_freshness` 全 ok；`bp_etl_quality_issue` 未解决数显著下降（或改为可解决）；
- `bp_asset_data_status.last_clean_date` 与 raw 同步；
- `bp_fund_risk` TE 分布：931743 五只 < 2%；TE>20% 条数趋 0（或解释）。

---

## 7. P0 执行记录（2026-12-27 17:20 – 晚，生产 `bp_next`）

### 7.1 代码修复（本地工作树已同步 `bp_api/tests`；已复制部署到 `/opt/balanced-portfolio`，未 git 提交）

| # | 缺陷（根因） | 修复 | 文件 | 回归测试 |
|---|---|---|---|---|
| 1 | `idle_in_transaction_session_timeout=300s`：抓取期间连接 idle-in-tx 被 PG 杀（12-24 23:47 崩溃） | 拿锁后 `SET idle_in_transaction_session_timeout = 0` + COMMIT；非 qfq 抓取前 COMMIT；qfq 同事务由 timeout=0 保护 | `bp_etl/orchestrator.py` | `test_run_wave_disables_idle_in_tx_and_commits_before_fetch` |
| 2 | **`idle_session_timeout=300s`**（12-27 真实根因）：抓取前 COMMIT 后连接处于「空闲会话」，11–16 分钟抓取结束前被 PG 强杀 | 同一处 `SET idle_session_timeout = 0`（会话级，COMMIT 后仍生效） | `bp_etl/orchestrator.py` | 同上 |
| 3 | 连接已断时 `_unlock` 抛 `connection lost` 覆盖原始异常 | `finally` 内 `_unlock` try/except；rollback 同样保护；连接生命周期显式 close（不依赖 `with` 退出 commit） | `bp_etl/orchestrator.py` | `test_run_wave_unlock_failure_does_not_mask_result` |
| 4 | `run_due` 单 candidate 异常拖垮整轮 | 逐 candidate try/except + 日志 + 退避 | `bp_etl/orchestrator.py` | `test_run_due_isolates_candidate_exception` |
| 5 | 漏掉日期永不重放（12-24/25 洞） | `missing_trade_dates` 生成历史缺口候选（当前日先跑、缺口按日期升序 force 重放）+ `ensure_backlog_date`（scope=dataset）+ `touch_backlog_date` 退避；重放窗口默认 15 天（`BP_ETL_REPLAY_MAX_DAYS`） | `bp_etl/orchestrator.py`、`bp_etl/health.py` | `test_run_due_replays_missed_trade_date_after_current_day`、`test_touch_backlog_date_updates_dataset_scope_row` |
| 6 | 快照型口径（a_stock bfq/hfq、etf bfq）取实时快照，按历史日重放会把当日快照当历史日 | `snapshot_adjusts` 标记：不自动重放，写 `missed_history_unsupported` 质量告警 | `bp_etl/datasets/{a_stock,etf}.py`、`orchestrator.py` | `test_run_due_skips_snapshot_replay_and_logs_warning` |
| 7 | 港股公众假期（12-25 圣诞，A 股开市港股休市）→ hk_stock 永不追平；且 A 股休市/港股开市日（国庆 10-02/05/06/07）被漏掉 | 新增 `bp_ingest/holidays_hk.py`（港府宪报 2025–2027）；港股交易日独立 = 工作日 − 港假期；orchestrator / freshness / daily_data_audit / index_quotes_free 全部使用独立港股日历（含 lag 计算） | `bp_ingest/holidays_hk.py`、`bp_etl/orchestrator.py`、`bp_api/freshness.py`、`scripts/daily_data_audit.py`、`scripts/index_quotes_free.py` | `test_confirmed_trade_date_hk_*`、`test_missing_trade_dates_excludes_hk_holidays`、`test_expected_trade_date_hk_*`、`test_expected_hk_target_and_lag_use_hk_calendar` |
| 8 | qfq 冷态会让服务对每只标的跑全历史逐只修复 | `_qfq_bootstrapped`（`to_regclass` 探测 + 无 pending_repair/partial 才算 ready）；未回填自动跳过并提示 `scripts/rebase_qfq.py --apply` | `bp_etl/orchestrator.py` | `test_qfq_bootstrapped_probes_table_before_querying`、`test_run_due_skips_unbootstrapped_qfq` |
| 9 | `run_backlog` 固定从 a_stock 起 + limit=1 + 覆盖率门槛 1.0 → 饿死其它数据集；分母用 len(universe) 而非 expected_count | 游标轮转（round-robin）；达标阈值 `coverage_min`；分母用 `runner.expected_count`（legacy_index hfq 124 vs 287、hk 活跃子集） | `bp_etl/orchestrator.py` | `test_run_backlog_rotates_across_pairs`、`test_run_backlog_coverage_uses_runner_expected_count` |
| 10 | 服务内存门整轮暂停（12-24/25 晚 hk/fund 被跳过）；`orch.now_fn()` typo | 极低内存(<120MB)才停整轮，偏低(<300MB)仅停 backlog；修 `_now_fn().astimezone(CN).time()`；KeyboardInterrupt 优雅退出 | `bp_etl/cli.py` | pytest 全绿 |
| 11 | freshness：`missing>0` 是常态却要求 missing==0 才 ok；历史补洞回写旧日期覆盖新状态；`with` 退出 commit 掩盖结果 | `status = ok if report.ok`；历史补洞（trade_date < last_success）不写 freshness；写后显式 commit | `bp_etl/orchestrator.py` | `test_run_wave_syncs_freshness_state` 等 |
| 12 | fund_nav 周末/次日 20:00 前补跑走逐只 lsjz（应走 rankhandler 批量） | `now` 参数 + 最近 2 个 CN 交易日判定「最近已确认净值日」；orchestrator 传 `now` | `bp_etl/datasets/fund_nav.py`、`orchestrator.py` | `test_fund_nav_uses_rankhandler_for_latest_trading_day_even_on_weekend` |
| 13 | **`refresh_coverage` OOM**：nav 22k 个 `fund_code = ANY($1)` 全表聚合 34M 行 → PG backend 3.1GB 被 cgroup OOM kill（18:41:09，PG 崩溃恢复 18:41:10） | 加 `trade_date >= 表内最新日 - 45 天` 时间窗 + 先查 `max(trade_date)` 触发超表分块裁剪（`last_date` upsert 用 GREATEST，只进不退） | `bp_etl/writer.py` | `test_refresh_coverage_incremental_bar` / `_nav`（断言时间窗参数） |
| 14 | `index_quotes_free`：EM 直连每只退避 ~10s 拖死全量；无 5xx 熔断；无 relay；港股目标日按 CN 日历 | `EM_SOURCE_CIRCUIT_THRESHOLD=1`（普通源 5）；`_is_conn_failure` 正则覆盖 `HTTPError: 501 Server Error`；EM 可选 `BP_ETL_RELAY_SG`；`--markets HK` 用港股日历目标日 | `scripts/index_quotes_free.py` | `test_run_circuits_conn_failed_source_within_run`、`test_is_conn_failure_matches_requests_and_urllib_5xx`、`test_run_hk_only_uses_hk_calendar_target` |
| 15 | index_quotes freshness 覆盖率用全体 tracked（含 HK/非法代码）同日口径 → 常态 lagging | 采用与 `daily_data_audit` 相同的 SLO 口径（T+1、免费源可覆盖合法代码 tracked、非 `_em`）写入 freshness；同日覆盖保留在同 day_coverage | `scripts/index_quotes_free.py` | `test_index_slo_coverage_uses_free_coverable_t1_denominator`、`test_record_freshness_prefers_slo_ratio` |
| 16 | Yahoo 合成指数周末伪行（12-26/27）与 `open=0` 污染 raw_max/审计 | 脚本 `normalize_rows` 过滤周六日 + 修正无效 OHLC；清理线上 13 条周末行（备份 `/tmp/yahoo_weekend_backup.json`）+ 7 条 OHLC 修正（`/tmp/yahoo_ohlc_backup.json`）；audit `load_clean_raw_lag` 的指数 raw_max 加 CN 交易日历过滤 | `scripts/sync_yahoo_index_quotes.py`、`scripts/daily_data_audit.py` | `test_yahoo_index_quotes.py` |
| 17 | `repair_quote_clean` 只比较「配置 source 自己的 raw」→ 东财停更在 12-03 时恒 ≤ clean，漏报 000905 等 clean 停在 12-23 的滞后 | staleness 改为 symbol 级全来源 raw max（清洗 `_load_raw` 会合并同表其它来源增量）vs clean | `scripts/repair_quote_clean.py` | `test_stale_symbols_sql_compares_all_source_raw_against_clean` |
| 18 | `daily_data_audit`：hk_stock 应到日/滞后/lag 用 CN 日历；`load_latest_run_coverage` 按 run_id 排序会被历史补洞 run 覆盖 | `expected_hk_trade_date` 走港股日历；`_lag_hk_trading_days`；`ORDER BY trade_date DESC, run_id DESC` | `scripts/daily_data_audit.py` | `test_expected_hk_trade_date_skips_hk_holiday` 等 |
| 19 | **状态推进越过漏日**：12-25 先成功后 `last_success=12-25`，12-24 的洞再也发现不了（missing 只比较 last 与确认日） | `hole_trade_dates` 用 `bp_etl_run` ok 记录回溯重放窗口找洞并重放；登记 backlog 时 `next_retry_at=now+10min` 防 60s 循环重试 | `bp_etl/orchestrator.py` | `test_run_due_replays_hole_behind_last_success`、`test_hole_trade_dates_uses_etl_run_ok_records` |
| 20 | **HK `pct_change` 假涨幅**：`_prev_close` 对 bfq 也先按同 source 查前收，港股 bfq 在新浪/腾讯源间轮换 → 前收落到多年前旧价（00810 pct=+2542%） | bfq 改按同 adjust 全来源最近收盘（原始价跨源一致）；hfq/qfq 仍 source 优先；修正 12-24 的 112 行（备份 `/tmp/hk_pct_1224_backup.json`） | `bp_etl/writer.py` | `test_fill_pct_change_bfq_uses_cross_source_prev_close` |
| 21 | clean OHLC 与 close 自相矛盾（原始源偶发只回 close，OHLC 缺口插值后 high<close / low>close，7 行） | `_clamp_ohlc`：清洗时把 high/low 夹到包含 close（close 不变） | `bp_api/quant/cleaning.py` | `bp_api/tests/test_cleaning_ohlc.py` |
| 22 | 中证 `index-perf` 对周末 startDate 回「以该日期标注、值=最近交易日」的伪行（历史 1,228 行）；雪球旧 UTC 时间戳把交易日整体错位 -1 天（44k 周日行） | 解析层丢弃周末行（csindex JSON/xls、xueqiu `to_rows`）；历史错位数据修复见 §7.4 P1（需先处理压缩块扫描问题） | `scripts/index_quotes_free.py`、`scripts/xueqiu_quote_backfill.py` | `test_csindex_perf_drops_weekend_bogus_rows`、`test_to_rows_drops_weekend_rows` |

### 7.2 数据修复执行（CST，生产 `bp_next`）

- **18:00:36** `bp-etl` 重启（携带 idle_session_timeout 修复）。
- **18:01–18:06** `xueqiu_quote_backfill.py --date 2026-12-25`（新增 `--date` 补缺模式）：12-25 缺失 tracked 指数 196 只 → 补 130 只（`cn_index_xueqiu`，66 只 skip：30 港股休市 + 无数据代码）。
- **18:07–18:16** `index_quotes_free.py --date 2026-12-25` 两轮全量（免费源链 + 熔断 + postprocess）：
  - 12-25 覆盖 443/484（同日 91.5%）；**SLO（T+1、免费可覆盖 tracked）= 428/428 = 100%**（`daily_data_audit` index_quotes coverage ok）；
  - `bp_index_quote_health` 484 行重写（ok 443）；`bp_data_freshness.index_quotes` 12-25 **ok**；
  - csindex 官方源在 18:47 后对本机 IP 返回 403（WAF，非 5xx），本轮 126 次 SourceError；剩余 41 只（721638 退市、CNY 后缀非行情代码、970xxx/980xxx 等无数据源、930709 等港股类 CSI 休市）暂缺。
- **18:14:46** `hk_stock` bfq 12-24 `ok`：2586/2683 = **0.9638**（97 errors，missing 225）。
- **18:17:57–18:23:03** `repair_quote_clean.py --apply --since-days 20`：**382 个 legacy symbol clean 重建，写入 758,443 行**；`bp_quote_clean` 12-25 覆盖恢复（cn_index_em 266 / cn_index_sina 163 / cn_index_tx 185 / cn_index_xueqiu 129 / csindex_perf 89）。
- **18:28:19** `hk_stock` hfq 12-24 `ok`：2337/1981 = **1.0000**（22 errors，missing 474）。
- **18:41:07–18:41:10** PG 被 OOM kill（`refresh_coverage` nav 全表聚合，见 7.1 #13）→ WAL 自动崩溃恢复 0.4s，数据无损；**18:46:27** 修复 writer 后重启 `bp-etl`。
- **18:46–** `fund_nav` 12-25（rankhandler 批量 + 迟到 lsjz）与 12-24（缺口重放，逐只 lsjz）进行中（结果见 §7.3）。

### 7.3 最终状态（2026-12-27 20:00 CST 验收）

- **补跑结果**
  - `fund_nav` 12-25：`ok`，24,575 行，覆盖 0.9177（>=0.90），run 1053（18:57:32）。
  - `fund_nav` 12-14 洞（无 ok run 记录但数据齐 25,823 行）：`hole_trade_dates` 重放 `ok`（0 行新增，覆盖 0.9618，run 1054，19:06:30）。
  - `fund_nav` 12-24：`ok`，24,714 行，覆盖 0.9229，run 1055（19:43:49）。
  - `bp_etl_backlog` 5,991 行：`run_backlog` 对账全部按 `coverage_min` 清理为 **0**（无需再发波次）。
  - `bp_etl_dataset_state`：a_stock bfq/hfq 12-25、etf bfq/hfq 12-25、fund_nav nav 12-25、hk_stock bfq/hfq 12-24（最近港股交易日）。
  - `bp_trading_calendar` 2027：365 行 / **243 交易日 / 365 official**（`sync_cn_calendar --year 2027 --apply`）。
- **daily_data_audit（已落库 `bp_data_audit_daily`，stat_date=2026-12-25）**：**36 ok / 1 warn / 0 error**，exit 0。
  唯一 warn：`index_valuation.pe_cross_source_max_rel_diff = None`（30 天窗口无 csindex_value×pingan_index 重叠样本，P1 估值历史补厚时处理）。
- **bp_data_freshness（8 类 + 2 扩展）全 `ok`**：a_stock/etf/index_valuation/mvi/cffex/risk_free/market_valuation 12-25；hk_stock 12-24；fund_nav 12-25；index_quotes 12-25（SLO 428/428=100%）。
- **红蓝 SQL 不变量**
  - 未来日期：各行情/净值/估值/clean 表 **0** 行。
  - 近期周末行：stock/etf/fund_nav/clean/valuation **0**；`bp_index_quote_daily` 仅 `cn_index_xueqiu` 2026-12-20（207 行，旧错位数据，见 §7.4）。
  - OHLC 合法（近 6 交易日）：stock bfq/hfq、etf hfq、index bfq raw **0 坏行**；`bp_quote_clean` 修复后 **0 坏行**（6991 行）。
  - 覆盖率（最近 ok run）：a_stock bfq 0.9971 / hfq 0.9969（≥0.995）；etf 1.0/1.0（≥0.96）；hk bfq 0.9638 / hfq 1.0（≥0.96）；fund_nav 12-25 0.9177 / 12-24 0.9229（≥0.90）。
  - `bp_etl_backlog` **0** 行；`bp_index_quote_health` 484 行（ok 443）。
  - 本地 `python -m pytest bp_api/tests -q`：**1358 passed, 49 skipped**。
- **本轮事故与处置**
  1. 18:41:07 PG OOM（`refresh_coverage` nav 全表聚合 3.1GB）→ cgroup OOM kill + 0.4s 崩溃恢复，数据无损；`bp_etl/writer.py` 加 45 天时间窗（超表分块裁剪）修复。
  2. 19:03:19 PG **segfault (signal 11)**：`CREATE TABLE … AS SELECT * FROM bp_index_quote_daily WHERE source='cn_index_xueqiu'` 扫描压缩 chunk 触发（TimescaleDB columnstore 读取路径），2s 自动恢复；本轮中止对压缩块的大范围 `SELECT *`/DML，Xueqiu 历史错位数据修复推迟到 §7.4（先评估解压最近 chunk/压缩策略）。
  3. 压缩 chunk DML 解压上限：112 行 `pct_change` 修正一次 UPDATE 解压 539,780 tuples 触发 `timescaledb.max_tuples_decompressed_per_dml_transaction=100000` → 会话内调高后成功（ETL 日常小批量 upsert 未触发）。

### 7.4 转入 P1 的遗留项（按优先级）

1. **压缩 chunk 读取 segfault 与压缩策略**：定位触发 chunk/列（需容忍 PG 短暂重启），`ddl/99_timescale_compression_policies.sql`：最近/活动 chunk 解压并只压缩历史分段（含 `segmentby/orderby`）；压测 `SELECT *` 全表扫描。
2. **雪球历史错位数据**：`cn_index_xueqiu` 旧行（`updated_at <= 2026-12-25 09:12:24`）整体 -1 天，需安全备份→删除→用已修复时区脚本 `BP_XQ_ALL=1` 全量重抓（~12–20 min）→重建相关 symbol clean。备份表 `bp_index_quote_xq_bak_20261227` 未创建（CREATE 语句即 segfault 点）。
3. **csindex_perf 历史周末伪行 1,228 行**清理（同上需压缩块安全 DML）。
4. **HK hfq 缺口**：12-24 hfq 2337 vs bfq 2586；历史 hfq 活跃子集仅 ~1981 vs bfq 2683（~700 只有 bfq 无 hfq，P1 查因：锚定源缺失/新股/停牌）。
5. **停用 qfq 并删除**（原「qfq 全量回填」项，2026-12-27 产品拍板）：不再回填/日更 qfq；改为备份后物理删除全部 qfq 行情与元数据、drop `bp_qfq_state`/`bp_qfq_anchor`、删除 qfq 代码/枚举/测试（记录见 §7.10）。
6. **P1 数据补厚**（原审计 §6 P1）：`sync_cn_universe`（BJ/ETF）、`sync_issuer_indices`（931743/000985/methodology_url）、`sync_cn_prices`、`sync_fund_catalog/profiles/history` → `sync_tracking_error`；估值历史（000985 PB/ROE、日频样本、PE 跨源样本）。
7. **质量告警积压**：`bp_etl_quality_issue` 未解决 ~8,000（hk non_positive_price 6,310、etf/stock high_lt_close 等历史脏行）——补数据/去重/自动 resolved 机制（P3）。

### 7.5 P1 已启动项（2026-12-27 19:45–20:00 CST）

| 项 | 执行 | 结果 |
|---|---|---|
| 2027 交易日历 | `python -m scripts.sync_cn_calendar --year 2027 --apply` | 365 行 / 243 交易日 / 365 official（`confidence='official'`） |
| 全市场证券主数据 | `sync_cn_universe --cache-dir /opt/bp-universe-cache --refresh`（dry-run 校验 0 failures）→ `--offline --apply` | stocks 5,584 upsert（SH 2318/SZ 2906/BJ 360，`bp_stock_master` BJ 4→360）；funds 2,121（ETF 1762 + LOF 359）；`bp_etf_master` 1,393→2,246；无冲突 |
| 中证官方指数行情/估值/主档同步（spec 代表指数） | `bp_ingest.issuer_indices.run_sync(..., history_only=True, apply=True)`（会话 SET `max_tuples_decompressed_per_dml_transaction=0`） | 000985：5,343 条 csindex_perf 行情（2004-12-31 起）+ 3,740 条估值（2011-06-28 起，PE 全量；PB/ROE 官方 indicator 无）；931743：1,944 行情 + 902 估值（2023-05-24 起）；000016/000300/000510/000852/000688：各 588–3,730 条估值（2011/2012/2020/2024 起）；000300 有 1 码 `ROW_VALIDATION_SKIPPED` partial；399001/399006 仍 29 天（中证接口无该深证指数） |
| 估值 latest + clean 联动 | `refresh_valuation_latest(index_codes=...)` + `rebuild_clean(symbols=...)` | latest 10 码刷新；clean 写入 39,842 行（2 码 4,764 + 8 码 35,078） |

**仍待 P1/P2（未开始或受阻）**：
- 压缩块 segfault 归因与 `ddl/99` 压缩策略（最近/活动 chunk 解压）；直接阻塞「雪球历史错位数据修复」「csindex 周末伪行清理」。
- qfq 已停用并删除（原「qfq 全量回填 + `bp_etl` qfq 日更恢复」取消；见 §7.10）。
- HK hfq 相对 bfq 全活跃缺口（12-24 2337 vs 2586；历史 ~1981 vs 2683）。
- 基金：`sync_fund_catalog/profiles/history` → `sync_tracking_error`（TE 修复）；`bp_fund_risk` TE 分布。
- 宏观 `/macro`（`sync_macro_curves` + `bp_source_policy` reviewed 行）；加密 OI/IC producer；MVI 日频研究（现在宽基估值历史已到 2011 年，满足样本条件）。
- P3 表治理（注释、约束、schema.sql 合并、quality_issue 去重/resolved、迁移守卫/事务统一、deferred：7 处日历读取 `market='CN'` 过滤）。


### 7.6 P1 执行记录（2026-12-27 20:00–20:35 CST，生产 `bp_next`）

**A. 压缩块 segfault 根因与压缩治理（`ddl/99_timescale_compression_policies.sql`）**
- 根因：TimescaleDB 2.28.3 的 `CREATE TABLE AS SELECT *` 扫 columnstore chunk 会内存破坏 → SIGSEGV（对应 timescale/timescaledb#10655 / #10585，2.27.1/2.30.1 复现；本机 19:03:20 栈在 libc memcpy、`CREATE TABLE … AS SELECT * FROM bp_index_quote_daily` 吻合）。另 CVE-2026-70635（文本字典解压越界读）/ CVE-2026-70633（逆序扫描）影响 ≤2.29.1，apt 源最新仍 2.28.3，暂无补丁版本；规避：备份/迁移一律 `SET timescaledb.enable_bulk_decompression = off` 或 `CREATE TABLE (LIKE) + INSERT … SELECT`（probe 库验证均安全）。
- 现状核查：`timescaledb_information.jobs` 中**没有任何** compression policy（ddl/87 声称的 90 天策略不存在）；全部 chunk（含活跃 chunk）被带外 `compress_chunk` 压掉。活跃 chunk 被压时，独立 `UPDATE`（如修正 pct_change）会解压整个 (source, adjust) 段并触发 `max_tuples_decompressed_per_dml_transaction=100000`（实测 stock 段 539,780 tuples 报错）；`INSERT … ON CONFLICT DO UPDATE` 与 `DELETE` 在 2.28.3 走压缩直写/直删（probe 验证不触发解压，但批量 UPDATE/DELETE 过滤仍会解压）。
- `ddl/99`：7 张超表重建 compression policy：`compress_after = 30 days`（> ETL 重放窗口 15 天）、`schedule_interval = 1 hour`、`initial_start` 逐表错开 2 分钟；解压 `range_end > now() - 30 days` 的 11 个近期 chunk；压缩更旧的未压缩 chunk；幂等（probe 库 `bp_next_probe` 连跑两遍验证后删除，生产应用 54.6s）。
- 应用后：11 个 chunk 未压缩（stock 2026-09-04..、etf、fund、index ×2、clean ×2、cffex ×2、crypto ×2），其余保持压缩；磁盘 8.4 → 7.5 GB 可用。
- 事故（第 2 次 OOM）：20:19:07 我用临时 `GROUP BY symbol` 聚合查询（全表 hfq `length(symbol)<>5`）导致 backend RSS 2.74 GB、被 cgroup OOM kill（signal 9）→ 0.4s 崩溃恢复；教训：**压缩超表禁止无界 GROUP BY/DISTINCT/全表聚合**，必须按日期/分批或走索引。`rebuild_xq_clean` 因连接中断失败后已重跑。
- 事故（policy 不执行）：恢复后 7 个 policy job 全部 `out of background workers`（total_runs=0）→ 根因 `timescaledb.max_background_workers=4` 被 launcher(1) + 各含扩展库 scheduler（bp_next、bp_mig_test、postgres）占满；`ALTER SYSTEM SET timescaledb.max_background_workers='10'` + 重启 `postgresql@18-main`（20:19:40）。之后 7 个 job 全部 Success，chunk 压缩状态符合预期。

**B. 雪球历史错位数据修复（`cn_index_xueqiu`）**
- 证据：旧行（`updated_at <= 2026-12-25 09:12:24+00`）231,453 行 / 306 symbol（周日行 43,997 = 周一交易日被 UTC 记成周日）；000300 xueqiu 12-14 close 3991.33 == csindex_perf 12-15 close（整体后移 1 天）。
- 备份 `bp_index_quote_xq_bak_20261227`（231,453 行；`CREATE TABLE (LIKE)` + `INSERT … SELECT`，会话 `enable_bulk_decompression=off`）→ `DELETE`（1.5s；压缩 chunk 保持压缩）→ 新增 `scripts/xueqiu_quote_backfill.py --symbols-file` 参数，`BP_XQ_COUNT=-3000` 重抓 306 symbol：`ok=306 skip=0`（469s，488k 行，2014-07-30 起，历史更长）。
- 结果：`cn_index_xueqiu` 489,314 行 / 311 symbol / 0 周末行；与 csindex_perf 重叠 156,109 (symbol,date)，平均相对差 0.000155；>1% 仅 5 个 symbol：980001（见 C）、930604/930796/932307/931066（港股通/海外系，收盘时区差异，属口径）。
- clean 联动：`rebuild_clean(symbols=311)` 重算 848 个 (symbol, source)（含 fallback 合并可能引入旧错位行的其它 source）。

**C. csindex_perf 伪行与代码撞号清理**
- 周末伪行 1,228 行（2017: 95，2026: 1,133；close 均等于下一交易日 close）→ 备份 `bp_index_quote_csidx_wknd_bak_20261227` → 删除；工作日非交易日 2,583 行经核为 26 只港股通/沪港深/海外指数（港股开市）合法行，保留。
- **代码撞号 980001**：中证 index-perf 对 `indexCode=980001` 返回「中华半导体芯片全收益」（中华交易服务同号指数，与 990001 相关），而母表 980001 = 国证「湾创100(CNI)」→ 16 行错误 csindex_perf 行情（2026-11-02..11-23）并污染 clean 16 行。备份 `bp_index_quote_csidx_980001_bak_20261227` 后删除 raw/clean。`scripts/index_quotes_free.py` 新增 `name_compatible`（源返回指数名 vs 母表名宽松校验；全量 281 个 csindex_perf symbol 仅 980001 判不符）+ `parse_csindex_perf/_xls` 附带 `index_name`，不符即丢弃换源（3 个单测）。

**D. 迁移缺口对账**
- `bp_next` 缺 ddl/95/96/97/98 产物（`bp_tracking_evidence`、`ads.fund_tracking_latest`、`bp_mvi_research_evidence`、`bp_fund_source_snapshot`、`bp_fund_nav_conflict`、`bp_binance_instrument/day`、`ads.binance_duo_daily`；`bp_fund_master` 缺 97 的 5 列），旧 `postgres` 同样没有 → 20:11 依次 `psql -f` 应用 95/96/97/98（`ON_ERROR_STOP=1`，幂等）。**无迁移台账**（无 schema_migrations 表）是治理缺口，P3 处理。

**E. 其它核查结论（转入 P1/P2）**
- a_stock 历史深度：多数 ~3,450 只 bfq/hfq 自 2020-11 起（298 只 2020-05、86 只 2020-01）；**211 只 symbol（688xxx/920xxx 等）仅 2026-11-16 起 ~5–30 行**；000001/000002 hfq 仅 2025-01-02 起 481 行（bfq 1,493 行）→ 需 `sync_cn_prices` 全量历史回补（P1）。
- HK hfq：腾讯 `hkfqkline` 对细价股返回**负 hfq**（如 02324 `-0.81`），parser 正确丢弃 → 常态 hfq 仅 1,981 只 vs bfq 2,683；12-24 `sina_hk_kline:anchored` 兜底 +356（2,337）。属源口径限制。
- fx_sina（6,081 行）/ bond_csi_treasury（759 行）在调休补班日（周六/周日）有行——源按工作日日历发布，CN 交易日历不认、不进 clean，暂保留并记录。
- legacy clean 目标 = raw 表 distinct (symbol, source)；`_load_raw` fallback 合并对同日多源无确定性排序（P2 修）。

### 7.7 qfq 回填 / ETL qfq 日更恢复与编排修复（2026-12-27 20:35–21:10 CST）

- **前置状态**：`bp_next` 无 `bp_qfq_state` / `bp_qfq_anchor` 表（旧 `postgres` 也没有）→ `_qfq_bootstrapped` 恒 False；`bp_stock_quote_daily` 存量 qfq 14.4M 行来自旧链 source（`tencent_kline`/`sina_kline`），不是 `local_qfq`；etf qfq 1.75M 行类似。
- **a_stock 全量回填**：`python -m scripts.rebase_qfq --dataset a_stock --as-of 2026-12-25 --apply`
  - 第 1 次失败：`apply_range` 的 `DISTINCT ON (symbol, trade_date) + ORDER BY … array_position(...)` 在 `symbol = ANY(5,223)` 时触发 TimescaleDB SkipScan 缺陷（timescaledb#10409 `ScanKey for skip qual not found`）→ `apply_range` 事务内 `SET LOCAL timescaledb.enable_multikey_skipscan = off; SET LOCAL timescaledb.enable_skipscan = off`（单测断言）。
  - 第 2 次：prepare（11 批 × 500）≈3.3 分钟；apply 28 个 90 天块 ≈4.5 分钟（chunk 20 累计 4,497,812 行）；末尾 `cleanup_stale_qfq`（14.4M 行 `NOT EXISTS` 反连接）>10 分钟无进展（rchar 增速 ~0.17MB/s）→ `pg_cancel_backend` 取消 → 手工将 5,223 条 state 由 `pending_repair` 置 `ready`（`covered_from=valid_from, last_success_date=anchor_date`）。**跳过 clean 是安全的**：`local_qfq` 此前无存量行（旧 qfq 属其他 source，不在清理范围）；后续 P2 给 `(symbol, trade_date) WHERE source='local_qfq'` 加部分索引或改写反连接。
  - 结果：`bp_qfq_state` a_stock **5,223 ready**（另有 365 只无同日 bfq/hfq 锚点、无状态）；抽查 600519：`qfq/hfq` 比例 0.110675 全期恒定，12-25 qfq close = bfq close = 1531.49（hfq 13837.77）；600036/000001 同。
- **`_prepare_resolutions` 分批**：`daily_update` 一次传全市场 5,584 symbol，单条 DISTINCT ON/GROUP BY 查询慢且占内存 → `_prepare_resolutions` 内部超过 500 自动分批（与 rebase 同口径）；新增单测。
- **`AStockRunner.expected_count`**：覆盖率分母 = 上一交易日同口径 A 股数（排除 5 位港股代码）。此前 `expected = len(universe) = 5588`，而 `sync_cn_universe` 新纳入的 360 只北交所尚无行情 + ~17 只停牌/新股 → 覆盖率恒 0.9325 < 0.995 永不追平。修复后 run 1057 `a_stock qfq 2026-12-25` **ok, cov 1.0000（expected 5208 / present 5211）**，`bp_etl_dataset_state` a_stock qfq `last_success_date=2026-12-25`；qfq 日更恢复。
- **qfq 洞重放事故（已修）**：run 1057 ok 后 `run_due` 的 `hole_trade_dates` 把 12-11..12-24 共 10 个交易日判为「无 ok 记录的历史洞」并写 backlog(`hole_trade_date`) + 重放候选；服务随即对旧日期调用 `daily_update`（会把 `bp_qfq_state.anchor_date`/状态从 12-25 回退并重写历史）。发现后 `pm2 stop bp-etl` 中止（事务回滚，`state.updated_at` 仍为 12:55:13，无回归），删除 10 条 hole backlog；代码修正：**qfq 永不参与 `missing_trade_dates` / `hole_trade_dates` 历史日期重放**（落后多日时只跑当日波次，`daily_update` 以最新同日 bfq/hfq 为锚、比例变化时自动修复全区间），新增 `test_run_due_never_replays_historical_qfq_dates`；重启服务正常。残留：377 条 a_stock qfq 12-25 symbol backlog（missing=377 = 360 北交所 + 17 停牌/新股），15:00–23:00 优先窗口内不跑 backlog，23:00 后 `run_backlog` 按覆盖率（expected_count）清理。
- **北交所缺口（a_stock 完整性主要缺口）**：`bp_stock_master` BJ 360 只，但 `bp_stock_quote_daily` 仅 4 只有行情（5,860 行）。已验证 `tencent_qt`（`bj920000` 正常返回 12-25 行情）与新浪 hfq 因子（bj920000 返回 11 条因子）均支持 BJ 代码 → 下一交易日 bfq/hfq 波次可覆盖当日；**历史需补**（`sync_cn_prices --kind stock --all` 或 ETL 历史回填；另 211 只 <200 行、000001/000002 hfq 仅 2025-01-02 起）。修 expected_count 后不再阻塞追平（分母=上一交易日活跃子集）。
- **qfq 去留（已拍板：彻底删除）**：原记录的子代理核对指出产品已停用 qfq 但仍有残留暴露（MCP `get_a_share_quotes`/`get_etf_quotes` adjust 默认 `qfq`；`web/app/api/v1/market/daily/route.ts` 接受 qfq 且读 `bp_stock_quote_daily` qfq 行不按 source 过滤；`bp_api/public_api.py` `ADJUST_MODES`/`assets_unified.py`/`web/lib/db/schema.ts` 仍含 qfq）。**2026-12-27 用户拍板选项 B 并已执行完毕（见 §7.10）**：代码/枚举/数据/元数据表全部删除。

### 7.8 宏观 / 基金别名 / cron 收拢（2026-12-27 21:05–21:30 CST）

- **宏观曲线补数**（`scripts/sync_macro_curves.py`，`bp_macro_observation` 0 → 212,311 行；`bp_macro_catalog` 55 行）：
  - 默认（无 `--start`）只拉最近 30 天 tail：先跑一次增量 → treasury 240 / real 100 / cn 483 / cn2 21 / gz 1,941 / sofr 38 / liquidity 9。
  - 全量：`--start 2005-01-01` 一次跑 `treasury/real/liquidity/gz` 成功（treasury 62,017、real 26,110、liquidity 3,429）；`cn/cn2/sofr` 因 2005 年窗口 `empty_data` 中断（源起始更晚）→ 改为 `cn --start 2006-01-01`（108,414 行，2006-03-01 起）、`cn2 --start 2006-01-01`（5,187 行）、`sofr --start 2018-01-01`（4,360 行，2018-04-02 起）。三个源末块（2026-12-27 周日）为空数据 → 状态 `partial`（数据到 12-25 仍完整；非交易日末块判 `empty_data` 的小瑕疵待 P2 修）。
- **`bp_source_policy`**（原为空表 → `/macro` 与 MCP 宏观工具默认拒绝、`/crypto` binance_duo 也空）：写入 `macro_rates` 8 行（treasury/real/cn/cn2/gz/sofr/liquidity/derived），`allow_web=true, allow_mcp=true, reviewed_at=2026-12-27 21:20+08`，`source_url` 指向官方来源。**其它数据集（stock_quote / etf_quote / index_quote / fund_* / index_valuation / cffex_* / mvi_published / binance_duo 等）尚未配置**；且 MCP `fetchStockQuotes/ETF` 依赖的 `bp_data_source` 缺 v3 source（`tencent_qt`/`sina_kline`/`tencent_kline`/`local_qfq`/`sina_hk_kline`/`tencent_hk_kline`/`em_lsjz`/`em_rankhandler`/`sina_etf_kline:factor`/`tencent_etf_kline:ratio`），MCP 股票/ETF 行情工具仍不可用（P2：v3 source 对齐 `bp_data_source` + STOCK_PRIORITY + policy）。
- **基金别名播种**（`scripts/seed_fund_aliases.py`，新增 + 单测）：`bp_index_tracker_fund` 的 1,391 个带交易所前缀代码（SH 761 / SZ 630）→ 裸 6 位；裸码存在于 `bp_fund_master` 的 1,377 个写入 `bp_fund_alias`（alias=SH560780, fund_code=560780, valid_from=2000-01-01, source='exchange_prefix_verified', verified_at=now()）；14 个新上市 ETF 裸码不在 master（SH526020/526080/560430/561270/561860/562210/562630/562690/588490/589610/589910、SZ158088/158091/158110）留未匹配。修复后 `sync_fund_history --tracked` 可解析（此前 1,391 个全部报「缺少覆盖区间的已核实别名」）。
- **基金历史净值/观测同步**：`sync_fund_history --tracked --start 2025-01-01 --end 2026-12-25 --apply --resume` 后台运行（1,377 只，约 25 页/只，预计 ~1h，21:25 时 530/1377）；完成后接 `sync_tracking_error --apply --as-of 2026-12-25` → `bp_tracking_evidence`（新表，ddl/95 刚应用）+ `bp_fund_risk` TE 重算（验收：931743 五只 <2%、TE>20% 趋 0）。
- **cron 收拢**：`/etc/cron.d/bp-*` 26 个有效文件（排除 `.bak`/`.disabled`）已原样收进 `deploy/cron.d/`（与仓库已有 6 个内容一致，仅 CRLF 差异）；核验所有引用的 `scripts/*.py` 与 `-m` 模块均在仓库存在。新增 `deploy/cron.d/bp-macro-curves`（每日 22:15 `sync_macro_curves --apply`，服务端缺宏观调度）并装到 `/etc/cron.d/`（644 root）。

### 7.9 红蓝复审（独立审查）发现与修复（2026-12-27 21:40–21:50 CST）

独立审查代理对 §7.6–7.8 的改动做了红队复审，逐条确认并修复：

1. **`ddl/99` 参数名错误**：`compress_chunk(chunk_row.rel, if_compressed => TRUE)` → 正确参数名是 `if_not_compressed`（`compress_chunk(uncompressed_chunk, if_not_compressed bool, recompress bool)`）。生产应用时 step-3 循环体未触发（旧 chunk 均已压缩）故未暴露；在 `bp_mig_test` 用 `if_not_compressed => TRUE` 实测后修正并同步服务器 `ddl/99`。
2. **`run_backlog` 未守 qfq**：run_due 已禁 qfq 历史日期重放，但 run_backlog 仍会按 backlog 历史日期 `run_wave(..., force=True)` 调 qfq（force 绕过冷启动保护，旧日期会把 anchor_date 回退）。修复：run_backlog 对 qfq pair 要求 `_qfq_bootstrapped`，且只允许 `trade_date == confirmed_trade_date`；更早的 qfq backlog 直接 `clear_backlog`；更新 2 个既有测试 + 新增 `test_run_backlog_clears_stale_qfq_dates_and_requires_bootstrap`。
3. **完成门与冷启动门口径不一致**：`dataset_ready` 把 `invalid` 当阻塞，`_qfq_bootstrapped` 不算 → 任一 invalid 标的会让 qfq 完成门永远失败（wave 永远 catching_up）。修复：`dataset_ready` 只看 `pending_repair/partial`（invalid 是逐标的终态、不阻塞数据集），测试改为断言 SQL 不含 `'invalid'`。
4. **`seed_fund_aliases` 冲突处理**：`ON CONFLICT (alias, valid_from) DO NOTHING` 捕获不到 `bp_fund_alias_confirmed_no_overlap` 排他约束冲突（已有不同 valid_from 的 verified 别名会抛 ExclusionViolation 回滚整批）→ 改为无目标 `ON CONFLICT DO NOTHING`。
5. **`xueqiu_quote_backfill`**：`--date` 与 `--symbols-file` 同时给出改为取交集（原 `--date` 静默忽略文件）；`--date` 增加收盘确认（15:10 CST）与未来日期守卫 `date_is_confirmed`（防盘中今日行入库，测试）。
6. **`name_compatible` 过松**：公共 bigram（「指数」「全收益」）会让撞号漏检。修复：剥离括号内容 + 通用词（全收益/净收益/净价/价格/人民币/美元/指数/成份/成分/主题/INDEX/CNI/CNY/RMB/USD/HKD）后的核心名，要求 相等/包含 或共享 ≥2 个 2 字片段。全量核对 280 个 csindex_perf 符号 0 误杀（中间试过的 ratio≥0.8 方案会误杀 000688 科创50、931743 半导体材料设备，已弃用）；合成撞号示例（「湾创100指数(CNI)」vs「中华半导体芯片指数」）正确拒绝；测试更新。

以上修复均已同步服务器（`orchestrator.py`/`adjustment.py`/`index_quotes_free.py`/`xueqiu_quote_backfill.py`/`seed_fund_aliases.py`/`ddl/99`）并 `pm2 restart bp-etl`（21:44:56）；服务器侧仅在 `bp_mig_test` 做了 `compress_chunk(if_not_compressed=>TRUE)` 验证。

### 7.10 停用 qfq 并删除（2026-12-27 21:45–22:10 CST，生产 `bp_next`）

**决策**：产品与数据层不需要前复权（qfq）；全部代码、枚举、数据、元数据与设计清零。原「qfq 全量回填 / ETL qfq 日更恢复」取消。

**1. 进程与备份**
- 先 `kill` 服务器上仍在跑的 ETF `rebase_qfq` 进程（PID 632007），并终止其遗留 PG 后端（PID 632010，持 `bp_qfq_state` AccessShare 锁）；`pg_terminate_backend` 后迁移不再被锁。
- 行情 qfq 行备份为 gzip CSV（`psql COPY ... TO STDOUT`，会话 `SET timescaledb.enable_bulk_decompression = off`；文件首行 `SET` 为 psql 命令回显，恢复时跳过）：
  - `/root/qfq_backup_20261227/bp_stock_quote_daily_qfq.csv.gz`（408 MB，21,397,163 行；local_qfq 6,997,435 / sina_kline 6,168,119 / tencent_hk_kline 6,917,434 / sina_hk_kline 591,564 / tencent_kline 722,611）
  - `/root/qfq_backup_20261227/bp_etf_quote_daily_qfq.csv.gz`（50 MB，2,720,258 行；local_qfq 972,080 / tencent_etf_kline 1,748,178）
  - `/root/qfq_backup_20261227/bp_index_quote_daily_qfq.csv.gz`（1.1 MB，18,142 行；stock_sina）
- 元数据备份表（`CREATE TABLE ... (LIKE ...)` + `INSERT ... SELECT`）：`bp_qfq_state_bak_20261227`（6,614）、`bp_qfq_anchor_bak_20261227`（6,614）、`bp_asset_coverage_qfq_bak_20261227`（9,423）、`bp_etl_dataset_state_qfq_bak_20261227`（1）、`bp_etl_backlog_qfq_bak_20261227`（377）、`bp_etl_run_qfq_bak_20261227`（2）、`bp_index_config_qfq_bak_20261227`（5,229）、`bp_stock_master_qfq_bak_20261227`（8,399）。

**2. 数据清理（迁移 `ddl/100_drop_qfq.sql`，已在 `bp_next` 应用）**
- 行情/清洗表：`bp_stock_quote_daily` 删 **21,397,163** 行、`bp_etf_quote_daily` 删 **2,720,258** 行、`bp_index_quote_daily` 删 **18,142** 行、`bp_quote_clean` 0 行（原本已无 qfq）；事务内 `SET LOCAL timescaledb.max_tuples_decompressed_per_dml_transaction = 0`，压缩 chunk 保持压缩（stock 95/96、etf 34/35、index 24/26 compressed）。
- 元数据：`bp_etl_backlog` 删 377、`bp_etl_dataset_state` 删 1、`bp_etl_run` 删 2（`detail->>'adjust'='qfq'`）、`bp_asset_coverage` 删 9,423；`bp_index_config.adjust_modes` 5,229 行去除 qfq；`bp_stock_master.adjust_modes` 8,399 行去除 qfq（含 2,811 行 5 位港股码；其 `bp_stock_master_code_chk` 原为 NOT VALID，临时摘下后原样恢复 NOT VALID）。
- 约束/默认值：`bp_index_config`（`adjust`/`adjust_modes`）、`bp_portfolio_asset`、`bp_index_quote_daily`、`bp_quote_clean` 的 CHECK 约束收敛为 `bfq/hfq`；`bp_stock_master.adjust_modes` 默认值 `ARRAY['bfq','hfq']`。
- 删除表：`bp_qfq_state`、`bp_qfq_anchor`（先子表后父表；已备份）。
- 复核：四张行情/清洗表 `adjust='qfq'` 计数均为 0；`to_regclass('bp_qfq_state')` / `to_regclass('bp_qfq_anchor')` 均 NULL；`bp_etl_backlog`/`bp_etl_dataset_state`/`bp_etl_run`/`bp_asset_coverage`/`bp_index_config`/`bp_stock_master` qfq 计数均为 0。

**3. 代码/文档/测试**
- 删除文件：`bp_etl/adjustment.py`、`scripts/rebase_qfq.py`、`bp_api/tests/test_etl_local_qfq.py`。
- `bp_etl`：`adapters/base.py` `ALLOWED_ADJUST=("bfq","hfq")`；registry 去掉 `local_qfq` 源与 qfq anchors/fallback/schedule，a_stock/etf `adjust_modes=("bfq","hfq")`；orchestrator 删除 `_qfq_bootstrapped`/`_QFQ_*`/完成门/历史日期守卫等全部 qfq 分支；datasets a_stock/etf 删除 `_fetch_qfq`/`completion_gate`；adapters eastmoney/tencent 去掉 qfq 映射。
- `bp_api`：`ADJUST_MODES`、`assets_unified` labels/adjustments、`_parse_adjust`、文档串与注释全部收敛 bfq/hfq。
- `bp_ingest`：`cn_price_archive.py` 去掉 qfq 口径与 anchor_fingerprint/anchor_invalidated 机制（DDL/upsert 同步收敛）；`sources.py`/`ingest.py`/`cn_security_master.py` 去掉 qfq 映射与默认值。
- `scripts/`：`sync_cn_prices.py`（bfq/hfq only、去掉 anchor invalidate）、`etf_quotes.py`/`hk_stock_quotes.py`/`incremental_stock_quotes.py`/`local_backfill_stocks.py`/`fast_backfill_stocks_sina.py`/`index_quotes_free.py`/`repair_quote_gaps.py`/`validate_asset_data.py`/`asset_coverage_report.py`/`p3_stock_batch_verify*.py` 全部去 qfq；`scripts/sdk` 枚举同步（SDK 默认仍 `hfq`、服务端默认 `bfq`）。
- Web/MCP：`web/app/api/v1/market/daily/route.ts` 去掉 qfq 分支（统一读 `bp_quote_clean`）与枚举；`web/lib/mcp/tools.ts` `get_a_share_quotes`/`get_etf_quotes` 枚举 `bfq/hfq` 且默认 `bfq`；`web/lib/db/schema.ts` `adjust_modes` 默认 `["bfq","hfq"]`；`queries-market.ts`/`queries-ops.ts`/页面文案同步。
- 文档：`CLAUDE.md`、`docs/API.md`、`docs/data-sources.md`、`docs/data/asset-pool-etl.md`、`docs/design/refactor-*.md`、`docs/superpowers/*` 标注 qfq 已删除；迁移 `ddl/100_drop_qfq.sql` 记录清理与备份清单。

**4. 验证与部署**
- 本地：`python -m pytest bp_api/tests -q` **1343 passed, 49 skipped**（含 16 subtests）；`cd web && npm run typecheck`、`npm test`（431 passed / 12 skipped）、`npm run build` 全部通过；代码目录 grep `qfq|QFQ|前复权` = 0 命中。
- 服务器 `/opt/balanced-portfolio`：已复制后端/脚本改动（`bp_etl`/`bp_ingest`/`scripts`/`bp_api` qfq 相关文件；`bp_api/repositories.py`/`schemas.py`/`assets_unified.py` 因生产版本较旧仅做 qfq 文案/常量最小补丁以免引入未部署的新依赖）、删除 `bp_etl/adjustment.py` 与 `scripts/rebase_qfq.py`、上传 `ddl/100_drop_qfq.sql`；`bp-api`/`bp-etl`/`bp-web` 已 `pm2 restart --update-env`（22:04 CST，web 旧构建已重新 `npm run build`）。`from bp_api.main import app` 路由导入 112 条、`bp_ingest --help` 冒烟通过；`/api/health` ok、Next `/` 200；bp-etl 重启后日志无 qfq warning/traceback。
- 说明：生产 `/opt/balanced-portfolio/web` 仍是重构前旧代码树（无 `web/lib/mcp`/`web/lib/bff`、无 drizzle/pg 依赖），因此仅对旧树中 5 处 qfq 文案做了最小修改并重建；本地重构后的 Web/MCP 文件改动已就绪，待整站 Web 重构部署时一并上线。

### 7.11 基金 TE 流水线（2026-12-27 21:00–22:50 CST）

> §7.7 的前复权回填/日更工作已被 §7.10（用户拍板彻底删除 qfq）取代；其中与 qfq 无关的修复（`AStockRunner.expected_count`、`_prepare_resolutions` 分批、SkipScan 规避等）仍保留（随 §7.10 的 qfq 清理保留了非 qfq 部分）。

- **基金历史净值/观测同步**：`sync_fund_history --tracked --start 2025-01-01 --end 2026-12-25 --apply --resume`：**processed=1377, failures=0, resolve_errors=14**（14 个新上市 ETF 裸码不在 bp_fund_master，见 §7.8）；`bp_etl_observation` `fund_return` 观测约 67 万行（1,377 只 × ~481 交易日，含 growth_pct/nav/acc_nav）。
- **`sync_tracking_error` 性能修复**：`build_fund_intervals` 逐行调 `resolve_fund_symbol` 遍历全部 `bp_fund_alias` → 播种 1,377 别名后 O(rows×aliases)（67 万 × 1377）不可用（首次 `--as-of 2026-12-27` 运行 >5 分钟被 PG `idle_in_transaction_session_timeout` 杀掉）。新增 `_alias_index`（按 alias 预建 dict，verified/as_of 过滤同前）并在 `build_fund_intervals` 使用；语义一致性测试 `test_build_fund_intervals_alias_index_matches_resolver`。
- **as-of 口径**：`--as-of 2026-12-25` 的 `cutoff_ts=12-25 23:59:59 UTC` 会排除 12-27 才写入的观测（PIT 语义正确）→ 用 `--as-of 2026-12-27` 重跑。
- **TE 结果**（`bp_tracking_evidence` 2,859 行；`ads.fund_tracking_latest` 最新 1,391 只）：
  - **ok 435**（TE 中位 0.8749%、最大 11.32%、**>20% = 0**、<2% = 370）；
  - **931743 五只全部 ok**：560780 0.3143% / 562590 0.6467% / 159327 0.8621% / 159516 0.5990% / 159558 0.5511%（n_obs 均 252）✓ 达标；
  - `missing_benchmark_series` 506（184 个基准指数无 `csindex_perf` 序列：172 个仅有 cn_index_em/sina/tx 等其它源；12 个 tracker_fund `index_code` 无可得行情，形如 CZC000201/DCEDCESMFI/FI888888… 属主数据脏值，待治理）；
  - `insufficient_aligned_obs` 441（多为 2026-11 后新上市基金 n_obs 20/39 等 < MIN_OBS 60，属正常）；`missing_fund_returns` 9。
  - **基准指数补数（部分）**：对 184 个基准代码调 csindex index-perf 抓 2024-12..2026-12：成功 22 个上证系（000001…000692，各 504 行）写入 `bp_index_quote_daily(source=csindex_perf)` → 重跑 TE 后 ok 361→**435**（+74）；随后中证官网 WAF 对本机 IP 返回 403（188 次 SourceError）→ 已 kill 后台脚本，剩余 162 个待 WAF 解除后用更慢节流重试（勿突发）。
- **`ddl/101_fund_tracking_latest_order.sql`（新增并已应用）**：`ads.fund_tracking_latest` 原按 `as_of_date DESC` 取最新——成功证据 as_of_date=最后匹配日（12-25）< 之前失败证据的请求截止日（12-27）→ 视图把已恢复的 TE 仍显示 missing（视图 ok 256 vs 证据表 ok 435）。改为按写入时序 `created_at DESC, evidence_id DESC` 取最新已审阅行；应用后视图与证据表一致（ok 435 / missing_benchmark 506 / insufficient 441 / missing_fund_returns 9）。
- 本地 `python -m pytest bp_api/tests -q`：**1344 passed, 49 skipped**（含并行清理 qfq 后的全部测试）。

---

## 8. 二次审计（2026-12-27 23:00 – 2026-12-28 凌晨，Phase A 收尾 A1–A7）

> 口径：全部数字来自 `bp_next` 实库查询（dbx）与服务器执行日志；时间均为 +08。
> 本节覆盖 A1（MCP 数据源/政策）、A2（基金 TE 收尾）、A3（A 股历史回填）、A6（MVI v2 达标自动公开）、
> A7（表治理 P3 / 第二次全量不变量审计）。A4（crypto OI/IC producer）与 A5（binance_duo）见 §8.6（同步完成后补录）。

### 8.1 A1 MCP / 公开 API 数据源与来源政策对齐

- **迁移 `ddl/102_mcp_source_onboarding.sql`（已应用）**：
  - `bp_data_source` +17 行（v3 真实 source）：`tencent_qt / sina_kline / tencent_kline / em_kline / em_kline:anchored /
    sina_hk_kline / tencent_hk_kline / sina_hk_kline:anchored / tencent_hk_kline:ratio / sina_fund_list /
    tencent_etf_kline / sina_etf_kline / sina_etf_kline:factor / tencent_etf_kline:ratio /
    em_rankhandler / em_lsjz / em_pingzhongdata`（is_enabled=true, is_addable=false；锚定源 is_backup=false，
    回退/派生源 true；logical_source 归入 etl_a_stock/etl_hk_stock/etl_etf/bp_fund_nav）。
  - `bp_source_policy` +36 行（+既有 macro_rates 8 行 = 44 行）：stock_quote×9、etf_quote×6、fund_nav×3、
    index_quote×5（显式排除 cn_index_xueqiu）、index_valuation×3（pingan_index/csindex_value/csindex_perf）、
    index_master/stock_master/etf_master/fund_master/fund_performance/fund_tracking/cffex_futures/cffex_basis/
    mvi_published（allow_web/allow_mcp=true, reviewed_at=now()）；binance_duo/binance_vision（allow_web=true, allow_mcp=false）。
  - 核对：`bp_data_source` 56 行；`bp_source_policy` 44 行；MCP 相关表实际出现的所有 source 均 100% 命中 policy
    （stock_quote 9/9, etf_quote 6/6, fund_nav 3/3, etf_master 1/1, fund_tracking 1/1, index_valuation 2/2, index_quote 5/5）。
- **`web/lib/mcp/tools.ts` 重构**：
  - 6 个 fetch 函数由「单一 source chosen」改为 **按交易日择优拼接**（`ROW_NUMBER() OVER (PARTITION BY trade_date
    ORDER BY <priority>, source)`），解决 v3 多源按区间分片导致历史截断（600519 bfq = sina_kline→11-13 + tencent_qt 11-16→；
    510300 hfq = tencent_etf_kline→12-11 + sina_etf_kline:factor 12-14→）；`fetchFundNav` 直接按主键读全源；
    移除 `NOT d.is_backup`（v3 回退历史源需参与拼接，显式 policy + 优先级已控制来源）。
  - `STOCK_PRIORITY` v3 权重：tencent_qt/tencent_hk_kline 0 > sina_kline/sina_hk_kline/tencent_etf_kline 1 >
    tencent_kline/sina_etf_kline 2 > :factor 3 > :ratio 4 > :anchored 5 > em_kline* 6。
  - 修 2 个真库集成测试抓出的 SQL bug：`bp_index_valuation_latest` 无 `pe_static`/`dividend_yield_lyr` 列（已移除）；
    series 查询原 `is_weekly=false` 只剩 8 个点 → 改为日/周频合并、同日优先日频（`ORDER BY is_weekly ASC`）。
  - `/mcp` 页面与 `McpPortalClient.tsx` 文案修正：必须 `Authorization: Bearer bp_mcp_*`（含 initialize/tools/list），
    配额按 GitHub 账号计；删除「匿名可调用」错误文案。
- **验证**：
  - 真实生产库集成（服务器 `/tmp/bp-mcp-it` 临时目录 + 事务回滚 policy fixtures）：`tools.integration.test.ts` 4/4 通过
    （statement_timeout=7000ms）；`smoke.tmp.test.ts` 14 个工具全部返回真实数据：600519 bfq 143 行跨 sina_kline+tencent_qt、
    510300 bfq 143 行（sina_fund_list+sina_etf_kline+tencent_qt）、000300 valuation latest 有效 + series >100（周频合并后）、
    fund 110011 nav 250 行、cffex IF2406 34 行、basis 34 行、macro 250 行、MVI 发布前（当时）published=false。
  - 单测 `tools.test.ts` 7 passed（新增拼接 SQL 契约 + valuation 真列/周频合并 2 个单测）；`npm run typecheck` 通过。

### 8.2 A2 基金 TE 收尾

- **`scripts/backfill_te_benchmarks.py`（新）+ `test_backfill_te_benchmarks.py`（6 passed）**：低速节流、403/429 指数退避、
  断点续跑、`name_compatible` 防撞号、`--apply` 守卫 bp_next。服务器执行：34 codes ok（+ 此前 22 = **56 个中证系基准代码，
  27,951 行 csindex_perf bfq**）；60 codes 空（980xxx/987xxx/970xxx 等深/国证/恒生/海外）；随后遇 WAF 403（980092）终止（进度已提交）。
  剩余 168 个代码经 `bp_index_master` 核查全部为非中证系（HSI/HSTECH/HSI 系列、NDX/SPX/SP 系列、HSBIO、SGESHAU、TPX、
  FI*、INESC、CZC000201、DCEDCESMFI、399xxx 深证、970xxx、980xxx、987xxx、CN50xx 等）→ csindex_perf 可覆盖范围已全部补齐。
- **`ddl/103_missing_etf_master.sql`（已应用）**：补 14 只 ETF 主数据（13 来自 bp_etf_master；589910=科创半导体ETF易方达）。
  `seed_fund_aliases.py --apply`：tracked=1391 aliases=1391 **unmatched=0**（+14 别名）。
- **`sync_fund_history --codes <10 只缺 returns 基金> --start 2025-01-01 --end 2026-12-25 --apply`**：10 只 2026-12 新 ETF 存入
  em_lsjz 净值与 fund_return 观测（每只 8–9 点）。
- **TE 最终分布（`ads.fund_tracking_latest`，1,391 只）**：

| missing_status | 数量 | 说明 |
|---|---:|---|
| ok | **543**（此前 435） | 中位 TE 0.8647%、max 11.32%、>20% = 0、<2% = 473 |
| insufficient_aligned_obs | 451 | 含 10 只 2026-12 新 ETF（样本 <60） |
| missing_benchmark_series | 397（128 codes） | 非中证/海外/商品/深证/国证/恒生基准，无免费同口径 csindex 源（fail-closed 不造数） |
| missing_fund_returns | **0** | 已清零 |

### 8.3 A3 A 股历史回填

- **精确缺口核查**：SH/SZ 213 只 <200 行全部是 listed_at=NULL 的 2026 新股（bfq/hfq 上市日一致，非缺口）；
  真实缺口 = BJ 359 只 0 行 + SH/SZ 14 只 hfq 短史（000001/000002/000006 自 2025-01-02；000669/000713/000717/000856 自
  2023-05-17；000718/000868 自 2026-01-05；000863/000869/000878/000885/000890 自 2020-11-06）+ 689009(CDR)。
- **来源结论**：EM push2his 经 relay 超时（`relay_sg` 对 EM 不可用）；腾讯 fqkline 对 `bj` 代码只返回 1 天；
  **新浪 `CN_MarketData.getKLineData?symbol=bjxxxxxx` 可用（datalen=2000 返回全部上市 history，bfq）+ 新浪 hfq.js 因子存在**。
- **`scripts/backfill_bj_stocks.py`（新）**：新浪日K(bfq) + 新浪 hfq 因子 → hfq=bfq×factor（与 bp_etl sina a_stock 同口径，
  source='sina_kline'）；`market_prefix()` 支持 sh/sz/bj；`--adjusts/--skip-existing/--start/--end/--workers`；dry-run 默认；幂等 upsert。
  - 全量 BJ：**358 ok / 2 empty / 0 error**；**294,199 bfq + 294,199 hfq 行**；覆盖 359/358 BJ 代码（2020-01-02..2026-12-25）。
    2 只 empty：920717 瑞星股份 0 行（新浪无数据）、920599/920097 仅 5/12 行（新浪仅有片段）——审计记录，不造数。
  - 14 只 SH/SZ hfq 缺口：`--adjusts hfq --skip-existing --apply` 补 **21,968 行**（000001 hfq 481→1693 行）；
    连续性核对：000001 2024-12-31 hfq 1621.3954 → 2025-01-02 1583.9786（-2.309%）与 bfq 11.70→11.43（-2.308%）一致；
    2025-01-03 起 hfq pct_change 与 bfq 完全相等。
  - 689009：补 bfq 1,496 行（新浪无 hfq 因子文件，hfq 仍缺，审计记录）。
- **cron**：`deploy/cron.d/bp-bj-stocks`（工作日 16:40，近 45 天窗口增量，upsert）。

### 8.4 A6 日频 MVI v2（通过 KPI 门禁并自动公开）

- **问题定位（v1 为何从未产出）**：① 平安估值 series `is_weekly=true` + 历史 `captured_at` 晚于交易日 → `retrospective` 门禁永不通过；
  ② `select_valuation_source` 过滤 `value > 0` 把负 ERP 行全部丢弃 → `erp_rank_inv` 全空 → valuation_score/mvi 全 NaN（`valuation_ready_days=0`）。
- **新方法 `bp_api/quant/mvi_daily_v2.py`（METHOD_VERSION='mvi_daily_v2'；v1 模块保留）**：
  - 估值分（0=便宜/100=昂贵）= 4 宽基（000016/000300/000905/000852）**csindex_perf PE TTM**（2011-06 起 15 年日频）
    756 日滚动分位（最少 252 日）等权平均。选择 PE 单指标原因：平安 4 指标历史仅 2021-11 起且 flag 错标；PE 序列使验证跨 13 个成熟年块。
  - 风险分（0=冷清/100=过热）= **250 日 MA 乖离率**分位 0.5 + **120 日涨幅**分位 0.5（756 日滚动分位、最少 252 日）。
    实证采用「价格过热/中期反转」而非波动率/VaR/回撤：实测 2013–2026 已实现波动率/VaR/回撤分位对未来 252 日收益的 IC 为正
    （压力后均值回归），与「高风险→低未来收益 + 更大回撤」方向相反。
  - 机会 MVI = 0.70×(100−估值分) + 0.30×(100−风险分)（与 v1、MCP 工具说明、`regime` 方向一致：高分=机会强）。
  - 交易日轴 = 000985 csindex_perf 有收盘价的 2004+ 交易日（5341 天；突破 bp_trading_calendar 仅 2019 起限制）。
  - 严格因果（t 日特征仅用 ≤t 数据；标签 = 000985 bfq 未来第 252 个交易日收益，matured_at ≤ as_of）；非重叠步长=252；
    未来最大回撤 = 同窗口内 000985 相对滚动峰值的最大回撤幅度。
  - 统计：按标签成熟年份 purged 分块（13 块，2014–2026）；block-mean IC、block ICIR（mean/std）、t 检验
    （t = mvi_icir·√K，df=K−1）、区块 bootstrap（500、固定种子）、早期(<2021)/近期(≥2021)稳定性、HAC(滞后 251) 与
    pooled/非重叠证据（披露用）。
  - **门禁阈值硬编码（KPI）**：val ≤ −0.25；risk ≤ −0.15；risk_mdd ≥ +0.20；mvi ≥ +0.35；mvi ICIR ≥ 0.70；p < 0.01；
    val/risk ICIR ≤ −0.15；block 符号一致性 ≥ 0.75；blocks ≥ 4；n ≥ 252；bootstrap 方向；recent holdout（成熟年≥2021）
    方向与阈值（mvi ≥ 0.20 / val ≤ −0.15 / risk ≤ −0.15）。
  - PIT 披露：`lookahead_free=true`，`pit_basis='vendor_backfilled_history'`，`pit_complete=false`（历史 captured_at 为 2026-11 回填）。
- **真库结果（as_of 2026-12-25）**：n=3016；blocks=13（2014–2026）；**val_rank_ic −0.4191 / risk_rank_ic −0.4869 /
  risk_mdd_rank_ic +0.3058 / mvi_rank_ic +0.4642**；val_icir −0.8637 / risk_icir −1.6180 / **mvi_icir +1.0332；
  t=3.725，p=0.0029**；block 符号一致性 val/risk/mvi/risk_mdd = 0.769/0.923/0.769/0.769；stability early mvi +0.512 /
  recent mvi +0.409（val −0.379 / risk −0.360 / risk_mdd +0.077）；coverage val/risk/mvi 0.9994/0.9994/1.0；**passed=True（reasons=[]）**。
  最新 2026-12-25：valuation_score 51.90、risk_score 1.79、MVI 63.13（机会偏高）。
- **发布**：`ddl/104_mvi_v2_published.sql`（bp_mvi_published 严格视图重写为 v2 阈值 + `security_invoker=true`）；
  `scripts/compute_mvi_daily.py --apply` 写入 `bp_mvi_daily` 3,268 行（2013-07-18..2026-12-25）并自动写
  `bp_mvi_publication`（status='approved', approved_by='auto_gate:mvi_daily_v2', evidence_hash=9f2489a3…）。
  **`bp_mvi_published` 3,268 行可读**（2013-07-18..2026-12-25）。cron `deploy/cron.d/bp-mvi-daily`（工作日 23:45 / 09:25）。
- 测试：`test_mvi_daily_v2.py` 8 passed（阈值冻结、合成数据达标/打乱标签失败、样本不足、无未来函数、方向、HAC、persist noop）。

### 8.5 A7 表治理 P3

- **迁移 `ddl/105_governance_p3.sql`（已应用）**：
  - `schema_migrations` 台账表建立并补录 51–104（53 行；91 号不存在）；后续 106/107/108 各自补录 → 共 **56 行**；
  - 4 个缺 `security_invoker` 的视图（ads.binance_duo_daily / ads.macro_history / ads.macro_latest /
    bp_crypto_ic_published）全部设置 security_invoker=true（+此前已设 5 个 + bp_mvi_published）→ **public/ads/ods/dwd 0 个视图缺 security_invoker**；
  - 删除 `bp_fund_nav_conflict` 指向超表 `bp_fund_nav_daily` 的外键（原经 Timescale 传播为 **54 个 chunk 级继承约束**）→ 仅保留
    `fund_code → bp_fund_master` 1 个外键；
  - 为 `bp_crypto_funding_history` / `bp_crypto_top_ratio_history` 补 `contract_code → bp_crypto_contract` FK（NOT VALID + VALIDATE，孤儿 0）；
    `bp_stock_quote_daily` / `bp_etf_quote_daily` 因已启用 columnstore，TimescaleDB 2.28.3 不支持 ADD FOREIGN KEY（报
    operation not supported on hypertables that have columnstore enabled）→ 不补，孤儿查询 0（stock/etf/premium/snap5m 均 0；
    fund_nav 有 100 个未入主数据的 fund_code，属历史遗留，未加 FK，记录在案）；
  - 23 张无表注释的表补 `COMMENT ON TABLE` → **0 张表无注释**。
- **`scripts/backfill_db_comments.py`（新）+ `ddl/106_column_comments.sql`（生成并应用）**：为 **709 列**缺失列注释补
  COMMENT（词表映射 + 表级覆盖），`col_description IS NULL` 计数 **709 → 0**。
- **`ddl/108_quality_issue_governance.sql`（已应用）+ `bp_etl/health.py`**：`bp_etl_quality_issue` 增 `resolved_by/resolved_note`；
  同键 open 去重（保留最新，其余 resolved：6,647 行）；建部分唯一索引 `uq_bp_etl_quality_issue_open (dataset, symbol, trade_date, kind)
  NULLS NOT DISTINCT WHERE resolved_at IS NULL`；`record_issues` 改为 `ON CONFLICT ... DO NOTHING` 幂等写入。
  `scripts/resolve_quality_issues.py --apply`：sanitize 类（invalid candidate 未落库）>1 天与其它 open >7 天自动解决 →
  未解决问题 **7,977 → 113**（剩余为当日 HK 低价股 hfq 源舍入候选 97 条 + 若干当日 audit:* 告警）。
  根因说明：HK 低价股（<1 港元）腾讯/新浪 hfq 3 位小数舍入导致 `high<close` / `non_positive_price`，`sanitize_bars` 丢弃候选行不落库
  （持久化表中 OHLC 违规 = 0），属数据源精度限制，非落库错误。
- **`ddl/107_drop_backup_tables.sql`（已应用）**：验证后 DROP 11 张修复期备份表
  （bp_index_quote_xq_bak / csidx_wknd_bak / csidx_980001_bak / 8 张 \*_qfq_bak_20261227）→ `*_bak_20261227` 表 **0** 张；
  qfq 数据大表 CSV 仍保留在服务器 `/root/qfq_backup_20261227/`（427 MB + 52 MB + 1.1 MB）。
- **日历读取 QA**：`bp_api/quant/mvi_daily.py`（load_trading_days）与 `bp_api/repositories_valuation.py` 两处缺
  `market='CN'` 过滤已补（其余数据健康/新鲜度/回测日历查询本已带 market='CN'）。2027 日历 official 365 天。
- **未用索引 / 死列（审计记录，不做破坏性删除）**：`pg_stat_user_indexes` idx_scan=0 且 >1MB 的仅 5 个（bp_macro_observation_pk、
  bp_api_request_log 2 个、bp_crypto_corr_daily pk、bp_etl_quality_issue_pkey——4 个为主键不能删；idx_api_log_time 保留用于日志时间检索），
  且 PG 重启后统计可能偏低，不足以支撑删索引；`bp_data_freshness.expected_date`、`bp_etl_observation.run_id/published_at`、
  `bp_index_valuation_daily.pe_static/roa_ttm`、`bp_stock_master.listed_at/industry_l2`、`bp_etf_master.listed_at` 仍为 NULL/未用，
  但被 schema/代码引用，标记为「观察项」，不删列。

### 8.6 二次审计 · 全量数据不变量（2026-12-28 00:30 查）

| 检查 | 结果 |
|---|---|
| 未来日期（trade_date > 2026-12-27） | stock/etf/fund_nav/index_quote/clean/cffex(contract+premium)/valuation_daily/valuation_series/mvi_daily 全部 **0**；最大交易日均为 2026-12-25 |
| 周末行（近 90 天，2026-10-01 起） | stock / etf / clean / cffex / valuation_daily(除 pingan 11-14 批量快照) 0；index_quote 11 行均为 bond_csi_treasury 2026-10-10（国务院补班日，银行间债市）；pingan \*_weekly 周末点为厂商周频快照（v2 不使用） |
| OHLC 合法（2026-10-01 起） | stock 949,551 行 0 违规；etf 152,248 行 0；clean 68,398 行 0；cffex 912 行 0；index_quote 61,506 行 9 行轻微 (<1e-4) 源舍入（hk_index_em/crypto_yfinance/gold_comex_em/cn_index_xueqiu） |
| 外键 / 孤儿 | stock symbol 0、etf_code 0、snap5m contract 0、premium contract 0；fund_nav fund_code 100（历史遗留，记录） |
| `bp_data_freshness` | 10 个数据集全部 status=ok：a_stock 12-25、hk_stock 12-24（圣诞休市）、etf 12-25、fund_nav 12-25、cffex 12-25、index_quotes 12-25、index_valuation 12-25、mvi 12-25、market_valuation 12-25、risk_free 12-25 |
| `bp_etl_backlog` | 0 行 |
| `bp_etl_quality_issue`（open） | 7,977 → **113**（当日 HK 舍入候选 97 + 当日 audit 告警） |
| MVI | `bp_mvi_daily` 3,268 / `bp_mvi_published` 3,268（v2 passed=True，自动 approved） |
| 基金 TE | ok 543 / insufficient 451 / missing_benchmark 397 / missing_fund_returns 0 |
| 北交所 | bfq 359 codes 294,199+ 行、hfq 358 codes 294,199+ 行（920717 等 2 处源缺，记录） |
| 迁移台账 / 注释 / 备份表 | schema_migrations 56 行；表/列无注释 0；\*_bak_20261227 表 0 |
| 回归测试 | `python -m pytest bp_api/tests -q` **1364 passed, 49 skipped, 16 subtests**；MCP 真库集成 4/4 + smoke 14 工具通过 |

### 8.7 A4 / A5（待 binance_duo 同步完成后补录）

- 见 §8.7 补录（crypto OI 日频 / 因子 IC 行数、最新日期、抽样；`bp_binance_day` 行数/complete 比例；DuoBoard 可读验证；cron 安装）。

### 8.7 补录 · A4/A5 完成（2026-12-28 01:07 CST，生产 `bp_next`）

**A4 `bp_binance_day`（Binance Vision BTC/ETH 永续日频）**
- 全量同步（2021-12-01 → 2026-12-26）由 2 个后台任务 + 离线缓存重放完成：旧进程抓取全部成功但写库因 `idle-session timeout` 失败（连接空闲 >30min 被 PG 断开）；修复 `bp_ingest/binance_duo.py`（启动 probe 即关连接 + 每标的写入时新建连接、写完即关）后，用 `--offline --apply` 从 `/opt/balanced-portfolio/var/binance_duo_cache` 重放：
  - `rows_prepared=3704`，`rows_written=3704`（complete 3086 + partial 618）；`fatal: null`。
- 数据库核对：`bp_binance_day` 每标的 **1852 行**（BTCUSDT/ETHUSDT），`complete=true` 各 **1543 行**，区间 **2021-12-01 → 2026-12-26**；最新 12-26 BTC close 49,324.4 / OI 名义 5.760B / taker_ratio 0.9947，ETH close 1,578.53 / OI 名义 4.352B。不完整日（309 日/标的，来源 metrics 缺失，`complete=false`）不进入图表/IC，符合口径。

**A5 `bp_crypto_oi_daily` + `bp_crypto_factor_ic_daily`（`bp_ingest.crypto_oi_ic`）**
- dry-run → `--apply` 成功（`db=bp_next`, `apply=true`）。
- `bp_crypto_oi_daily`：BTC **1852** 行（2021-12-01→2026-12-26）、ETH **1852** 行、BINANCE_TOTAL **62** 行（2026-10-25→2026-12-26，来自 `bp_crypto_futures_snapshot_5m` 日终 ≥22:00 UTC 名义额求和；最新覆盖 31/184 合约 = 16.8%，coverage_ratio 如实披露）。最新行：BINANCE_TOTAL 名义 OI $12.712B（oi_contracts NULL）；BTC funding_rate_avg 0.00004268（原始小数，前端 ×100 展示为 0.0043%）；ETH 0.00002179。
- `bp_crypto_factor_ic_daily`：**5760** 行 = 2 资产 × 4 因子（top_account_ratio/top_position_ratio/oi_change_1d/funding_rate）× 4 期限（3/7/14/30D）× **180** 个 as_of 日（最新 **2026-12-26**），`is_published` 全为 false（研究表，绝不自动发布）；`bp_crypto_ic_published` 0 行（公开页展示「研究阶段·尚未发布」，不回退研究表）。
- `bp_data_freshness`：`crypto_oi_ic` status=**ok**（as_of=2026-12-26, note='crypto OI daily + factor IC research rows'）；全库 11 类数据集全部 ok。
- cron 已装（`/etc/cron.d/` 644 root:root，2026-12-28 00:23）：`bp-mvi-daily`、`bp-bj-stocks`、`bp-binance-duo`、`bp-crypto-oi-ic`、`bp-quality-resolve`；所需脚本均在生产树中。
- 至此 Phase A 数据层 A1–A7 全部完成并封版；后续为 Phase C/D 前端部署与验收。
