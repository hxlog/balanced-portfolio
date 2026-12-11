# 持仓 Q/R 风险列验收报告（2026-12-12）

> 目标：`Investment.xlsx` 的 `持仓` 表新增 Q=近一年年化波动率、R=市场匹配 Beta，
> 随现有 Power Query 一起刷新；修复 HSI 数据与 ETF hfq 缺口；全量测试/CI/Excel 验证通过。

## 1. 最终口径

- Q：最近 252 个日收益，`std(ddof=1) × √252 × 100`，单位 %（本币）。
- R：`cov(asset, bench, ddof=1)/var(bench, ddof=1)`；A 股/ETF → 沪深300（000300），
  港股 → 恒生（HSI）；按共同交易日对齐、取最后 252 个收益；本币，不做汇率折算。
- 价格：hfq 为主；hfq 落后 bfq >5 个交易日时降级 bfq（`basis=bfq_fallback`）；
  ETF hfq 支持拼接 ETL 的 `:factor` 增量行。
- <252 个收益 → `short_sample`（Excel 橙色）；<60 → null + `insufficient_data`。

## 2. 数据修复

### 2.1 HSI（恒生指数）

- 根因：`/etc/cron.d/bp-index-quotes-free` 的 `--source` 白名单漏了 `hk_index_tx`，
  港股指数从未被调度；HSI 自 2026-12-01 停更，health=dead。
- 修复：cron 加 `hk_index_tx hk_index_em`；回补 `--symbols HSI --start 2025-11-01`，
  写入 `hk_index_tx` **275 行**（2025-11-03 ~ 2026-12-11）。
- 加固：`fetch_tencent_hk` 首选 `web.ifzq hkfqkline` 失败/空时回退 `ifzq fqkline`；
  独立 HK 指数 cron（每 20 分钟 16-23 + 09:00，仅 `hk_index_tx`，`--no-freshness`，
  实测 12s/轮），避免东财反爬拖慢 A/中证全量。
- 验收：`bp_index_quote_health` HSI = **2026-12-11 / lag 0 / ok**；
  API `meta.benchmarks.HSI = {as_of: 2026-12-11, source: hk_index_em,hk_index_tx}`；
  Beta 窗口不再停在 12-01。

### 2.2 ETF hfq（含一次事故与修复）

- 尝试 `bp_etl rebuild --dataset etf --mode delta` 时，`consolidate_sources` 删除非锚定源，
  把 1,265 只 ETF 的 `sina_etf_kline:factor` 增量行全部删除，导致全市场 hfq 回退到 11-20。
- 恢复：本机用腾讯 ETF hfq 回填（1,392/1,392，**1,069,418 行，96s**），hfq 统一为
  `tencent_etf_kline`；现 1,392 只均有 hfq，1,320 只最新=12-11。
- 根因修复：`bp_etl.rebuild.delete_other_sources/consolidate_sources` 新增 `keep_special`，
  ETF 重建保留 `source LIKE '%:factor%'` 的增量行，避免再次回退。
- 覆盖：1,297 只 ≥253 观测且最新=12-11；23 只新上市（17~237 观测，短样本橙色）；
  72 只未到 12-11（17 只 12-10、4 只 12-09、2 只 12-08、4 只 12-07，其余为停牌/退市，
  bfq 同样停更，不伪造）。
- 160125（南方香港LOF）：hfq 停在 2019、bfq 到 11-20 → `bfq_fallback` + `stale_series`。

### 2.3 02390（知乎-W）

- hfq 只到 11-20；bfq 到 12-07，且有 tencent 稀疏新行到 12-11；重叠日价格一致。
- 端点按规则用 bfq 兜底并拼接新行到 **12-11**；`basis=bfq_fallback`。
- 与 hfq 重叠 991 天日收益完全相同（无分红干扰），口径安全。

## 3. API 验收（生产 xushilu.com，2026-12-12 01:2x）

10 只持仓（去重后 10 个代码）与 3 只 ETF 样例：

| 代码 | vol_1y | beta | beta 基准 | basis | status | as_of |
|---|---|---|---|---|---|---|
| 002714 | 32.1203 | 0.1997 | 000300 | hfq | ok | 12-11 |
| 001914 | 29.1002 | 0.3818 | 000300 | hfq | ok | 12-11 |
| 002352 | 19.9007 | 0.1228 | 000300 | hfq | ok | 12-11 |
| 02020 | 21.7368 | 0.5212 | HSI | hfq | ok | 12-11 |
| 02390 | 59.3645 | 0.9301 | HSI | bfq_fallback | ok | 12-11 |
| 601318 | 27.0111 | 0.4687 | 000300 | hfq | ok | 12-11 |
| 600309 | 34.8937 | 0.5939 | 000300 | hfq | ok | 12-11 |
| 02714 | 41.2303 | 0.6297 | HSI | hfq | short_sample (208) | 12-11 |
| 06936 | 21.8751 | 0.6609 | HSI | hfq | ok | 12-11 |
| 01358 | 11.8713 | 0.0813 | HSI | hfq | ok | 12-11 |
| 510300 | 14.9308 | 0.8242 | 000300 | hfq | ok | 12-11 |
| 159915 | 37.8905 | 1.8798 | 000300 | hfq | ok | 12-11 |
| 160125 | 25.5736 | 0.8918 | 000300 | bfq_fallback | stale_series | 11-20 |

