# bp_next 生产切换记录（2026-12-27）

> 用户授权「立刻切换，停机没问题」。全程北京时间 2026-12-27 16:07–16:41（UTC 08:07–08:41）。
> 前序对账见 [2026-12-27-bp-next-verification.md](2026-12-27-bp-next-verification.md)。

## 结果

- 生产 `bp-api` / `bp-web` / `bp-worker` / `bp-beat` / `bp-etl` 已切换到 `bp_next`（`.env` 的 `PGDATABASE=bp_next`；PM2 进程环境 `PGDATABASE=bp_next`），旧库 `postgres` 原样保留可回退。
- 78 张表尾差已同步并通过官方 `copy_market_database.py --apply --verify`：`迁移完成：78 张表`，`_bp_market_copy.migration_receipt.completed_at = 2026-12-27 08:36:12 UTC`。
- 冒烟通过：`/api/health` 200、首页 200、`/api/session` 200、`/api/portfolios/demo` 200、`/api/valuation/indices|000300` 200、`/api/crypto/correlation` 200、`/api/cffex/spot` 200、`/api/v1/market/data-freshness` 200、`https://xushilu.com/` 200、`https://xushilu.com/api/health` 200。
- 切换后连接与写入确认落在 `bp_next`：pg_stat_activity 127.0.0.1 连接均在 bp_next；`bp_api_request_log` 新行 `log_id=123863`（08:40:23 UTC）。

## 时间线

| 时间 (CST) | 动作 |
|---|---|
| 16:07:47 | **冻结写入**：`pm2 stop bp-api bp-web bp-worker bp-beat bp-etl`；`/etc/cron.d/bp-*` 共 34 个文件移到 `/root/bp-cron-disabled-20261227/`；确认无残留 python 进程与旧库连接 |
| 16:07:54–16:20:20 | 冻结态逐表哈希扫描（`verify_scan.py` → `verify-scan-frozen.log`，745.6 s）：**73 OK / 5 DIFF**（`bp_api_request_log` 123,765 vs 123,148；`bp_asset_data_status` 798=798；`bp_crypto_contract` 184=184；`bp_crypto_futures_percentile` 5,004=5,004；`bp_crypto_futures_snapshot_5m` 259,025 vs 258,665） |
| 16:20–16:21 | **尾差同步** `tail_sync.py`：对 6 张表 `DELETE` + 二进制 `COPY`（含 `bp_crypto_contract_daily` 以保 FK 顺序）——contract / contract_daily / percentile / asset_status / api_request_log 5 张 `hash_equal True`；snapshot 表首次 COPY 得 0 行（见坑 1），改用 `COPY (SELECT …) TO STDOUT` 重拷后 `hash_equal True`（259,025） |
| 16:23:34–16:36:12 | 官方 `copy_market_database.py --source postgres --target bp_next --apply --verify`：全表 skip（complete）→ `verify_all` 通过 → `mark_receipt_complete`；日志 `apply-verify.log`：`迁移完成：78 张表` |
| 16:37:0x | 备份 `.env` → `/root/bp-env-backup-20261227-pre-switch`；`sed` 将 `PGDATABASE=postgres` 改为 `PGDATABASE=bp_next`（diff 确认仅此一行变化） |
| 16:37:35 | 首次 `pm2 restart deploy/ecosystem.config.cjs --update-env`（**未生效**，见坑 2）→ 进程仍连旧库约 1–2 分钟，期间旧库 `bp_api_request_log` 多 2 行（08:38:01 UTC） |
| 16:38:22–16:38:27 | `pm2 delete all` + `pm2 start deploy/ecosystem.config.cjs`（当前 shell 已 source `.env`）；`pm2 jlist` 5 个进程 `PGDATABASE=bp_next`；`bp-api` 日志：`DB 连接池已初始化: postgres@127.0.0.1:5432/bp_next` |
| 16:37–16:41 | 恢复 `/etc/cron.d/bp-*`（34 个）；冒烟（见上） |
| 16:39–16:40 | 发现并修复 `bp_api_request_log_log_id_seq` 落后（见坑 3）；`ANALYZE` 跑完（见坑 5） |

## 踩到的坑与处理

1. **TimescaleDB hypertable 的 `COPY table TO STDOUT` 不导出任何行**：只输出 21 字节二进制头，并给 NOTICE `hypertable data are in the chunks, no data will be copied`（psycopg 不抛错）。`copy_market_database.py` 的 `write_direct_copy_sql` 只用于普通小表；对 hypertable 必须用 `COPY (SELECT cols FROM t) TO STDOUT WITH (FORMAT BINARY)`（原迁移的 `copy_large_windowed` 即用括号形式）。
2. **`pm2 restart --update-env` 没有刷新 `PGDATABASE`**：`pm2 jlist` 仍是 `postgres`。改用 `pm2 delete all && pm2 start deploy/ecosystem.config.cjs`（在 `set -a; . ./.env; set +a` 的 shell 里），新进程环境正确为 `bp_next`。
3. **`bp_api_request_log_log_id_seq` 落后于 `max(log_id)`**：`last_value=123254`（已用 123255）而 `max(log_id)=123862`（历史上有显式 id 插入留下的空洞）。新插入 nextval 撞唯一键，被审计中间件的 `except: pass` 静默吞掉 → `/api/v1` 审计日志不落库。修复：`SELECT setval('bp_api_request_log_log_id_seq', (SELECT max(log_id) FROM bp_api_request_log))`；随后调用 `/api/v1/market/data-freshness` 产生 `log_id=123863`（08:40:23 UTC）。全库 15 个序列检查只有这一个落后。
4. **切换的 1–2 分钟窗口内旧库收到 2 行 `/api/v1` 审计日志**（08:38:01 UTC，`bp_api_request_log` 123,765→123,767），未回补到 `bp_next`；用 dbx 核对旧库其余表无变化（`bp_etl_run`、`bp_task`、`bp_data_freshness`、`bp_asset_data_status` 等均停在冻结前）。
5. **冷查询慢**：切换后首次 `/api/valuation/indices?limit=5` 用时 12.1 s（Redis 无缓存 + 复制后未 ANALYZE）；跑 `ANALYZE`（全库，后台，已完成）后，二次请求命中缓存 11.6 ms。
6. `bp_etl` 重启日志：`bp-etl service 启动: mode=on relay_sg=... relay2=...`；周日无交易日波次，`bp_etl_run` 尚未新增。

## 回滚步骤（如需）

```bash
cd /opt/balanced-portfolio
pm2 delete all
cp /root/bp-env-backup-20261227-pre-switch .env        # PGDATABASE=postgres
set -a; . ./.env; set +a
pm2 start deploy/ecosystem.config.cjs
# 校验 /api/health、首页；旧库数据在 16:07:47 冻结时与 bp_next 一致，仅差上面第 4 条 2 行日志
```

## 后续

- 新 Web 代码部署时，`.env` 需补 `DATABASE_URL`/`BP_WEB_DATABASE_URL`（指向 `bp_next`）供 Next Drizzle 使用。
- 每天观察 `bp_etl_*`、`bp_data_freshness`、cron 日志与 `bp_api_request_log` 的增长确认写入健康。
