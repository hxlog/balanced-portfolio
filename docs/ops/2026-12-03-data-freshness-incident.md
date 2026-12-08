# 2026-12-03 收盘后数据时效性事故复盘（含美股 ETF 数据污染 P0）

## 现象
18:20 用户反馈：除股指期货外，股票/基金/ETF/指数严重滞后，风险平价组合未更新到当日，估值页大部分停在 12-01。

## 根因（按影响排序）

### P0-1 美股 ETF 价格被 BTC 期货价污染（数据准确性）
- `bp_ingest/sources.py` 的 `AGGREGATE_CHAINS['crypto_yfinance'] = ['btc_cme_sina']` 对**所有**使用该 source 的标的生效。
- `crypto_yfinance` 同时承载 BTC-USD 与 VOO/IEF/TLT/SGOV/VXUS/IAUM/GLD 等美股 ETF；Yahoo 429 时降级源 `btc_cme_sina` 把 BTC 期货价（3,135~126,130）写进 ETF，生产累计 **23,495 行原始 + 23,487 行清洗**。
- 影响：任何持有这些 ETF 的组合回测净值/风险指标失真；且每日仍在写入。
- 修复：`fetch_with_fallback` 对非 BTC 标的仅允许 `us_sina`（新增新浪美股日线源，`akshare.stock_us_daily`）；BTC-USD 保留 CME 降级；新增回归测试 `test_source_fallback_symbols.py`；清除全部污染行并重建 clean；受影响的组合（28、47）强制重算。
- 结果：VOO 679.17 / IEF 90.41 / TLT 79.80 / SGOV 100.42 / VXUS 81.06 / IAUM 36.49（2026-12-02，正确量级）；未使用的拼写错误资产 `VXUM` 已软删除。

### P0-2 PostgreSQL idle-in-transaction 超时杀死 bp-etl（可用性）
- 12-02 内存调优时设置了 `idle_in_transaction_session_timeout=120s`；但 `orchestrator.run_due/run_backlog` 在**外层连接的事务里**调用 `run_wave`（自身开连接、抓取可长达数十分钟），外层连接长时间 idle-in-transaction 被 PG 终止。
- 结果：ETL 当天崩溃 148 次，港股/基金/ETF hfq/legacy 全部停在 12-01；a_stock/ETF bfq 在崩溃前已更新到 12-03。
- 修复：PG 该参数恢复 0；`run_due` 改为「短事务算候选、波次在事务外跑」；`run_backlog` 在 `run_wave` 前 `conn.commit()`。

### P1 估值页面 12-01（缓存）
- 平安/中证估值已于 16:30 后写入 12-02/12-03，但 Next `cacheTag('valuation')` 未失效；`cacheLife('hours')` 使页面继续显示旧值。
- 修复：`valuation_run` 落库后主动 `POST /api/revalidate/valuation`；cron 提前到 16:15/16:45/17:15…；页面现为 12-03。

### P1 旧链 ETF 双表不一致（ETL 架构遗留）
- 旧链 ETF 行写 `bp_index_quote_daily`（source=etf_em），v3 ETF 写 `bp_etf_quote_daily`；清洗只读后一表，导致 159399 等「只存在旧链」的 ETF 永远停在 T-1。
- 修复：`cleaning._load_raw` 对 `etf_*` source 合并两张表（含 fallback 全局最新日）；`legacy_assets_refresh.py` 覆盖「v3 表没有的 etf_em」组合资产。

### P1 legacy_index 波次过慢（拖累组合）
- 旧 ingest 逐标的抓取，东财（etf_em/cn_index_em）被反爬时每个标的重试 4 次（约 40s），几百只 ETF 会把波次拖到数小时。
- 修复（运维）：`BP_ETL_SKIP_DATASETS=legacy_index` 停用该慢波次；新增 `scripts/legacy_assets_refresh.py`（商品/债券/美股 ETF/全球指数，约 20 个组合实际持有标的，1-3 分钟）+ `/etc/cron.d/bp-legacy-assets`（16:30/21:30）；指数由 `index_quotes_free` 覆盖；ETF 由 `bp_etl etf` 数据集覆盖。

