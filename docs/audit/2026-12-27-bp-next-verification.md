# bp_next 对账与容量 / 回滚报告（2026-12-27）

> **后续**：已按 §6 于 2026-12-27 16:07–16:41 CST 完成冻结、尾差同步、终验与生产切换，见 [2026-12-27-bp-next-cutover.md](2026-12-27-bp-next-cutover.md)。

> 调查时点：北京时间 2026-12-27 15:43–16:00（UTC 07:43–08:00）。**只读验证**：未向旧库写入，未修改 `bp_next` 数据与迁移元数据。
> 目标库：广州主机 `bp_next`（与源库同实例，127.0.0.1:5432）；源库：`postgres`（生产在用）。

## 结论

- 对 78 张已复制表逐表做与 `copy_market_database.py` 相同的哈希校验：**73 张完全一致，5 张不一致，0 张出错**。所有大表（40.4M 股票、34.0M 基金净值、5.2M ETF、1.54M 指数、1.46M clean、2.46M 估值序列）完全一致。
- 5 张不一致均为**复制快照之后仍在被生产任务写入的在线表**（请求审计日志、资产状态、加密合约 / 分位 / 5m 快照），不是复制错误。
- `copy_market_database.py --verify-only` 全量校验仍会在 `bp_api_request_log` 处按设计中止（`错误：校验不一致：bp_api_request_log`），因此 `_bp_market_copy.migration_receipt.completed_at` 仍为空。
- 容量：`bp_next` 2,755 MB（旧库 24 GB）；7 张 Timescale 超表 249 个 chunk 全部压缩；`/` 剩余 8.9 GB（已用 85%）；内存 3.7 GB、可用约 0.2–0.4 GB、swap 已用约 3.2 GB。服务器余量很紧，重活只能在低峰串行执行。
- 回滚：旧库未动；切换只是配置指向（`PGDATABASE=postgres` → `bp_next`），回滚即改回并重启。

## 1. 执行方式

1. **脚本自带 `--verify-only`**（本机经公网 IP，只读）：
   `python scripts/copy_market_database.py --source postgres --target bp_next --verify-only`
   → rc=2，9.9 s，`错误：校验不一致：bp_api_request_log`（按字母序第 3 张表；脚本遇到首个不一致即中止）。
2. **逐表扫描**（服务器本地 127.0.0.1）：`/opt/bp-next-20261227/verify_scan.py`（与脚本同一 `compute_verification` SQL，逐表 OK/DIFF、不中止），日志 `/opt/bp-next-20261227/verify-scan.log`，耗时 843.3 s。
3. 说明：第一次从本机经公网 IP 扫描在 `bp_etf_quote_daily`（5.2M 行、单条 SQL 约 1 分钟）处收到 `server closed the connection unexpectedly`（公网长查询连接被断）；改在服务器本地执行后同一表 **OK**（5,211,324 = 5,211,324，61.9 s）。**长耗时哈希扫描应在服务器本地执行**。

## 2. 逐表结果

### 一致：73 张（关键大表）

| 表 | 行数（源 = 目标） |
|---|---:|
| bp_stock_quote_daily | 40,377,715 |
| bp_fund_nav_daily | 33,977,564 |
| bp_etf_quote_daily | 5,211,324 |
| bp_index_valuation_series | 2,458,267 |
| bp_index_quote_daily | 1,535,737 |
| bp_quote_clean | 1,459,101 |
| bp_index_constituent | 337,258 |
| bp_index_percentile | 298,062 |
| bp_backtest_benchmark | 191,048 |
| bp_backtest_nav | 95,524 |
| bp_crypto_top_ratio_history | 76,979 |
| bp_crypto_funding_history | 57,951 |
| bp_asset_coverage | 57,066 |
| bp_fund_performance | 41,508 |
| bp_etl_quality_issue | 37,946 |
| bp_index_tracker_fund | 34,590 |
| bp_cffex_contract_daily / premium | 33,388 / 33,373 |
| bp_fund_master | 28,169 |
| bp_index_valuation_daily | 15,153 |
| bp_backtest_rebalance | 11,980 |
| bp_crypto_price_daily | 10,788 |
| bp_index_config | 10,189 |
| bp_task | 9,007 |
| bp_stock_master | 8,038 |
| bp_trading_calendar | 3,650 |
| bp_index_master | 526 |
| bp_portfolio_asset / bp_portfolio | 543 / 22 |
| bp_user / bp_admin_user / bp_admin_settings / bp_api_token | 4 / 3 / 1 / 10 |

（其余一致表：`bp_etl_*`、`bp_fund_risk`、`bp_github_user`、`bp_index_alias`、`bp_index_fund_scale`、`bp_index_quote_extremes`、`bp_index_quote_health`、`bp_index_valuation_latest`、`bp_macro_series`、`bp_market_valuation_daily`、`bp_market_valuation_index`、`bp_mcp_call_log`、`bp_mcp_quota_daily`、`bp_mvi_daily`、`bp_otc_deal`、`bp_otc_deal_price_history`、`bp_portfolio_update_state`、`bp_user_favorite_index`、`bp_user_otc_deal_order`、`bp_user_portfolio_order` 等。）

### 不一致：5 张（均在复制后持续变化）

