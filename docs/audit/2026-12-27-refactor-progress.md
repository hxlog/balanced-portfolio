# 全站重构 · 第二阶段进度台账（自主持续运行）

> 用途：Ralph Loop（Stop hook 持续回灌）每一轮开始先读本文件，结束时更新本文件，保证跨轮次一致。
> 已批准计划：`C:\Users\Xingyu Liu\.claude\plans\pasted-content-id-c4bf-codex-c-users-xi-enchanted-snowflake.md`
> 最后更新：2026-12-27 23:15 (+08)

## 0. 硬约束（每轮必守）

- **不使用 git**（用户决定：全部开发任务完成后再同步）；不做 commit/push/pull。
- **不打印任何密钥**（.env / PGPASSWORD / token / settings.json 内容）。
- 数据库只操作 `bp_next`（旧库 `postgres` 仅回退，不修改）；生产服务器操作经 motty 终端 session `w1:2`；
  只读 SQL 用 dbx 连接 `e6feb492-5640-4069-b3fd-da476b3a7e07`、`database: bp_next`；写库用
  `sudo -u postgres psql -d bp_next`（先上传 SQL 到 `/opt/balanced-portfolio` 或 `/tmp`）。
- 服务器 repo：`/opt/balanced-portfolio`；web 目录在服务器仍是旧树（Phase D 才部署新前端）；
  Python venv：`/opt/balanced-portfolio/.venv/bin/python`；云端 cron 在 `/etc/cron.d/bp-*`（repo 副本 `deploy/cron.d/`）。
- 每步：先测试/红蓝对抗审查（可用 Workflow/子代理并行与独立验证）再进入下一步；数据层完成后必须先出**二次审计报告**再进 Phase B。
- 用户已入睡：**不要停下等待确认**；按已批准计划与用户已选方向自主决策，把决策/理由写入 docs/audit 或 docs/design 供晨间复核。
- 绝不虚报完成；只有全部计划真正完成并验证通过时才输出完成 promise。

## 1. 用户已对齐的决定

- 顺序：**先收尾数据层 → 二次审计 → 全站前端 → 一次性部署**。
- 视觉：**现有设计系统精炼升级**（`docs/design-system.md` 白底 sky 蓝 + 深色；参考 Vercel/OpenAI 留白/排版/克制动效；首页保持已确认蓝白布局）。
  计划要求 Phase B 产出 2–3 套 HTML 变体；因用户入睡，按此既定方向自选最优变体并固化 `docs/design/2026-12-27-design-system-final.md`，变体保留供晨间复核。
- 部署：**全部完成后一次性部署**（不中途上线）；部署前备份、可回退。
- MVI：**样本外检验达标即自动公开**（阈值/样本外冻结写死代码+测试，达标写 `bp_mvi_published` 并在 `/index-valuation` 展示；不达标只显示研究状态）。
- qfq 已彻底删除（ddl/100；代码/数据/文档清零），不得复活。

## 2. Phase A 进度（数据层收尾 + 二次审计）

### A1 ✅ 完成（2026-12-27 23:10）
- `ddl/102_mcp_source_onboarding.sql`：v3 行情源入册 17 行（tencent_qt / sina_kline / tencent_kline / em_kline(:anchored) /
  sina_hk_kline / tencent_hk_kline(:ratio) / sina_hk_kline:anchored / sina_etf_kline(:factor) / tencent_etf_kline(:ratio) /
  em_rankhandler / em_lsjz / em_pingzhongdata / sina_fund_list / tencent_etf_kline 等）+ `bp_source_policy` 36 行
  （stock_master, stock_quote×9, etf_master, etf_quote×6, fund_master, fund_nav×3, fund_performance, fund_tracking,
  index_master, index_quote×5（排除 cn_index_xueqiu）, index_valuation×3（pingan_index/csindex_value/csindex_perf）,
  cffex_futures, cffex_basis, mvi_published, binance_duo(binance_vision, allow_web only)）。
  已应用到 `bp_next`（bp_data_source=56 行，bp_source_policy=44 行）；本地与服务器 ddl 文件一致。
- `web/lib/mcp/tools.ts`：
  - 6 个 fetch 函数改为**按交易日择优拼接**（`ROW_NUMBER() OVER (PARTITION BY trade_date ORDER BY priority, source)`），
    去掉 `NOT d.is_backup`（v3 历史按区间落在不同 source：600519 bfq = sina_kline→11-13 + tencent_qt 11-16→）；
    `fetchFundNav` 直接按主键 (fund_code, trade_date) 读全源（每日仅一行）。
  - 新增 `STOCK_PRIORITY` v3 权重（tencent_qt/tencent_hk_kline 0；sina_kline/sina_hk_kline/tencent_etf_kline 1；
    tencent_kline/sina_etf_kline 2；:factor 3；:ratio 4；:anchored 5；em_kline* 6）。
  - `fetch*` 返回 `sources` 列表，metadata.sources 列出实际用到的全部来源。
  - **修 2 个真实 SQL bug（真库集成测试抓出）**：`bp_index_valuation_latest` 无 `pe_static`/`dividend_yield_lyr`
    列（已从 SELECT/输出/units 移除）；series 查询原先 `is_weekly=false` 只剩 8 个点（000300 pe_ttm）→
    改为日/周频合并、同日优先日频（`ROW_NUMBER() OVER (PARTITION BY trade_date ORDER BY is_weekly ASC)`）。
  - `/mcp` 页面与 `McpPortalClient.tsx` 文案修正：MCP 必须 `Authorization: Bearer bp_mcp_*`，不支持匿名；配额按 GitHub 账号计。
- 测试：
  - `web/lib/mcp/tools.test.ts` 新增 2 个单测（拼接 SQL 契约 + valuation 真列/周频合并），7 passed；typecheck 通过。
  - 真库集成（服务器 `/tmp/bp-mcp-it` 临时目录 + 生产 bp_next）：`tools.integration.test.ts` 4/4 passed（fixtures 已更新为真 source 名）；
    `smoke.tmp.test.ts` 验证 14 个工具真实返回（600519 bfq 143 行跨 sina_kline+tencent_qt；510300 bfq 143 行；
    000300 valuation latest 有效 + series >100；fund 110011 nav 250；cffex/basis 34；macro 250；MVI 未发布=预期）。
  - 复跑方式：`bash /tmp/bp-mcp-it/run-it.sh`（服务器）。

### A2 ✅ 完成（2026-12-27 23:45）
- `scripts/backfill_te_benchmarks.py` 新增 + 单测 `bp_api/tests/test_backfill_te_benchmarks.py`（6 passed）。
  服务器执行：`/tmp/te_backfill.log` → 34 codes ok（+此前 22 = 56 个中证系基准代码，27,951 行 csindex_perf bfq）；
  60 codes 空（980xxx/987xxx/970xxx 等深交所/国证/恒生/海外代码）→ 之后 168 个剩余代码经核查全部非中证系（980/987/970/CN/HS*/SP*/NDX/TPX/SGESHAU/FI*/TPX 等），
  已于 980092 遇 WAF 403 后终止（已提交进度保留）。**结论：csindex_perf 可覆盖的中证基准已全部补齐。**
