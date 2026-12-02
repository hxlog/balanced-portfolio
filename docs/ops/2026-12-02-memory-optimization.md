# 云服务器内存优化记录（2026-12-02）

## 诊断（证据）
- 3.7GB RAM / 2GB swap；故障时 used≈3.5GB、available≈237MB、swap≈1.1GB；/proc/pressure memory full≈0.14。
- 历史 OOM：2026-11-27 00:30 cron.service 内 python 被杀（峰值 2.36GB anon），同秒有 6 个 `bp_ingest.crypto_futures` 进程（Binance 超时导致每 5 分钟 cron 重叠）。
- PostgreSQL 18：shared_buffers=932MB、maintenance_work_mem=466MB、work_mem=29MB、effective_cache_size=2.7GB、timescaledb.max_background_workers=16、max_connections=50；cgroup 2.67GB（anon 1.46GB + file cache 1.07GB）。
- 调度重复：PM2 `bp-ingest`（`bp_ingest schedule`，BP_SCHEDULE_HOURS=1）在线运行小时级全量 ingest + CFFEX + 估值 + crypto + csindex；同时 bp-etl、/etc/cron.d、Celery beat 也在做同类任务。
- `bp-crypto-futures` 每 5 分钟无 flock/timeout，Binance 读超时后进程堆积；data-health 文件里还混有周日 fund backfill。
- PM2/cron 均无 cgroup memory limit；nginx/redis/relay 合计 <50MB，不是主因。

## 已实施（2026-12-02 16:00 CST）
1. swap：新增 /swapfile2 2GB（总 4GB）；swappiness=20、min_free_kbytes=128MB、dirty 比例收紧（/etc/sysctl.d/99-bp-memory.conf）。
2. PostgreSQL 调参并重启：shared_buffers 256MB、maintenance_work_mem 128MB、work_mem 12MB、effective_cache_size 1GB、timescaledb.max_background_workers=4、idle_in_transaction_session_timeout=120s；重启后 API/站点恢复（health ok / web 200）。
3. 旧调度器退役：`bp-ingest` 已 pm2 stop，并从 deploy/ecosystem.config.cjs 移除；职责由 bp-etl（统一 ETL）、/etc/cron.d、Celery beat 接管。新增 `bp-crypto-spot`（每日 05:10/09:10 补 crypto 6 资产 ingest）。
4. cron 加固：crypto-futures 从 `*/5` 改为 `*/15` 且加 `flock`+`timeout 240`；MVI/资金风险/市场估值/10Y/quote修复/crypto-extra/crypto-backfill 加 `flock`+`timeout`；原有 flock 任务保留。
5. 资源护栏：systemd `cron.service` MemoryHigh=1.5G / MemoryMax=1.8G；`pm2-root.service` MemoryHigh=900M / MemoryMax=1.2G。PM2 配置加 max_memory_restart（api 350M/web 400M/worker 300M/etl 300M/beat 300M）与 web Node heap 512M（需下次 PM2 reload/部署生效）。

## 效果（实测）
- 重启 PG+停旧调度器后：used 3.5GB→1.1GB，available 237MB→**2.59GB**；当前服务预热/缓存后 used≈2.1GB、available≈1.6GB、swap≈0.47GB（优化前 1.1GB）。
- Postgres cgroup 2.67GB→约 1.67GB（含约 1GB file cache），pm2 0.56GB→约 0.42GB；无新 OOM。

## 仍建议（下一步）
- 3.7GB/18GB DB 仍偏紧；最佳长期方案是升级到 4C8G 或将 Postgres 拆到独立/托管实例。
- Timescale 压缩未开启：bp_index_quote_daily/bp_quote_clean 等为 hypertable；可评估对 1 年以上 chunk 启用压缩（省磁盘/缓存，但回测解压有 CPU 成本）。
- 大表：bp_stock_quote_daily 9.7GB、bp_fund_nav_daily 3.7GB、bp_etf_quote_daily 1.7GB（普通表，需分区/归档策略）。
- 可移除未使用的 pgbouncer（主应用连 5432，pgbouncer 仅配置 prologue/umami；先确认其他应用不依赖）。
- Next.js 可改 `output: standalone` + 直接 `node server.js`，去掉 npm 包装层；设置内存监控告警（available<300MB）。

## 回滚
- 备份：/root/bp-ops-backup-<时间>/（cron.d、pg-settings-before.txt）。
- PG：`ALTER SYSTEM RESET` 对应参数后 `systemctl restart postgresql@18-main`；swap: swapoff /swapfile2 + 删除 fstab 行；sysctl 删除 /etc/sysctl.d/99-bp-memory.conf；cron 用备份覆盖；PM2 配置从 git 恢复。