| 表 | 源行数 | 目标行数 | 源最新时间（UTC） | 目标最新时间（UTC） | 写入方 |
|---|---:|---:|---|---|---|
| bp_api_request_log | 123,670 | 123,148 | created_at 07:42:29 | created_at 05:12:13 | `/api/v1` 请求审计日志持续追加（核查时源已 123,747） |
| bp_crypto_futures_snapshot_5m | 258,995 | 258,665 | captured_at 07:45:00 | captured_at 05:00:00 | 加密 5m 快照任务 |
| bp_asset_data_status | 798 | 798 | updated_at 07:45:21 | updated_at 05:05:19 | 资产状态刷新 |
| bp_crypto_contract | 184 | 184 | updated_at 07:45:22 | updated_at 05:00:38 | 合约元数据 / 排名更新 |
| bp_crypto_futures_percentile | 5,004 | 5,004 | computed_at 07:45:22 | computed_at 05:00:38 | 分位重算 |

## 3. 差异原因

`--apply` 在 05:10–06:16 UTC 逐表完成（`_bp_market_copy.table_progress` 78/78 `complete`），随后生产仍在写旧库：`bp_api_request_log` 每有 `/api/v1` 请求即追加；加密 5m 快照 / 合约排名 / 分位按 15 分钟节奏更新；资产状态随刷新任务更新。属在线写入造成的快照差异，非复制或哈希错误。当前源库每天仍在正常写入（`bp_etl` 进程与 `/etc/cron.d/bp-*` 约 30 个任务存活）。

## 4. 容量与资源实测（约 16:00 CST）

| 项 | 值 |
|---|---|
| `bp_next` 大小 | 2,755 MB |
| 旧库 `postgres` 大小 | 24 GB |
| 7 张超表 | 249 个 chunk，全部已压缩（stock 96 / fund 52 / etf 35 / index 26 / clean 26 / cffex 11 / crypto 3） |
| `/` 磁盘 | 59G 总 / 50G 已用 / 8.9G 可用（85%） |
| 内存 | 3,729 MB 总，可用约 0.2–0.4 GB；swap 已用约 3.2 GB（8 GB） |
| load | 1.25（hash 扫描刚结束时） |
| 进程 | PM2：bp-api / bp-web / bp-worker / bp-beat / bp-etl 均 online；cron：约 30 个 bp-* 任务 |

## 5. 回滚方案

- 旧库 `postgres` 全程只读连接，无任何写入；`bp_next` 为独立库。
- 切换只是配置变更：`/opt/balanced-portfolio/.env` 的 `PGDATABASE=postgres` → `bp_next`（新 Web 上线时 `DATABASE_URL` / `BP_WEB_DATABASE_URL` 指向 `bp_next`），`pm2 restart ... --update-env`。
- 回滚 = 改回 `postgres` 并重启 PM2。切换窗口内停写则两库在切换时刻一致；若切换后已产生写入再回滚，需把这些写入补回旧库（因此窗口应尽量短，并在切换前冒烟）。

## 6. 建议的切换程序（待用户确认窗口）

1. 约定 15–30 分钟窗口；`pm2 stop bp-api bp-worker bp-beat bp-etl`，并临时禁用 `/etc/cron.d/bp-*`（bp-asset-coverage、bp-cffex、bp-clean-refresh、bp-cni-sge-quotes、bp-crypto-backfill、bp-crypto-extra、bp-crypto-futures、bp-crypto-spot、bp-data-audit、bp-data-health、bp-fund-history-backfill、bp-fund-nav、bp-hk-index-quotes、bp-index-coverage-watch、bp-index-quotes-free、bp-legacy-assets、bp-legacy-backfill、bp-market-valuation、bp-mvi、bp-portfolio-clean、bp-quote-gap-repair、bp-risk-free、bp-sp-index-quotes、bp-valuation、bp-watchdog、bp-yahoo-index-quotes）。
2. 尾差同步 5 张在线表：把 `_bp_market_copy.table_progress` 中这 5 张重置为 pending（`copied_rows=0, resume_at=NULL, sequences_done=false`）并清空目标表（小表 `TRUNCATE/DELETE`；`bp_crypto_futures_snapshot_5m` 清 hypertable 行/chunk）——`copy_small_table` 对非空目标会抛 `UnsafeTargetError`，必须先清空。
3. 服务器本地执行 `copy_market_database.py --source postgres --target bp_next --apply --verify`（应通过并写 `migration_receipt.completed_at`）；再用 `verify_scan.py` 复核 78/78 OK。
4. 改 `.env`：`PGDATABASE=bp_next`（新 Web 上线时补 `DATABASE_URL`）；`pm2 restart` 全部进程并恢复 cron；冒烟：`/api/health`、登录、组合结果、估值 / 加密 / CFFEX 页面、`/api/v1`。
5. 失败：改回 `PGDATABASE=postgres` 重启并恢复 cron；补回窗口内的新写入。

## 附：复现命令

```bash
# 1) 脚本自带 --verify-only（只读，首个不一致即停）
python scripts/copy_market_database.py --source postgres --target bp_next --verify-only

# 2) 逐表扫描（服务器本地）
/opt/balanced-portfolio/.venv/bin/python -u /opt/bp-next-20261227/verify_scan.py
```