- `ddl/103_missing_etf_master.sql`：补 14 只 ETF 到 `bp_fund_master`（13 来自 bp_etf_master，589910='科创半导体ETF易方达' 来自东财/新浪公开行情名）；已应用。
  重跑 `seed_fund_aliases.py --apply`：tracked=1391 aliases=1391 unmatched=0 inserted=14。
- 用 `sync_fund_history --codes <10只缺returns基金> --start 2025-01-01 --end 2026-12-25 --apply` 补净值和 fund_return 观测（这些为 2026-12 新上市 ETF，仅 8–9 个净值点）。
- 重跑 `sync_tracking_error.py --apply --as-of 2026-12-27`（te_sync6/te_sync7）。
- **最终 `ads.fund_tracking_latest`**：ok 543（+108，中位 TE 0.8647%，max 11.32%，>20% 0 只）/ insufficient_aligned_obs 451（含 10 只 2026-12 新 ETF 样本 <60）/ missing_benchmark_series 397（128 个非中证基准代码：HSI/HSTECH/HSI 系列、NDX/SPX/SP 系、HSBIO、SGESHAU、TPX、FI*、INESC、CZC/DCEDCESMFI、399xxx 深证、970xxx、980xxx、987xxx、CN50xx 等；无免费同口径 csindex 源，fail-closed 记录）/ missing_fund_returns 0。

### A3 ✅ 完成（2026-12-27 00:15）
- 精确核查：SH/SZ 稀疏 213 只全部是 listed_at=NULL 的 2026 新股（bfq/hfq 上市日一致，非缺口）；BJ 359 只 0 行；
  SH/SZ hfq 缺口 14 只（000001/000002/000006 hfq 自 2025-01-02；000669/000713/000717/000856 自 2023-05-17；000718/000868 自 2026-01-05；000863/000869/000878/000885/000890 自 2020-11-06）+ 689009(CDR) 仅 qt bfq 30 行。
- 发现：EM push2his 经 relay 超时不可用；腾讯 fqkline 对 bj 代码只返回 1 天；**新浪 getKLineData 支持 bj 前缀 + hfq.js 因子文件存在**。
- `scripts/backfill_bj_stocks.py`（新）：新浪日K(bfq) + 新浪 hfq 因子 → hfq = bfq×factor（与 bp_etl sina a_stock 同口径），source='sina_kline'，
  `market_prefix()` 支持 sh/sz/bj；`--adjusts`/`--skip-existing`/`--start/--end/--workers`；断点续跑；dry-run 默认。
  执行结果：BJ 全局回填 358 ok / 2 empty（920717 瑞星股份 0 行、920599/920097 仅 5/12 行，新浪仅有片段）/ 0 error；
  294,199 bfq + 294,199 hfq 行，覆盖 359/358 BJ 代码，2020-01-02..2026-12-25。
  14 只 SH/SZ hfq 缺口：`--adjusts hfq --skip-existing --apply` 补 21,968 行（000001 升至 1693 行；边界 2024-12-31→2025-01-02 hfq 收益与 bfq 完全一致）。
  689009：补 bfq 1496 行（新浪 hfq 因子缺失，hfq 仍缺，审计说明）。
- 新 cron `deploy/cron.d/bp-bj-stocks`（工作日 16:40，近 45 天窗口增量）。
- 备注：BJ 未进每日 bp_etl a_stock（tencent_qt 不含 BJ），由该 cron 维持日更；待 A7 校核覆盖率与质量表。

### A6 ✅ 完成（代码+落库+发布，2026-12-27 23:30）
- 新模块 `bp_api/quant/mvi_daily_v2.py`（METHOD_VERSION='mvi_daily_v2'；v1 保留供研究）：
  估值分 = 4 宽基 csindex_perf **PE TTM** 756 日滚动分位均值（0 便宜/100 昂贵；2011-06 起 15 年历史）；
  风险分 = **250 日乖离率分位 + 120 日涨幅分位等权**（0 冷清/100 过热；实证 vol/VaR/回撤方向相反故弃用，见模块 docstring）；
  机会 MVI = 0.70*(100-估值分)+0.30*(100-风险分)；交易日轴 = 000985 csindex_perf 有收盘的 2004+ 交易日（突破日历仅 2019+ 限制）。
- 门禁用 KPI 阈值（硬编码）：block-mean val ≤ -0.25 / risk ≤ -0.15 / risk_mdd ≥ +0.20 / mvi ≥ +0.35；mvi ICIR ≥ 0.70 且 t 检验 p < 0.01；
  val/risk ICIR 方向；块符号一致性 ≥ 0.75；bootstrap 500；early/recent 稳定性；覆盖率 ≥ 0.80。
- 真库结果（as_of 2026-12-25）：n=3016，13 块（2014–2026）；val -0.419 / risk -0.487 / risk_mdd +0.306 / mvi +0.464；
  val_icir -0.864 / risk_icir -1.618 / mvi_icir 1.033；t=3.725，p=0.0029；符号一致性 0.769；**passed=True**。
  最新 2026-12-25：valuation_score 51.90，risk_score 1.79，mvi 63.13（机会偏高）。
- `ddl/104_mvi_v2_published.sql` 已应用：bp_mvi_published 严格视图（security_invoker=true，v2 阈值 + lookahead_free + pit_basis='vendor_backfilled_history' + 稳定性校验）。
- `scripts/compute_mvi_daily.py` 切到 v2；`persist_research_v2` 达标自动写 bp_mvi_publication(status='approved', approved_by='auto_gate:mvi_daily_v2', evidence_hash=…)。
  已 `--apply --as-of 2026-12-25`：bp_mvi_daily 3268 行（2013-07-18..2026-12-25）；bp_mvi_published 3268 行可读。
- 测试：`bp_api/tests/test_mvi_daily_v2.py` 8 passed（阈值冻结、达标/失效门禁、无未来函数、方向、HAC 等）；全量 pytest 1364 passed/49 skipped。
- 新 cron `deploy/cron.d/bp-mvi-daily`（工作日 23:45 与 09:25）。
- 待办（C1 页面）：`/index-valuation` 渲染 MVI 面板（当前分数/解释/IC 表，读 published-mvi）。MCP `get_market_mvi` 已可读（direction_note 与 v2 机会方向一致）。

