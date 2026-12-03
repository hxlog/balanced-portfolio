# 收盘后数据时效性 SLO 与看门狗（2026-12-03）

## 目标（交易日，北京时间；免费源口径）
| 数据 | 免费源发布/确认 | 目标：数据更新至当日 | 说明 |
|---|---|---|---|
| 股指期货 contract+premium | 官方约 16:48 | **17:00** | premium 需同日现货指数 |
| A股 bfq / hfq | 15:10 收盘确认 | **15:30 / 16:40** | 全市场 5000+；hfq 为第二波 |
| ETF bfq / hfq | 15:10 | **15:30 / 16:40** | 1300+ 只 |
| 港股 bfq / hfq | 16:15 | **17:40** | 港股 2700+ 只、两口径全量约 20-30 分钟 |
| legacy 指数链 | 16:10 | **16:50** | 旧链 + hfq 桥接 |
| 指数行情（同日） | 腾讯/新浪 17:00 | **17:30**；同日免费源覆盖≥99%（tx/sina 可覆盖范围） | cn_index_tx/sina 覆盖 ~326/481；csindex 官方 T+1 |
| 指数估值（平安+中证） | 平安 16:30 | **17:00** | 落库后必须 revalidate |
| 基金净值 | 场外净值约 20:00 | **21:10** | T 日净值 T 日晚间 |
| 全市场估值快照 | 新浪 21:00 | **21:30** | 历史仅 5 日起（源限制） |
| MVI | 23:00 | **23:30** | 依赖估值+10Y |
| 风险平价组合自动更新 | 依赖各成分 clean | **21:45**（当日数据齐套后 20 分钟内） | 多市场组合以 MIN(完整日) 为准；portfolio-clean 15/35/55（15-22 点）持续刷新 |

## 执行机制
- `scripts/post_close_watchdog.py`：每 10 分钟（15:15-22:45）检查 8 类数据集 + 组合滞后；落后时执行安全自愈：
  - bp-etl 超过 20 分钟无推进 → `pm2 restart bp-etl`；
  - 估值落后 → `valuation_run --skip-if-complete`（含 revalidate）；
  - 指数行情同日覆盖不足 → `index_quotes_free.py`（免费源链）；
  - CFFEX premium 落后 → `cffex-incremental`；
  - 全市场估值/MVI 落后 → 对应任务。
- cron：`/etc/cron.d/bp-watchdog`（`*/10 15-23 * * 1-5`，flock + timeout + `--strict` 非零退出）。
- 股票/ETF/港股/基金/legacy 的自愈只重启 ETL，不并发跑多套 ETL（避免重复抓取和内存峰值）。

## 2026-12-03 事故根因（本次修复）
1. **PostgreSQL `idle_in_transaction_session_timeout=120s`（12-02 内存调优时引入）杀掉了 bp-etl**：`run_due`/`run_backlog` 在外层连接的事务里调用 `run_wave`（自开连接、抓取可长达数十分钟），外层连接长时间 idle-in-transaction 被 PG 终止，ETL 每轮崩溃（当日 148 次），港股/基金/ETF hfq/legacy 全部停在 12-01。
   - 修复：PG 设置为 0（禁用）；`orchestrator.run_due` 改为「短事务算候选，波次在事务外跑」；`run_backlog` 在 `run_wave` 前 `conn.commit()`。
2. **指数行情同日覆盖只有 186/481**：腾讯/新浪可覆盖 A 股主要代码，930/931/932/H3 系无前缀免费源只能等中证官网 T+1；东财被反爬（直连与 relay 均失败）。已按「同日免费源覆盖」与「T+1 99%」双口径审计，watchdog 对同日覆盖不足只做免费源重试、不伪造。
3. **估值页面 12-01**：估值任务昨日已落库 12-02/12-03，但 Next `cacheTag('valuation')` 未失效；已补 revalidate（落库后 + 看门狗），页面现显示 12-03。
4. **组合未更新**：目标日 = MIN(成分 last_clean_date)，clean 因 ETL 崩溃停在 12-02；ETL 恢复后 `enqueue_ready` 自动排队（worker 已加载 advisory lock 版本）。

## 验证
- `python scripts/post_close_watchdog.py --dry-run` 输出每类数据的 as_of/expected/coverage/deadline。
- 达标判据：每个数据集 `as_of >= expected_date`，且 `index_quotes` 同日覆盖达到免费源可覆盖范围；组合 `data_as_of_date >=` 当日完整日。