### P2 指数行情同日覆盖（免费源物理上限）
- 腾讯/新浪可覆盖 A 股主要代码（同日 211/481 跟踪指数）；930/931/932/H3 系列只能等中证官网 T+1（约 18:00 后才发布前一日）。东财直连/relay 均被反爬。
- 处理：不以伪造补齐；freshness note 明确「同日免费源 + 中证官网 T+1」；每日 09:30 审计按 T+1 口径（≥99%）判定。

## 新增的时效性保障（SLO + 看门狗）
- SLO 与 `bp_etl.registry.target_time` 对齐（见 `docs/ops/2026-12-03-post-close-slo.md`）。
- `scripts/post_close_watchdog.py`：每 10 分钟（15:15-22:45）检查 8 类数据 + 组合；落后时执行安全自愈（重启 ETL / 估值 / CFFEX / 市场估值 / MVI；指数行情交 cron），动作 10-30 分钟冷却并与 cron 共用 flock。
- `/etc/cron.d/bp-watchdog` 已安装；`/var/log/bp-watchdog-latest.json` 保存最近一次报告。

## 当日最终状态（19:20）
- 行情/估值/CFFEX：a_stock、hk_stock、etf、cffex、index_valuation 均为 2026-12-03；指数行情同日 211/481（T+1 由中证官网补全）；fund_nav 12-01（20:00 后抓 12-02）；MVI 12-02（23:50 重算）。
- 组合：15/21 已到 12-03；19/20/24/28/47 正在按队列回测（美股 12-03 尚未收盘，12-02 为最新完整日）；完成后自动到 12-02/12-03。

## 待办
- 20:00 后确认 fund_nav 12-02；23:50 后确认 MVI 12-03。
- 明日验证 watchdog 是否按 SLO 自动修复（关注 legacy-assets cron 16:30、portfolio-clean 15-22 窗口）。
- 长期：4C8G 或拆库；为 ETL 增加「按源熔断」以进一步缩短失败重试时间。
## 2026-12-05 补充修复（12-04 数据验收时发现）
1. **腾讯 `ifzq.gtimg.cn` 被 WAF 501**：legacy `etf_tx`/`index_tx` 降级源全部拿不到数据（159399 等只存在旧链的 ETF 卡在 12-03）。改用 `web.ifzq.gtimg.cn` 后恢复；159399 已到 12-04。
2. **汇率无人更新**：旧链退役后 `fx_sina` 没有 owner，HKDCNY/USDCNY 落后 1-2 天，导致 HSTECH/标普500 清洗无法推进。已把 `fx_sina` 全部汇率标的并入 `scripts/legacy_assets_refresh.py`（抓取+清洗），并增加 **06:30（周二至周六）** 与 **06:40** portfolio-clean，覆盖美股收盘后的数据到达。
3. **12-05 开盘前估值未来行**已确认未再发生（09:00 cron 写入 0 行 12-05），`max_trade_date` 保护生效。
4. 12-04 全站数据：a股/港股/ETF/基金/指数估值/MVI/CFFEX 均 12-04；指数行情同日 423/481（88%）；组合 16/21 到 12-04，其余 5 个在 14:40 已排队重算（159399/HSTECH/标普500/US ETF 均已补齐 12-04）。

## 2026-12-05 补充：首页/估值/看板 React #418 根因与修复

- **现象**：生产构建下 `/`、`/valuation`、`/valuation/000016`、`/dashboard` 控制台各出现 1 条 `Minified React error #418`（Hydration failed），`/cffex` 干净。
- **定位过程**：dev server（无 umami）复现不出 → 生产构建才有；逐项开关 umami 脚本验证：仅保留 `script.js` 即复现，全部关闭即消失。
  umami tracker 的 `<script defer>` 在 React hydration 之前执行并修改 DOM，导致首屏 hydration 对不上。