### A4 ⏳ 进行中（crypto OI/IC producer 已写，待 binance_duo 同步完成后跑）
- `bp_ingest/crypto_oi_ic.py` + `bp_api/tests/test_crypto_oi_ic.py`（6 passed）；已在服务器。
  BTC/ETH 来自 bp_binance_day（oi_units/oi_usdt/top_accounts/top_positions/global_accounts + funding_history 日均可回退 funding_rate）；
  BINANCE_TOTAL 来自 snapshot_5m（UTC 日每合约 22:00 UTC 后最后一条 oi_notional 求和，oi_contracts=NULL，coverage 披露）；
  因子 IC：top_account_ratio / top_position_ratio / oi_change_1d / funding_rate × 3/7/14/30D，非重叠步长=h，窗口 730 日，
  rank/pearson IC、半年度分块 ICIR、t/p、sample_n、label_matured_at，is_published 不自动置 TRUE（ON CONFLICT 不更新）。
- 发现并修复：binance_duo 归档 metrics 在 297+ 天因 top-trader 列整体空白（2022-03 等）或末条缺字段导致整日 OI/global 全 NULL →
  改 `parse_metrics_archive` 为逐字段组取最后非空观测（complete 判定不变，仍严格 288/23:55/五字段）；tests 已更新（test_binance_duo/test_binance_persistence）。
- 运行中：sync_binance_duo 已用新解析器重启（cache 复用），进度见 `/tmp/binance_duo_sync2.log`（BTC 到 2023-11+，预计 ~40-50 分钟完成 BTC+ETH）。
- 另：`bp_crypto_funding_history` 已把 BTCUSDT/ETHUSDT 资金费率回补至 2021-11-30（各 5,559 行，经 FAPI relay）。
  新 cron `deploy/cron.d/bp-crypto-oi-ic`（每日 10:00）与 `deploy/cron.d/bp-binance-duo`（每日 09:00，--recent）。
- 下一步：等 sync 完成 → `python -m bp_ingest.crypto_oi_ic` dry-run → `--apply` → 核对 bp_crypto_oi_daily / bp_crypto_factor_ic_daily 行数/最新日期/抽样；
  安装新 cron；更新审计。

### A5 ⏳ 进行中最（依赖 binance_duo 同步）
- `bp_binance_day` 当前空（sync 进行中）；policy binance_duo/binance_vision 已在 ddl/102 种（allow_web=true, allow_mcp=false, reviewed）。
- 待 sync 完成后：验证 bp_binance_day 行数/complete 比例/最新日期；`web/lib/duo-history.ts` DuoBoard 可读；安装 cron bp-binance-duo。

### A4 ⏳ 待办：Crypto OI / Factor IC producer（全仓无写入方）
- `bp_crypto_oi_daily`（BINANCE_TOTAL 全市场 OI 名义 + top_account_ratio/top_position_ratio/funding_rate_avg/close_price）
  与 `bp_crypto_factor_ic_daily`（3D/7D/14D/30D 因果 Rank IC/Pearson IC/ICIR/t/p/sample_n，标签成熟才纳入，不重叠幻觉）。
- 沿用 `bp_crypto_top_ratio_history`（禁止截断）；cron + 写 freshness；`/api/bff/crypto/ic` 可读；`bp_crypto_ic_published` 仍只经审批（不自动公开）。
- 注意内存：不要对压缩 hypertable 做无界高基数 GROUP BY（曾两次 OOM）。

### A5 ⏳ 待办：binance_duo
- 运行 `scripts/sync_binance_duo.py --apply`（经 relay）+ cron；policy 已在 ddl/102 种（binance_duo/binance_vision allow_web=true, reviewed）。
- 验证 `web/lib/duo-history.ts` / DuoBoard 有数据（bp_binance_day complete=true）。

### A6 ⏳ 待办：日频 MVI 重做（mvi_daily_v2，达标自动公开）
- `bp_api/quant/mvi_daily.py`、`scripts/compute_mvi_daily.py`；目标（docs/design/refactor-outlook-and-targets.md）：
  估值分 IC_val ≤ -0.25、风险分 IC_risk ≤ -0.15（未来最大回撤 ≥ +0.20）、总分 IC_mvi ≤ -0.35 且 |ICIR| ≥ 0.70 p<0.01。
- purged folds 按标签成熟年块、样本外冻结参数、阈值写死代码+测试；门禁通过 → 写 `bp_mvi_daily` + `bp_mvi_published`；
  不通过只写研究表。cron；`/index-valuation` 渲染 MVI 面板（C1）。

### A7 ✅ 基本完成（2026-12-28 01:10；剩 A4/A5 完成后补审计 §8.7）
- `ddl/105_governance_p3.sql` 已应用：schema_migrations（56 行含 106/107/108）；4 视图 security_invoker（全库 0 缺失）；
  bp_fund_nav_conflict 删除指向超表外键（54 chunk 继承约束随父约束删除，保留 fund_code FK）；crypto funding/top_ratio 补 contract FK；
  stock/etf 超表 columnstore 不支持 ADD FK（已核实 0 孤儿，记录）；23 表补 COMMENT。
- `scripts/backfill_db_comments.py` + `ddl/106_column_comments.sql`：709 列注释补齐（列无注释 709→0）。
- `ddl/108_quality_issue_governance.sql` + `bp_etl/health.py` ON CONFLICT DO NOTHING + `scripts/resolve_quality_issues.py`：
  resolved_by/note 列、open 去重 6647、部分唯一索引、自动解决 → open 7,977→113。
- `ddl/107_drop_backup_tables.sql` 已应用：11 张 bak 表 DROP（qfq CSV 保留 /root/qfq_backup_20261227/）。
- `mvi_daily.py` / `repositories_valuation.py` 日历查询补 market='CN'。
- 新 cron 文件（本地 deploy/cron.d，待统一安装）：bp-mvi-daily, bp-bj-stocks, bp-binance-duo, bp-crypto-oi-ic, bp-quality-resolve。
- 二次审计已写入 `docs/audit/2026-12-27-data-layer-audit.md` §8（§8.1–8.6 完整；§8.7 A4/A5 待补）。
- 全量 pytest：1364 passed / 49 skipped。不变量：未来行 0、周末(除补班债市/pingan周频) 0、stock/etf/clean/cffex OHLC 0 违规、
  freshness 10 项全 ok、backlog 0、TE ok 543、BJ 358 只补齐、MVI published 3268 行。
- 数据层仍待完成：A4/A5（binance_duo 后台同步中，约 01:40 完成）→ crypto OI/IC 生产器运行 → 审计 §8.7 → 安装新 cron → 才能进 Phase B。


## 5. Phase B ✅ 完成（2026-12-27 23:40 – 00:05）

- 产出 `docs/design/html-variants/`：`index.html` 选型页 + 三套自包含变体 `v1-quiet-sky.html` / `v2-ledger.html` / `v3-desk.html`（共享 `body.html`+`base.css`+`app.js`，`build.py` 生成；`shots/` 截图 8 张）。
  代表页：设计系统 tokens/组件/图表调色/动效 + `/index-valuation` 估值带/行业热力/红利/矩阵/MVI/列表 + `/dashboard` 篮子卡片/ToC。
