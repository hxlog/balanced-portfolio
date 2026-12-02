# 2026-12-02 数据时效性事故与修复

## 用户现象
收盘后 /cffex、/valuation、/dashboard 仍停留在 12-01（甚至更早），未到 2026-12-02。

## 根因（三条独立问题）
1. **/cffex premium 缺失**：`bp_ingest/cffex.py:_compute_premiums` 先读 `bp_quote_clean`，只要该表有任意历史就 `break`，不再读 `bp_index_quote_daily`；当日 index_quotes 原表已有 12-02，但 clean 仍是 12-01，于是 IF/IH/IC/IM 的 12-02 升贴水被当作缺现货跳过（contract 有 12-02、premium 无）。
2. **/valuation 未更新**：平安源 16:30 已有 12-02（实测 updateDate=20261202），但估值 cron 仅在 21:15 起跑；且 ingest 落库后无 `POST /api/revalidate/valuation`，页面 `cacheTag('valuation')/cacheLife('hours')` 会继续显示旧值。
3. **/dashboard 落后**：组合自动更新目标日 = MIN(所有成分 last_clean_date)。EM 被反爬时 ETL 把 ETF 行情写到 fallback source（`sina_etf_kline:factor`/`tencent_qt`），但清洗只读配置 source `etf_em`，导致 clean 停在 12-01；旧的小时级 bp-ingest 退役后，没有任务把 fallback 行并入 clean。多资产组合还受美股/商品/基金收盘时间约束（美股 12-02 尚未收盘，12-01 是完整日）。

## 修复
- CFFEX：premium 计算同时读取 clean + raw 指数表并合并，不再提前 break；已回跑写入 12-02（16 行 premium）。
- 估值：`valuation_run` 支持 `--skip-if-complete`，落库后主动 POST `/api/revalidate/valuation`；cron 提前到 16:15/16:45/17:15…（16-20 每 30 分钟）+ 21-23 原有窗口 + 09:00 兜底；已手动跑 12-02 并 revalidate 成功。
- Dashboard：清洗 pipeline 对 `etf_em` 等 legacy source 做同表 fallback 增量合并（配置 source 仍保留）；新增 `bp-clean-refresh` 与 `bp-portfolio-clean` cron（收盘后每 20 分钟清理组合成分），必要时人工触发 `bp_ingest clean --symbols $(组合成分)`。
- 鲁棒性：Celery `enqueue_ready` 增加自动重试；任务增加 PostgreSQL advisory lock，避免慢任务重叠在 `bp_asset_data_status` 上死锁。

## 验收
- CFFEX premium 12-02：16 行；API `/api/cffex/spot` 返回 12-02 点位。
- 估值 latest：000300 trade_date=12-02、API rows trade_date=12-02；revalidate 200。
- 组合：demo 12/22 等 min_clean=12-02，已排队后台回测；完成后 dashboard 数据日期推进到 12-02（多资产组合如美股未收盘仍会以完整日 12-01 为口径）。
## 最终验证（2026-12-02 17:25 CST）
- /cffex 渲染 DOM 含 2026-12-02（无 2026-12-01），premium 12-02 共 16 行。
- /valuation 服务端 HTML/API 均含 2026-12-02；000300 latest=12-02；revalidate 200。
- /dashboard 渲染 DOM 含 2026-12-02（无 2026-12-01）；demo 12/22 回测完成，data_as_of_date=12-02；其余组合按队列继续回测。
- 剩余已知：index_quotes freshness 因免费源覆盖率为 stale（数据 as_of 已 12-02，属覆盖限制）；美股/商品等未收盘资产让多资产组合仍以完整日 12-01 为口径（正常）。