独立复算：用 psycopg + pandas 从原始表按同口径（价格先对齐再 pct_change）重算 10 只持仓，
与 API/工作簿**逐只完全一致**（Q 4 位小数、Beta 4 位小数）；02390 价格对齐后 Beta=0.9301。

## 4. Excel 验收

- 备份：`OneDrive\Investment.backup-20261212.xlsx`（注入前）、
  `Investment.backup-20261212b.xlsx`（脚本 SaveCopyAs）。
- 工作簿：5 个查询（新增 `bp_risk_metrics`）；隐藏 `BP_Risk`（13 列，10 行）；
  `持仓` A1:R14（含汇总行），Q1=`近一年年化波动率`、R1=`Beta（对应基准）`；S 列保持空。
- 12 行 Q/R 与上表一致；重复代码取值相同；02714=41.2303/0.6297（208 个收益）。
- Q 格式 `0.00"%"`、R `0.00`；条件格式 1 条：
  `=IFERROR(XLOOKUP($B2,BP_Risk!$A$2:$A$201,BP_Risk!$M$2:$M$201),FALSE)` → 橙色。
- 5 个 QueryTable 均 `RefreshOnFileOpen=True`、`BackgroundQuery=False`；
  `wb.Queries.FastCombine=True`；`BP_Config/BP_Quotes/BP_FX/BP_Risk` 隐藏。
- 10/10 现价与行情日期不变（44.36/8.77/33.29/82.4/8.39/54.98/44.36/69.81/33.29/39.7/29.5/0.89，全部 12-11）；
  J14/K14/M14/O14 汇总与注入前一致。
- 失败兜底：副本 `Investment_fail_test.xlsx` 把 `BP_Config!B3` 改为无效 token 后 `RefreshAll()`，
  Q/R/现价全部保留旧值（before == after，True），`BP_Risk` 仍有 11 行。

## 5. 代码与测试

- 新增：`bp_api/quant/risk.py`、`bp_api/market_risk.py`、`bp_api/tests/test_quant_risk.py`、
  `bp_api/tests/test_market_risk.py`、`docs/market-risk.md`、`sdk/excel/market_refresh/apply_risk_columns.py`。
- 修改：`bp_api/main.py`、`scripts/index_quotes_free.py`（ifzq 回退 + `--no-freshness`）、
  `bp_etl/rebuild.py`（keep_special）、`docs/API.md`、`sdk/excel/market_refresh/README.md`、
  `scripts/etf_quotes.py`（东财字符串日期修复）。
- 全量后端：**883 passed, 48 skipped**（基线 856；新增 27 例）。
- Web CI：`npm test` 245 passed / 18 files；`npm run typecheck` 与 `npm run build` 均 exit 0。
- 关键测试：`test_quant_risk.py`（公式/对齐/序列选择/ETF factor/重叠尾校验）、
  `test_market_risk.py`（401/403/参数/市场映射/bfq 降级/短样本/CSV）、
  `test_index_quotes_free.py`（ifzq 回退/--no-freshness）、`test_etl_rebuild.py`（keep_special）。

## 6. 部署与提交

- commits：`619dfc6` em 日期修复 → `8876aef` 指数回退/局部补数 → `e073581` risk API →
  `e6ac1f4` Excel 脚本/文档 → `bd0dad4` 重叠尾校验 → `24dbfe1` ETF rebuild 保留 factor。
- 生产 `/opt/balanced-portfolio` 已 reset 到 `24dbfe1`，`pm2 restart bp-api`；
  `/api/health` ok；生产 curl `/api/v1/market/risk` 与上表一致。
- 运维变更：`/etc/cron.d/bp-index-quotes-free` 恢复 A/中证源（备份 `.bak-20261212`）；
  新增 `/etc/cron.d/bp-hk-index-quotes`（HSI 等港股指数，腾讯源 + `--no-freshness`）。

## 7. 已知限制

- HSI 为价格指数（无全收益源），Beta 对价格指数；如需全收益口径需另接数据源。
- ETF 的 72 只未到 12-11 与 160125 属停牌/退市/源停更，不伪造；Excel 以橙色提示。
- 02714 仅 208 个收益（2026-02 上市），按短样本展示。
- 本功能只覆盖股票/ETF；场外基金净值风险不在本次范围。