- 自选 **V1 · Quiet Sky**（用户已选「现有设计系统精炼升级」方向：白底 + sky 蓝 + 深色；Vercel/OpenAI 留白/字体/克制动效；首页不动），固化 `docs/design/2026-12-27-design-system-final.md`。
- **修正紫色偏差**：`web/lib/chart-theme.ts` 从 HEAD 恢复 sky 调色板（up #16A34A / down #DC2626，palette sky 为首色，rdBu 蓝白红，scaleColor 绿→琥珀→红成立）；
  删除 `web/app/dashboard/DashboardModeGate.tsx` 的 `DASHBOARD_LAB_CSS` / `.dash-lab` 紫色覆盖；`web/app/layout.tsx` 选区色回 sky。
- 组件规范（待逐页落地）：Segmented / Panel / MetricCard / DataFreshnessBadge / ToC（DashboardToc 唯一实现）；全站卡片扁平 rounded-xl 无阴影。

## 5b. Phase C 差距调查（8 个并行只读子代理，2026-12-27 23:47–23:55）

- 完整报告：`docs/audit/2026-12-27-web-gap-survey.md`（C1–C9 已实现 + 差距[blocker/high/medium/low] + 文件:行证据）。
- 关键 blocker/high（修复顺序）：
  - C1：MVI 面板未渲染（ValuationHomeV2 解构丢了 mvi；需接 v2 当前分数/解释/IC 表 + 未发布研究态）；详情页无 URL 状态同步；列表仍显示「行情滞后/无行情」；冗余「数据截至…」；chart-theme（已修）。
  - C2：`/api/bff/settings` 缺失（已加）；BuilderClient riskFreePct 默认 0（已改 1.50 + settings 读取）；篮子列表 top5 截断导致「其他」缺失（已加 other_weight/weight_count/weight_total + 名称解析 + preview 读取）；trust gate 使旧 latest_result 全失效（需 seed 脚本补 provenance + 部署后 recompute 回填）；四象限下拉示例在前（已改我的→其他→示例）；四象限 ToC+卡片流未重构（中）；1Y/YTD 用缩略 nav（已改优先后端值）；band 两位小数（已改）。
  - C3：DuoBoard 未读 bp_crypto_oi_daily / bp_crypto_factor_ic_daily（无 BINANCE_TOTAL 总 OI；IC 由 bp_binance_day 现算）；公开 IC 边界：`/api/bff/crypto/ic` 读研究表（已改读 bp_crypto_ic_published 视图，并在 schema 增加 pgView）；首页 pulse 泄漏研究表（已改视图）；crypto-futures 死代码、CryptoClient 仍承载相关性、text-up/down 用于相关符号、ic history 排序 bug（已修后 1200 行）。
  - C4：backend+前端契约缺 rebate_mode / rebate_rate / coupon_day_count / discount_day_count（blocker）；2027 日历 UI、BUS252 计数、观察日 vs 支付日、事件列表缺失；PDE 未实现（注明 v1）；OTC 页直连 /api/otc/*（未走 BFF）。
  - C5：加密篇 IC/ICIR 口径与真实实现不一致（重叠窗口 1/3/7/14/30D、季度+年度块）；分位公式缺 midrank + 120 样本门槛；KaTeX 未用（MathML）；旧 MDX 未删；MVI v2 0.70/0.30 未提；设计细节。
  - C6：`/assets`、`/data-health`、`/data-dictionary` 三页不存在（blocker，sitemap 404）；admin/assets 标题/冗余文案/挂载即拉取；nav/site-routes/robots 不一致；queries-ops 缺 lineage/gaps；Next `/api/v1/market/data-freshness` 响应字段缺失；API.md 未记录公开端点。
  - C7/C8：死文件（HomeExperiment、valuation-charts、crypto-futures 组件、MDX 管线、HomeCryptoSection、ConstituentsTab/FundsTab/MetricsTab）；/mcp 工具列表只列 7/14；非法参数无字段错误；/crypto-futures 与 /otc-pricing 用 307 redirect 而非 308；首页 MCP 文案缺 Bearer；设计漂移。
  - C9：Next 网关下 4 个已文档化 /api/v1 端点 404（market/last、market/history、market/fx、fund/nav）→ 已加 Next 转发路由 + NEXT_V1_PATHS；/api/bff/home 匿名读研究表 → 已改视图；/api/revalidate/* 被同源守卫生产 403 → 已豁免两个内部回调 + 常量时间比较；OAuth 限流信左端 XFF；登录 TOTP 错误不计次/Redis 失效 fail-open；/cffex source_policy 缺 reviewed_at 且 fail-open；bp_macro_series 旧表绕过 policy；FastAPI docs/CORS；v1 500 泄漏 err.message；OAuth DCR 无上限；BFF 限流档位死代码；cookie 签名异常 500；缺 curl 渗透清单。
- 已开始的 Phase C 修复（04:xx 前）：chart-theme/layout/dashboard 紫色回退；crypto IC 视图化（queries-market + queries-ops + schema pgView）；revalidate 豁免与常量时间；v1 四端点 Next 转发（`web/lib/bff/v1-proxy.ts` + 4 route + NEXT_V1_PATHS + test）；`/api/bff/settings` + BuilderClient rf 1.50；DashboardClient band 两位小数 + 三段组合分组；baskets.py 列表 other_weight/weight_count/weight_total/name 解析；portfolio-preview 显式 other_weight 与后端 1Y/YTD。


## 5c. Phase C 第二轮进度（2026-12-28 00:00–00:20）

> 每步已执行：tsc --noEmit + vitest（36 files / 434 tests pass）+ 相关 pytest（OTC 70 passed、basket 42+1、valuation 18+6 skipped）；红蓝 review 待各块完成后由独立子代理复核（见下）。
- **R1 C1**：MVI 面板接线（`mvi-panel.tsx`：当前分数/regime、估值分/风险分条、0.70/0.30 公式、IC 表 4 行、稳定性/PIT 披露、未发布研究态；`MviInfo.validation` 扩展 v2 证据 + zod 白名单透传 + `published-mvi.ts` detail 透传）；details URL 状态同步（metric/window/mode/sigma 初值 + replaceState）；去「行情滞后/无行情/数据截至/估值自」；红利相对图「左上」；Band 参考线改 chart-theme（均值 palette[2]、中位数 palette[5]、估值 palette[0]、收盘 subtext）；DetailStats 调色走 chart-theme；列表/快照过滤 `status='active'`（退役指数不出现在列表）；详情头部删均值/中位；测试：valuation-snapshot 13、site-routes 5、valuation-chart-model 29 通过。
- **R2 C2**：`/api/bff/settings`（匿名，默认 rf 1.5%/band 0.05）；BuilderClient rf 默认 1.50% + 读取 settings；Dashboard band 两位小数；组合分组「我的→其他→示例」（下拉 + 运行中视图）；篮子列表 `other_weight/weight_count/weight_total/name` + `portfolio-preview` 显式读取 + `weightCount`；环形图/列表分类色 `--chart-1..5`（globals.css 新增，与 chart-theme palette 一致）；去 `rounded-2xl`/`shadow-sm`（basket 相关 5 文件）；删死 `CenteredPageContainer`；BFF basket 校验上限对齐 FastAPI（80/500/64）；Dashboard 四象限新增「组合列表」卡片区（`PortfolioCards.tsx`，/api/bff/dashboard/summary 指标 + sparkline，我的在前示例置尾，点击切 ?id=）；`recompute_all_baskets.py` 待部署后执行回填 provenance。
- **R3 C3**：`lib/crypto-oi-ic.ts`（读 `bp_crypto_oi_daily` 3 年 + `bp_crypto_ic_published` 最新 as-of）；`/crypto` DuoBoard 新「全市场持仓 OI 与大户多空比」区块（BINANCE_TOTAL + BTC/ETH 指标卡、OI 名义走势图、最新快照表、覆盖披露）与「因子前瞻 IC/ICIR」改为**只读已发布视图**（空则研究态，不再由 bp_binance_day 现算 IC）；`duo-history.ts` 移除 in-process 因子计算；`/api/bff/crypto/ic` 精简为 IC 契约（`queryCryptoIc`）；删除 crypto-futures 死组件/lib；`/crypto-futures`、`/otc-pricing` 改 next.config 308；`CryptoClient.tsx` 重命名 `CorrelationBoard.tsx`；相关符号着色不再用 up/down；crypto loading 骨架重写。
- **R4 C4**：后端已具备双时钟/rebate_mode（既有 + 70 tests 通过）；补齐：`get_calendar` 返回 `note`；事件加 `payment_date`（T+1 下一交易日）、到期 `expired` 事件、`ko_observation_payments`（观察日→支付日计划）、meta 加 `coupon_day_count/discount_day_count/calendar_confidence/rebate_mode`；`/api/otc/observation-dates` 返回每观察日 `trading_days`（BUS252）与 `bus252.trading_days_total`；前端 `OtcPriceInput` 补字段；表单双时钟选择（票息 ACT365 / 折现 BUS252）+ barrier 返还方式（固定/年化累计 + rebate_rate）；loadDealIntoForm 还原；观察日 chips 显示 T+n；结果页新增事件表（观察日/支付日）、观察-支付计划表、口径 meta 行；MiniTradingCalendar 透传 note（选中详情显示备注）；新 pytest `test_events_have_payment_dates_and_expiry_event` 通过。
- **R5 C5**：估值分位公式改 midrank（公式 + 文案 + `positiveEmpiricalPercentile` 实现与测试）；补 MVI v2 0.70/0.30 说明；加密篇 IC/ICIR 改为非重叠 3/7/14/30D + 半年度分块 + 已发布视图边界；r_f 改 1.50% 平台默认；风险平价四象限说明 + 象限色；`useDemoPalette` 改走 chart-theme；ChartFrame 去掉不支持 props；CFFEX 展期成本符号色；DemoFrame/NoteCard 去 rounded-2xl/渐变；容器 max-w-6xl；删失效径向渐变；loading 骨架对齐左目录；删除旧 MDX 管线（mdx.tsx/docs-toc.tsx/rehype-wrap-tables/content/）+ katex CSS import + 死文件（HomeExperiment/home-experiment*/HomeCryptoSection/valuation-charts/ConstituentsTab/FundsTab/MetricsTab）。
- **R6 C6（部分）**：/assets（PublicAssetsPanel 懒加载 + 分页 + 空态）、/data-health（Suspense+connection；freshness/指数行情健康/数据集进度/backlog/源健康/未解决问题/每日审计）、/data-dictionary（counts/domains/lineage）；nav-links 加三页、site-routes 加三页、robots allow 更新；admin/assets 标题「资产池」+ 删冗余描述 + 懒加载（仅数据源清单在挂载时拉取，搜索/筛选/点击后才拉投资品）；queries-ops 增 dataset_state/backlog/lineage（schema 增 bpDatasetLineage）；Next `/api/v1/market/data-freshness` 改为转发 FastAPI 同端点（对齐契约）；docs/API.md 更新网关说明、匿名端点、4.11–4.14 新端点；site-routes.test.ts 新增。