- **修复**：新增 `web/components/Analytics.tsx`，在 `useEffect`（hydration 完成后）按顺序注入 `script.js` → `recorder.js`；layout 移除两段内联 `<script defer>`。
  同时把 layout 的 `<Suspense>` 收窄为只包 `<Navbar />`（`usePathname` 需要边界），children/footer 回到 PPR 壳内。
- **验收**：`/`、`/valuation`、`/valuation/000016`、`/dashboard` 控制台 **0 error / 0 warning**；`/dashboard?mode=basket` 无登录误报、h1=一篮子资产；
  `/valuation/000016` 成分/Top10、PB、收益率分布、跟踪基金均在；`/valuation` 显示 2026-12-04 与 MVI/Valuation Band。
- 提交：`d5a1651`（session 200）、`17b7dac`（Navbar-only Suspense）、`8717291`（umami hydration 后注入）。

## 2026-12-05 补充：10Y 国债收益率回补与估值脏数据清理

- **10Y 缺口**：`bp_macro_series.cn_10y_yield` 原只有 2021-01-04 起（平安 BOND10_TREND 只给近几年）。
  用中债官网「中债国债收益率曲线」10 年列（akshare `bond_china_yield`）回补 **2006-03-01 → 2020-12-31 共 3,715 行**，
  口径与平安完全一致（2021 年重叠日 3.178 / 3.1176 / 2.7754 逐位相同）；现范围 **2006-03-01 → 2026-12-04（5,193 行）**，
  幂等 upsert 不覆盖既有值。一次性脚本：`scripts/backfill_cn_10y.py`（不进 cron）。
- **脏数据**：`bp_index_valuation_series` 残留 **376 行 `1970-01-01`**（中证官网整数日期被当 ns 时间戳的历史 bug 产物），
  已删除；000300 等指数的序列现统一为 2021-11-19 起，无 1970 行。

## 2026-12-05 补充：原始行情非法 OHLC 清理

- **发现**：`bp_stock_quote_daily` 存在 **1,723,709 行**非法 OHLC（`close<=0` 为主，另有 89,337 行 close>0 但 open/high/low<=0），
  多为港股停牌/无成交日被写入的 0 价占位（样本：08080 全 0 但有成交量；00657 出现 -0.765 负价），最早 1980 年、2026-11 仍有约 3k/月。
- **现状**：当前 ETL 适配器已过滤 `close<=0`（12-04 无非法行），但历史批量导入的脏行仍在；这些行会污染 raw 覆盖率与 L3 桥接清洗/回测。
- **处置**：全量删除 1,723,709 行（20.6s）+ `VACUUM (ANALYZE)`；`cleaning._load_raw` 对 v3/legacy 原始表统一加 `AND close > 0` 过滤（6 处），
  防止历史脏行再次进入 clean/回测；`test_etl_bridge` 增加 SQL 过滤断言。ETL 状态/新鲜度/组合均未受影响。

## 2026-12-05 补充：OHLC 归一化与历史质量告警归档

- 原始股票行情仍有 **105,287 行** `high<close` / `low>close` / `high<open` 等不一致（新浪港股等免费源对停牌/集合竞价日的 high/low 与 close 不一致，非解析 bug）；
  已用 `high=GREATEST(high,open,low,close)`、`low=LEAST(low,open,high,close)` 归一化（41s），剩余非法 0 行。
- `bp_etl.writer.write_bars` 增加同样归一化（close 不变），新数据不再产生 high/low 越界；`test_etl_writer` 增加回归用例。
- `bp_etl_quality_issue` 历史积压 30,093 条：`high_lt_close`/`low_gt_close`/`non_positive_price` 全部标记 resolved（数据已修复），超 1 天的历史事故告警归档；复核后仅留 4 条重复性 warn（return_jump/pe_cross_source），无 error。
## 2026-12-08 港股/LOF 行情缺失事故（腾讯域名 WAF 回归）

### 现象
- 用户反馈 06936（顺丰控股）、06939（美佳音控股）、02714（牧原股份）12-08 日行情缺失。
- 实测：`hk_stock` as_of=12-08 但覆盖率仅 **65.57%**（1,695/2,585），1,116 条 backlog；bfq 状态卡 12-07。
- 12-08 只有 `tencent_hk_kline` 1,695 个港股有 bfq 行（sina_hk_kline 0 行），hfq 1,976 行；A股/ETF 正常。

