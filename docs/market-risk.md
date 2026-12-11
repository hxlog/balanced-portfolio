# 资产风险指标口径（/api/v1/market/risk）

> 实现：`bp_api/market_risk.py`（路由/SQL）+ `bp_api/quant/risk.py`（纯计算/序列选择）。
> 面向 Excel `Investment.xlsx` 的 `持仓!Q/R`，随 Power Query 一起刷新。

## 1. 指标定义

- `vol_1y`：最近 252 个日收益（不足则用现有样本，≥60）的 `std(ddof=1) × √252 × 100`，单位 %。
- `beta`：`cov(asset, bench, ddof=1) / var(bench, ddof=1)`；资产与基准按**共同交易日**内连接后
  取最后 252 个日收益；基准按市场匹配：A 股/ETF → 沪深300（000300），港股 → 恒生（HSI）。
- 本币口径：A 股/ETF 用 CNY、港股用 HKD，不做汇率折算；因此同一只票的波动率与 Beta 同币种。
- `window` 默认 252（约 12.5 个月）；年化因子 252（与 `bp_fund_risk.ann_vol_1y` 一致）。

## 2. 价格序列选择

| 场景 | 规则 |
|---|---|
| 股票 hfq | 取行数最多的常规源；忽略 `:ratio`/`:anchored` 等桥接行 |
| 股票 bfq（兜底） | 以行数最多的 bfq 源为主；其他源只有在重叠日收盘差 ≤0.1% 时才拼接更晚的行 |
| ETF hfq | 常规源基数 + `sina_etf_kline:factor` 增量行（ETL 维护）；无 factor 时按常规源拼接 |
| 指数基准 | 取主源历史 + 重叠日校验通过的更新行（如 HSI 东财历史 + 腾讯近期） |
| hfq 陈旧 | hfq 最后日期落后 bfq >5 个交易日 → 整只降级 bfq，`basis=bfq_fallback` |

不插值、不前填价格；停牌/退市/无数据返回 null + 状态。

## 3. 状态

| status | 含义 |
|---|---|
| `ok` | 波动率与 Beta 都有 252 个收益 |
| `short_sample` | 两者均 ≥60，但至少一个 <252（新上市/短历史） |
| `stale_series` | 资产序列最后日期落后最新交易日 >5 个交易日（停牌/退市/源停更） |
| `insufficient_data` | vol 或 beta 样本 <60（对应值 null） |
| `no_data` | 完全无可用行情 |

`needs_attention` = `short_sample` 或 `stale_series` 或基准落后资产 >5 个交易日；
Excel 以此做橙色高亮。

## 4. 特殊标的（2026-12 生产实测）

| 标的 | 处理 |
|---|---|
| 02390（知乎-W） | hfq 只到 11-20；bfq 与 hfq 重叠 991 天收益完全相同 → bfq 兜底 + 拼接 tencent 稀疏新行到 12-11 |
| 02714（牧原 H） | 2026-02 上市，约 208 个收益 → `short_sample`，橙色 |
| 160125（南方香港LOF） | hfq 停在 2019、bfq 到 11-20 → `bfq_fallback` + `stale_series` |
| HSI | 2026-12-12 修复：cron 增加 `hk_index_tx`，回补 275 行到 12-11；health=ok |

## 5. 2026-12-12 数据事故与修复（ETF hfq）

- 误运行 `bp_etl rebuild --dataset etf --mode delta` 时，`consolidate_sources` 删除了
  非锚定源 `sina_etf_kline:factor`（1,265 只），导致全市场 ETF hfq 回退到 11-20。
- 已用腾讯 ETF hfq 回填恢复 1,392/1,392（1,069,418 行，96s）；并将 rebuild 改为
  `keep_special=True`，保留 `source LIKE '%:factor%'` 的增量行，避免复发。
- 教训：ETF hfq 的“基数 + factor 增量”是一个整体；任何源收敛都必须保留增量源。

## 6. 测试

- `bp_api/tests/test_quant_risk.py`：波动率/Beta 公式、对齐、序列选择、ETF factor、重叠校验。
- `bp_api/tests/test_market_risk.py`：端点契约、市场映射、bfq 降级、短样本、CSV、错误码。
- `bp_api/tests/test_index_quotes_free.py`：`fetch_tencent_hk` 的 ifzq 回退、`--no-freshness` 守卫。