## 5d. Phase C 第三轮进度（2026-12-28 00:20–00:30）

- **R7 C7/C8**：`/mcp` 页与 `McpPortalClient` 工具清单补全 14 个工具（新增 get_market_mvi / get_index_levels / search_etfs / get_etf_quotes / get_cffex_futures / get_cffex_basis / get_macro_rates），元数据/header 文案覆盖股指期货与宏观利率；`validateMcpArguments` 返回字段级错误（`issues[{path,message,code}]`，server 经 `error.data.issues` 透传，新单测）；首页 MCP 区块文案补 Bearer/2 并发/quota（4 列），卡片改 rounded-xl；/mcp 页去 teal/cyan 渐变与 shadow-sm 漂移。
- **R8 C9**：`authorization.ts` allowRate 改最右 XFF/x-real-ip 并 fail-closed；`cffex-data.ts` 政策改 default-deny + reviewed_at 必填；`v1-handler.ts` 500 不再泄漏 err.message；`proxy.ts` / `guard.ts` cookie 验签异常 → 干净 403；FastAPI docs/redoc/openapi 纳入 internal_guard（配置密钥时需内部头）；CORS 收窄（仅显式 BP_CORS_ORIGINS，移除 `*`+credentials）；`auth.py` 错误 TOTP 计入失败计数 + Redis 不可用进程内兜底（新测试）；`/api/v1/market/bond-yield` 加 `bp_source_policy(dataset='macro_rates', allow_mcp, reviewed_at)` 门禁；新增 `web/lib/api-v1-contract.test.ts`（16 个文档化 v1 端点全部可路由 + 未登记 404）；新增 `docs/audit/curl-pentest-checklist.md`（28 项生产渗透清单）。
- **表治理补充**：`ddl/109_dataset_lineage_seed.sql` 已在 bp_next 应用（18 条血缘行；schema_migrations 109）。
- **cron 安装**：5 个新 cron 已上传 `/opt/balanced-portfolio/deploy/cron.d/` 并安装到 `/etc/cron.d/`（bp-mvi-daily / bp-bj-stocks / bp-binance-duo / bp-crypto-oi-ic / bp-quality-resolve，644 root:root）。
- **R0 发现并修复真实 bug**：`sync_binance_duo --apply` 全量回补完成后 BTC 写库失败 —— `terminating connection due to idle-session timeout`（连接在抓取前打开，空闲 >30 分钟被服务端断开）；`bp_ingest/binance_duo.py` 改为启动时仅校验连接（probe 后立即关闭）+ 每个标的写入时新建连接、写完即关；tests 20 passed；已上传服务器。**当前运行中进程为旧代码（ETH 预计 ~01:05 完成且写入同样会失败）→ 完成后用新代码 `--offline --apply` 从缓存重放写入 BTC+ETH**（响应缓存位于 `/opt/balanced-portfolio/var/binance_duo_cache`）。之后跑 `crypto_oi_ic --apply` → 审计 §8.7。
- 全量回归（00:22）：pytest 1368 passed / 49 skipped；web vitest 451 passed / 12 skipped；`npm run build` 成功；redirects manifest 含 `/crypto-futures`、`/otc-pricing` 308。
- 红蓝对抗 review workflow（wf_f0d13f7f-af7，5 finder → 5 verifier）运行中，结果待合并。