### 根因
- 12-05 起腾讯 `ifzq.gtimg.cn` 与 `proxy.finance.qq.com` 均被 WAF 返回 501；
  12-05 只修了 `bp_ingest/sources.py` 的 legacy 链路，**漏了 `bp_etl/adapters/tencent.py`**（主源仍是 ifzq + proxy）。
- ETL 的港股 bfq 主源新浪当日无数据，降级腾讯又因 WAF 大面积返回空 → 覆盖率 66%；
  13 只 LOF（16xxxx/501092）同样因腾讯不可用而缺失。

### 修复
- `KLINE_HOSTS` 主源改为 `https://web.ifzq.gtimg.cn/appstock/app`（fqkline/hkfqkline 均实测可用），保留 ifzq/proxy 兜底；
  适配器测试改为主源 web + WAF 降级断言（9 passed）。
- 手动重跑港股 bfq 12-08：**fetched 991 / written 991 / coverage 1.0**，状态 12-08，backlog 0；
  用户反馈的 3 只均已落库（02714 39.56、06936 29.50、06939 0.72，bfq/hfq 双口径）。
- `post_close_watchdog.py` 增加 v3 四类（A股/港股/ETF/基金）覆盖率门控（按 registry.coverage_min）；
  此前 as_of=当日但覆盖 66% 不告警。新增 `test_watchdog_coverage.py` 回归。
- 审计（12-08 20:16）：37 项中仅 `fund_nav` 落后 1 日（场外净值 20:00 后发布，SLO 21:10），无其它 error。

### 遗留
- 13 只 LOF 与 603778/03319/03383 待腾讯 WAF 恢复后再补（12-08 不排除停牌）；已记录。
- 腾讯 WAF 对同一出口 IP 短时高频会再次 501，ETL 需保留多源降级与频控；后续可评估把 LOF 主源切到新浪/东财。

### 2026-12-08 补充根因（继续排查后）

- **159399 卡 12-07**：`_fetch_tx_kline` 短窗口（start=last-7d 落在边界）用 `count=800` 时，腾讯会漏掉最后一根日线；
  改为短窗口用小 count（`max(60, window+10)`）后 12-08 正常拉取；同时过滤周末幽灵行。
- **HSTECH 卡 12-07**：东财港股指数反爬、新浪港股指数常停更；新增 `hk_index_web`（腾讯 `hkHSTECH`，保留代码大小写）
  加入 `hk_index_em` 降级链，HSTECH 12-08 已落库（3548.75）。但 clean 仍等 **HKDCNY 12-08**（新浪汇率尚未发布；
  USDCNY 已 12-08），21:30 legacy cron 重试汇率后 HSTECH 与组合 24 会自动追平。
- **无法补齐的标的**：603778（国晟科技，12-08 无行情）、03319（雅生活服务）、03383（雅居乐集团）、13 只 LOF
  （160642 等）在腾讯/新浪均无 12-08 数据，判断为停牌/无成交，不是抓取失败；不伪造。

### 2026-12-08 最终检查结果（21:13）

- 新鲜度：a_stock/hk_stock/etf/fund_nav/cffex/index_valuation = 12-08 ok；index_quotes 12-08（同日 88%，中证 T+1 补全）；mvi 12-07（23:50 任务）。
- 每日体检（12-08）：37 项 **0 error**，仅 1 条重复性 warn（pe_cross_source 样本 0）。
- watchdog：0 breach（新增的覆盖率门控已生效：hk_stock 1.0、etf 1.0、fund 0.982、a_stock 0.998）。
- 组合：18/21 已 12-08；24 等 HKDCNY 12-08（源未发布）；28/47 为美股组合，12-08 美股未收盘，12-07 为最新完整日。
- 用户反馈的 06936/06939/02714：12-08 bfq+hfq 均已落库（29.50/0.72/39.56 bfq）。