## 6. 下一步（下一轮开始从这里继续）
1. 等待/检查 `/tmp/binance_duo_sync2.log` 与 `bp_binance_day`；完成后 `python -m bp_ingest.crypto_oi_ic --apply`（服务器 venv），
   验证 bp_crypto_oi_daily / bp_crypto_factor_ic_daily（行数/日期/抽样/最新），补审计 §8.7，更新台账。
2. 安装新 cron 文件到 `/etc/cron.d/`（见 deploy/cron.d 新增 5 个），验证格式。
3. 进入 Phase B：设计系统精炼升级（读 docs/design-system.md、product-prototype、index-valuation/Dashboard 现有实现），
   产出 2–3 套 HTML 变体（docs/design/html-variants/），自选/记录，固化 docs/design/2026-12-27-design-system-final.md。
4. 然后 Phase C1–C9 → D 一次性部署。

## 3. Phase B–D 待办（摘要，详见计划文件）

- **B 设计系统**：精炼 token/字体/组件/图表/动效；2–3 套 HTML 变体（代表页 /index-valuation 估值带+矩阵+热力；/dashboard 篮子卡片+TOC；首页保持蓝白）；
  自选最优 → 固化 `docs/design/2026-12-27-design-system-final.md`，重建统一 `web/components/ui/*`。
- **C1 指数估值** `/index-valuation` + `[code]`：MVI 面板、双轴估值×收盘、均值/中位线、3 年连续热力、红利 vs PE/PB×ROE、
  ROE×PB 矩阵、PB 分位×股息率散点、详情页编制方法/PDF、URL 状态同步、直方图叠加、跟踪基金、去掉冗余文案/「行情滞后」。
- **C2 风险平价 /dashboard + /builder**：四象限重构（左 ToC + 卡片 + 我的在前示例置尾）；篮子卡片前 5 权重饼图+净值+指标；
  新建篮子去「待拉取」/hfq 标识、6 算法、rf 1.50%、band 5.00%、修 `/api/bff/settings` 404、BuilderClient riskFreePct 默认。
- **C3 /crypto**：DuoBoard OI/大户比/IC-ICIR 面板、价格-OI-多空比联动、卷动相关性与 DXY、删旧 CryptoClient。
- **C4 /otc-derivatives-pricing**：对照 autocallables-pricing-master 核对雪球/凤凰/气囊/障碍；rebate_mode、双 day-count、2027 日历+BUS252；重做表单/结果/希腊值/事件。
- **C5 /methodology**：5 篇文章 + 左目录 + 图表/公式；删旧 mdx。
- **C6 /assets /data-health /data-dictionary**：懒加载；接 queries-ops 已有查询；更新 nav-links/site-routes/sitemap。
- **C7 /mcp**：说明/GitHub 登录/配额/三客户端配置/工具列表（文案已修 Bearer）。
- **C8 首页**：保持蓝白布局；清理死文件（HomeExperiment、valuation-charts、旧 CryptoFutures、旧 MDX）。
- **C9 安全**：proxy 网关/内部头/Cookie/限流/SQL 注入审计/直连 8000 探查/curl 渗透回归清单。
- **D 一次性部署**：pytest + typecheck + npm test + build 全绿；备份现网代码树；上传 bp_api/bp_etl/bp_ingest/scripts/web/deploy；
  `npm ci --legacy-peer-deps && npm run build`；`pm2 restart`；冒烟 + Playwright 10 路由（控制台 0 error、5xx=0、/valuation→308）；回退脚本就绪。

## 4. 本轮会话环境备忘

- 本地路径 `C:\Users\Xingyu Liu\Desktop\Balanced Portfolio`；web 在 `web/`（node_modules 已装）。
- 服务器 motty session `w1:2`；临时验证目录 `/tmp/bp-mcp-it`（含 run-it.sh / smoke.tmp.test.ts / node_modules 含 pg+zod）；
  `/tmp/te_bench_codes.txt`（184 codes）、`/tmp/backfill_te_benchmarks.py`（旧 /tmp 版，已被 repo 版替代）、`/tmp/te_probe*.py`。
- 生产 `.env` 在 `/opt/balanced-portfolio/.env`（含 PG*、BP_*；加载：`set -a && . ./.env && set +a`）。
- 本机 LSP 已修复：typescript-lsp 插件 + typescript-language-server、pyright-lsp 重装（cache 补 plugin.json）+ pyright-langserver；
  新进程验证 TS/Python LSP 均可用；**当前长会话因启动早于安装存在 LSP 解析缓存，重启 Claude Code 后生效**。jq 已装（npm bin）。
- 近期 pytest 基线：1344 passed / 49 skipped（qfc 删除后）。

## 5e. Phase C 红蓝对抗第二轮（wf_f0d13f7f-af7，5 finder → 5 verifier；46 findings 全部 confirmed → 全部修复）

**审查范围**：5 个独立区域（tests-build 13、pages&UI 8、web-security 6、backend-data 7、valuation&crypto 12），每条 finding 由独立 verifier 复现确认。
**修复后本地回归（2026-12-28 00:56）**：`pytest bp_api/tests -q` → **1377 passed, 49 skipped, 16 subtests**；`npx vitest run` → **490 passed, 12 skipped**（42 files + 2 skipped）；`npm run typecheck` 通过；`npm run build` 成功（EXIT=0，0 error）。

### tests-build / 契约（13）
- v1 `limit` 契约统一：`v1-handler.ts` 新增 `V1_MAX_ROWS=50000`、`parseV1Limit`（默认/上限 50000；越界 422 `invalid_limit`、非整数 422 `validation_error`）、`wantsV1Csv`、`parseV1ListParam`、`parseV1Adjust`（仅 bfq/hfq，qfq 拒绝）；market/daily、index/valuation、index/percentile、bond-yield、valuation/indices 全部改用并由单测覆盖。
- `market/daily`、`index/valuation`、`index/percentile` 补 `unknown_code` 404（按 bp_quote_clean.adjust / bp_index_master）；`index/percentile` 补 `calc_src` + `ORDER BY as_of_date DESC, calc_src` 确定性取行、`metrics/windows` 非法值 400、`>50 codes` 400 too_many_codes、CSV；`index/valuation` 补 `fields` 投影 + CSV；`valuation/indices` 校 window/limit/offset；`market/data-health` 补齐 dataset_state/backlog/source_health_7d/unresolved_issues/daily_audit。
- `v1-proxy.ts` 加 15s 超时（超时 504 `upstream_timeout`、连接失败 502）；新增 `handleProxiedV1`：4 个转发端点也先过 Next 统一 token 鉴权 + 60/min 限流 + 8 并发槽（`log:false` 避免与 FastAPI 日志重复），新增 `v1-proxy.test.ts`/`v1-handler.test.ts`。
- `FASTAPI_RULES` 补 `/api/admin/api-tokens`（GET/HEAD/POST）与 `/{id}`（DELETE），`proxy-routing.test.ts` 改断言（超管可经网关签发/列表/撤销 Token）。
- `queries-dashboard.ts` 篮子摘要改用 `lib/bff/basket-trust.ts`（`generated_by='server'`、`schema_version=1`、method/asset_hash 对应当前定义、nav/weights/指标有限性；`basket-trust.test.ts` 5 用例），不再暴露未信任 latest_result。
- `docs/API.md` 同步：scope 表补 4 个 valuation 端点；限频改 60/min + 8 并发（Next 统一桶 + FastAPI 复核）；§4.1–4.5/4.12–4.14 契约按 Next 实现改写（bond-yield 改为 ads.macro_history + 政策逐来源过滤 + 403 source_not_allowed + CSV）；错误码表补 source_not_allowed/index_not_supported/rate_limited；§4.4 注明 index/detail 当前仅 JSON。
- 契约测试 `api-v1-contract.test.ts` 改为解析 `docs/API.md` 表格 → 16 端点全部 Next-owned、route.ts 存在且仅导出 GET；`published-mvi.test.ts` 8 用例（缺视图/原型键/排序/验证失败/版本混杂/非有限值/overlay 白名单与数据源）；`test_public_api.py` 新增 `_fetch_bond_yield` 政策过滤/默认拒绝测试 + qfq 永久拒绝测试（同时前端 `parseV1Adjust` 拒绝 qfq）。

### pages & UI（8）
admin 资产懒加载失败不再无限重试（错误态+重试按钮+logicalSources 取数据源并集）；Builder rf 默认 1.50% 不再被 settings 回写覆盖（touched ref）；Dashboard 组合卡片摘要依赖 userId 登录后刷新；methodology 去 overflow-hidden 恢复 sticky ToC；DashboardToc MutationObserver 重新绑定；PublicAssetsPanel 市场选项补 CNI/CN；methodology/mcp 根节点由 `<main>` 改 `<div>`（消除嵌套 main landmark）。

### web security（6）
MCP 全 POST 入口加账户级 60/min 硬闸门（malformed/非法参数/未知工具也计数，回归测试 60 次后 429 且不查配额）；bond-yield 改 ads.macro_history + 政策来源白名单（前后端同改）；`published-mvi.ts` 改 `hasOwnProperty` 防原型键 RangeError；删除无人使用的 `/api/bff/crypto/analytics` 及 `queryCryptoAnalytics`（旧 bp_macro_series DXY 读取）；`queryHomePulse` 对 CFFEX 基差/Binance OI/已发布 IC 全部按 `bp_source_policy.allow_web + reviewed_at` 默认拒绝门控；OAuth DCR 加 `MAX_OAUTH_CLIENTS=2000` 上限 + 清理 30 天无活跃授权/刷新/待处理请求的闲置客户端（cleanupSoon 同步）。

### backend data（7）
- `auth.py` 登录失败计数改「先检查后校验」：bcrypt/TOTP 校验前即 429，成功后清 email/otp 计数；`cache.get_count`；新增 2 个回归测试（超限后有效 TOTP 不再进入 verify；超限后密码尝试不调 authenticate）。
- OTC 定价：新增 `_effective_maturity`（周末/长假到期 following 递延），`price_deal`/`_price_once`/`_maturity_settlement_pv`/`_phoenix_accrued_coupons_pv` 统一使用 eff_start/eff_maturity 并写回 spec 副本；`load_calendar_view` 缓冲 7→21 天覆盖春节/国庆长假；`_payment_date_iso` 无下一交易日返回 None（不再 T+0）；`/api/otc/observation-dates` 用 eff_start/eff_maturity 并返回 effective_*；前端 BUS252 展示有效起止。新增 3 个 OTC 回归测试（周末到期 KO/到期结算/expired 事件/支付日；春节长假/截断视图；观察日端点递延）。
- `recompute_all_baskets.py`：dry-run `allow_clean=False`（`load_price_panel` 新增开关，干跑绝不触发 ETL 懒清洗写 bp_quote_clean），每篮子后 rollback/commit，异常先 rollback 防事务中毒。
- CORS：`main.py` 新增 `_sanitize_cors_origins` 丢弃 `*`/非法来源并按净化后列表决定 credentials；新增单元测试。

### valuation & crypto（12）
DuoBoard OI 表资金费率 ×100 归一（`fundingRateToPct`）；OI 卡 24h 改显示 BTC/ETH OI 名义变化（原误用持仓比）；24h 变化改只对前一 UTC 日精确行（`oiDailyChange`，缺口返回 null 不跨日）；OI 序列加 `<= oiEnd` 上界；图表配色去撞色（`lib/crypto-series-colors.ts` + 10 用例：BTC 价格/指标、OI 三线、相关性 BTC overlay 均两两不同）；DXY 图全面改「事后位移对照」文案（DXY(t+N) 对 BTC(t)，TOC/标题/metadata/说明，仅历史事后对照非因果）；MVI 读取失败与未发布分离（`MviServerStatus`，`MviPanel` 显示「暂不可用」+ 客户端 `fetchMvi` 重试，不误报未通过检验）；`queryCryptoIc` 历史行上限按天数动态计算（32 行/as_of + 余量）并返回 `truncated`；CompareFundsDialog info_ratio 不再带 `%`；/crypto OI/IC 读取失败显示错误态而非空态/研究态；`queryHomePulse` IC 查询纳入 cryptoOiAllowed 门控；窗口切换失败回滚用 `metricRef.current` 保留最新 metric。

## 5f. Phase D 一次性部署与生产验收（2026-12-28 00:58 – 01:18 CST）

**R0 数据层收尾（A4/A5）**：`sync_binance_duo --offline --apply` 从缓存重放写入 **3704** 行（`bp_binance_day` BTC/ETH 各 1852 行，complete 1543，区间 2021-12-01→2026-12-26）；`bp_ingest.crypto_oi_ic --apply` 写入 `bp_crypto_oi_daily`（BTC 1852 / ETH 1852 / BINANCE_TOTAL 62）、`bp_crypto_factor_ic_daily` 5760 行 / 180 as_of 日（最新 2026-12-26，is_published=false），`bp_crypto_ic_published` 0 行（研究态），freshness `crypto_oi_ic=ok`；审计 📄 §8.7 已补录。**Phase A 数据层全部封版**。

**部署步骤（全部已执行并验证）**
- 备份：现网代码树 `/root/bp-backup-20261228.tar.gz`（23M，不含 node_modules/.next/var/logs）；nginx 备份 `/root/nginx-balanced-portfolio.bak-20261228`；生产库仍 `bp_next`（ddl/109 已于 16:24 应用，schema_migrations 有 109；备份表未动），删除 `/opt/balanced-portfolio/core.*`（5 个旧崩溃转储，释放 ~430M）。
- 替换代码树（`bp_api/bp_etl/bp_ingest/scripts/ddl/deploy/docs/sdk/web` + 根文件），旧 `web/node_modules` 暂存后 `npm ci --legacy-peer-deps`（rc=0），`npm run build` 成功（Next 16.4.6）；`pm2 restart` 五进程全部 online。
- 生产 **nginx 切到单一 `location /` → `bp_web`**（移除旧 `/api/session`、`/api/` 直通 `bp_api`）；`nginx -t` + reload 成功。
- 生产 `.env` 补 `BP_INTERNAL_SECRET`（随机 48 hex，不入库/不打印）并 `pm2 restart all --update-env`；`deploy/ecosystem.config.cjs` 显式透传 `BP_INTERNAL_SECRET`；`.env.example` 补说明。
- `recompute_all_baskets --apply`：3 个篮子全部 `generated_by=server schema_version=1`（basket 4 demo as_of=2026-12-25），failures=0；BFF `/api/bff/dashboard/summary` 已显示 demo 篮子指标与 top5 权重。
- 生产验收临时 token（`bp_live_*` / `bp_mcp_*`）由服务器脚本签发→验证→**已清理**（`bp_api_token`/`bp_mcp_call_log`/`bp_mcp_quota_daily`/`bp_github_user` 无残留）。

**生产验证暴露并当场修复的问题（hotfix 均已重新部署验证）**
1. **Drizzle 数组绑定缺陷（high）**：新增 v1 路由使用 `ANY(${arr}::text[])` 被 Drizzle sql 模板扁平化为 `ANY(($1,$2))`，导致 `index/valuation`、`index/percentile`、`bond-yield`、`market/daily`（unknown_code 查询）生产 500。修复：`v1-handler.ts:sqlTextArray()` 生成 `ARRAY[$1,$2,...]::text[]`（PgDialect 单测锁死）；重部署后全部 200/404/400/422 符合契约。
2. **生产 nginx 仍旧配置（high）**：`/api/*` 绕过 Next 直连 FastAPI（`/api/bff/*` 返回 FastAPI 404、BFF 同源/限流/签名未生效）。已按 `deploy/nginx.conf` 原则更新为全部流量经 Next（保留 Certbot SSL/80→443），reload 后 BFF 403 同源/签名、限流 429、v1 均正常。
3. **内部头守卫未启用（high）**：生产缺 `BP_INTERNAL_SECRET`，`/docs`、直连 `/api/portfolios` 均 200。已配置并重启：无头 `/docs` 403、直连 `/api/portfolios` 403、带内部头才 200；Next 服务端 fetch 全部经 `internalHeaders()` 正常。
4. **`/cffex` 404 链接与嵌套 `<main>`**：两处 `href="/methods"` 改为 `/methodology`；`CffexClient.tsx`、`admin/market-data/page.tsx` 内层 `<main>` 改 `<div>`。
5. **安全响应头缺失**：`next.config.mjs` 新增 `headers()`（CSP frame-ancestors/base-uri/form-action、X-Frame-Options SAMEORIGIN、nosniff、Referrer-Policy、Permissions-Policy），生产 `curl -I` 已确认。

**验收结果**
- 本地回归（01:13）：`pytest bp_api/tests -q` 1377 passed / 49 skipped；`npx vitest run` **492 passed / 12 skipped**；`npm run typecheck` 通过；`npm run build` EXIT=0。
- 生产 Playwright（01:12–01:17，`pw-e2e/check.mjs` + `darkcheck.mjs`）：**45/45**（15 路由 × desktop-light / desktop-dark / mobile-light）全部 200、console error 0、pageerror 0、4xx/5xx 0、无横向溢出、`<main>` 唯一；**12/12** 真实暗色（localStorage theme=dark，`html.dark` + 深色背景）通过；截图含首页/估值/组合/加密/OTC/方法论/资产/数据健康/数据字典桌面与移动端。
- 生产 curl 渗透 28/28 通过并记录于 `docs/audit/curl-pentest-checklist.md`；五进程 pm2 online，`/api/health` 200，FastAPI 仅监听 127.0.0.1:8000（公网 :8000 不可达）。

## 6. 下一步（唯一剩余：Phase E）
1. git 同步前清理：重写 `README.md`（现状/架构/命令/验收）、清理冗余 docs/死文件、核对 `.gitignore` 与未跟踪产物；确保无密钥入库。
2. `git add -A && git commit && git push`（用户已授权全部开发完成后同步）→ 最终报告；只有全部完成后才输出完成承诺。

## 6b. Phase E 完成（2026-12-28 01:22 CST）

- 重写 `README.md`（现状架构、模块路径、数据口径与治理、技术栈、本地开发/关键环境变量、部署运维、API/MCP、验证状态与免责声明）；删除死文件/旧管线（MDX、crypto-futures、旧 valuation 组件、HomeExperiment、旧 valuation tabs 等）；`.gitignore` 增补本地运行产物（`pytest-of-*/`、`var/`、`web/AGENTS.md`）并清理本地 pytest 目录。
- 密钥扫描：仅被忽略的 `.env` 含真实配置；仓库内所有 `bp_live_*` 均为文档占位示例；`.env.example` 仅模板。未暂存 `.env`/构建产物/依赖目录。
- git 同步：`git add -A`（442 files，+94655/−12506）→ commit `04f73e8`（含本台账后 follow-up 文档提交）→ **已推送到 `origin/main`**（`1299f65..04f73e8`）。
- 全站重构 Phase A–E 全部完成并通过红蓝对抗、生产 Playwright（45/45 + 暗色 12/12）与 curl 渗透（28/28）。
