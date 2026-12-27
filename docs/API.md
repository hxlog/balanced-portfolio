# 对外数据 API（`/api/v1`）

> 面向 Excel / Power Query / Python / BI 的只读数据接口。所有端点**只读预计算或清洗后的表**，
> 请求路径不做指标计算；行情口径、清洗与复权规则见 `docs/data-sources.md` 与
> `docs/index-valuation/06-data-model-v3.md`。

- **Base URL**：`https://<your-host>/api/v1`（公网只暴露 Next.js 网关 `web/proxy.ts`；FastAPI 仅监听 `127.0.0.1:8000`）
- **协议**：HTTPS + JSON（可选 CSV）
- **版本策略**：`/v1` 内只增字段、不改语义；破坏性变更另开 `/v2` 并行至少 6 个月。
- **实现**：`/api/v1/*` 由 Next 网关统一入口：多数端点由 Next + Drizzle 自实现（`web/app/api/v1/*`，同一响应信封与 Token 校验），`market/last`、`market/history`、`market/fx`、`fund/nav` 由 Next 路由（`web/lib/bff/v1-proxy.ts:handleProxiedV1`）先经同一套 Next Token 鉴权/限流/并发槽，再透明转发到内网 FastAPI（`bp_api/public_api.py`、`market_last.py`、`market_extra.py`，FastAPI 端再次校验 Token 并写请求日志）。两种路径都要求 `Authorization: Bearer bp_live_*` 或 `X-API-Key`，匿名请求返回 401。

---

## 1. 鉴权

所有 `/api/v1/*` 端点都必须携带 API Token（由超级管理员通过 `/api/admin/api-tokens` 签发；
Token 只在创建时返回一次明文，库中仅保存 `sha256(secret + pepper)`）。

支持两种请求头（二选一）：

```http
Authorization: Bearer bp_live_0123456789abcdef0123456789abcdef
```

```http
X-API-Key: bp_live_0123456789abcdef0123456789abcdef
```

### 1.1 Scope（权限范围）

`bp_api_token.scopes` 是 `TEXT[]`，端点要求的 scope 如下：

| 端点 | 必需 scope |
|---|---|
| `GET /market/daily` | `quotes` |
| `GET /index/valuation` | `valuation` |
| `GET /index/percentile` | `percentile` |
| `GET /index/detail` | `valuation` |
| `GET /market/bond-yield` | `valuation` |
| `GET /market/last` | `quotes` |
| `GET /market/history` | `quotes` |
| `GET /market/fx` | `quotes` |
| `GET /fund/nav` | `quotes` |
| `GET /market/risk` | `quotes` |
| `GET /market/mvi` | `valuation` |
| `GET /market/mvi/overlay` | `valuation` |
| `GET /valuation/indices` | `valuation` |
| `GET /valuation/{code}/history` | `valuation` |

- 缺失 / 非法 / 过期 / 已撤销 Token → **401**
- Token 合法但缺少端点所需 scope → **403**（响应 `error.required_scope` 给出所需 scope）

> `crypto` / `portfolio` scope 为后续端点预留。
> **匿名例外**：仅 `GET /api/v1/market/data-freshness` 与 `GET /api/v1/market/data-health` 两个脱敏只读端点无需 Token（供首页/估值页页头徽标与公开数据健康页使用），其余全部端点均须 Token。

---

## 2. 响应信封

### 2.1 成功（JSON）

```json
{
  "data": [
    {"code": "000300", "date": "2024-01-02", "open": 3400.0, "high": 3450.0,
     "low": 3380.0, "close": 3430.5, "ret": 0.0123}
  ],
  "meta": {
    "rows": 1,
    "cached": false,
    "as_of": "2024-01-02",
    "codes": ["000300"],
    "adjust": "hfq",
    "truncated": false
  },
  "error": null
}
```

- `data`：数组或对象；无数据时为 `[]`（未知代码除外，见错误码）。
- `meta`：`rows`（返回行数）、`as_of`（数据截止日）、`truncated`（是否因 `limit` 截断）、
  以及各端点自己的参数回显。
- `error`：成功时恒为 `null`。

### 2.2 失败（JSON）

```json
{
  "data": null,
  "meta": {"codes": ["999999"]},
  "error": {
    "code": "unknown_code",
    "message": "以下代码不存在或没有该复权口径数据: 999999",
    "codes": ["999999"]
  }
}
```

错误对象的 `code` 是稳定的机器可读标识；`message` 仅供人阅读，可能调整。
`error` 中还会带上与错误相关的上下文（如 `codes`、`required_scope`、`invalid`）。

---

## 3. 端点总览

| 方法 | 路径 | 说明 | 主要参数 |
|---|---|---|---|
| GET | `/api/v1/market/daily` | 日行情 OHLC + 收益 | `codes`(必填)、`start`、`end`、`adjust`、`limit`、`format` |
| GET | `/api/v1/index/valuation` | 指数日频估值（仅主口径） | `codes`(必填)、`start`、`end`、`fields`、`limit`、`format` |
| GET | `/api/v1/index/percentile` | 指数估值分位（预计算） | `codes`(必填)、`metrics`、`windows`、`limit`、`format` |
| GET | `/api/v1/index/detail` | 指数画像 + 成分 + 跟踪基金 | `code`(必填)、`format` |
| GET | `/api/v1/market/bond-yield` | 10Y 国债收益率 | `start`、`end`、`limit`、`format` |
| GET | `/api/v1/market/last` | 最新已确认收盘价（A股/港股/ETF/指数，DB-only） | `codes`(必填)、`adjust`、`format` |
| GET | `/api/v1/market/history` | 跨市场历史日线（原币，可选复权） | `codes`(必填)、`start`、`end`、`adjust`、`limit`、`format` |
| GET | `/api/v1/market/fx` | 汇率（人民币腿 + 交叉汇率） | `pairs`(必填)、`start`、`end`、`format` |
| GET | `/api/v1/fund/nav` | 场外基金净值 | `codes`(必填)、`start`、`end`、`latest`、`limit`、`format` |
| GET | `/api/v1/market/risk` | 资产风险指标（波动率 / Beta，日线计算） | `codes`(必填)、`window`、`format` |
| GET | `/api/v1/market/mvi` | 已发布日频 MVI（只读 `bp_mvi_published`；未过门禁返回空） | `range` |
| GET | `/api/v1/market/mvi/overlay` | 已发布 MVI × 指数收盘双轴 | `range`、`index` |
| GET | `/api/v1/valuation/indices` | 指数估值最新快照（4 指标当前值 + 分位） | `window`、`limit`、`offset` |
| GET | `/api/v1/valuation/{code}/history` | 单指数估值历史序列 + 区间统计 | `window`、`metric` |
| GET | `/api/v1/market/data-freshness` | 全局数据新鲜度（**匿名可读**，60s 缓存） | — |
| GET | `/api/v1/market/data-health` | 数据健康摘要（**匿名可读**，脱敏聚合） | — |

通用限制：

- `codes` 逗号分隔，**最多 50 个**（自动去重、去空格；超过返回 `400 too_many_codes`）。
- `limit` 默认 `50000`，允许范围 `1..50000`；单次响应最多 50000 行（Next 自实现端点与 FastAPI 端点同口径）。
- `format` 支持 `json` / `csv`（缺省按 `Accept: text/csv` 协商；非法值返回 `400 invalid_parameter`）；`index/detail` 当前仅返回 JSON。
- 日期一律严格 ISO `YYYY-MM-DD`（`20240101`、`2024/01/01` 会被拒绝）。
- 时间范围是**闭区间**：`start <= trade_date <= end`。
- 复权口径仅 `bfq` / `hfq`；`qfq` 已永久移除，传入返回 `400 invalid_parameter`。

---

## 4. 端点详情

### 4.1 `GET /market/daily`

读取 `bp_quote_clean`（清洗、汇率折算、复权后的行情）。**不直接读原始表，不实时计算收益**，
`ret` 是清洗阶段落库的日收益率。

| 参数 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `codes` | 是 | — | 逗号分隔代码，最多 50 个，如 `000300,600036` |
| `start` | 否 | — | 起始日期（ISO） |
| `end` | 否 | — | 结束日期（ISO） |
| `adjust` | 否 | `bfq` | `bfq`（不复权）/ `hfq`（后复权） |
| `limit` | 否 | `50000` | 最大返回行数，`1..50000` |
| `format` | 否 | `json` | `json` 或 `csv` |

返回行字段：`code`、`source`、`date`、`open`、`high`、`low`、`close`、`ret`。
同一代码若存在多个数据源，会按 `source` 区分（建议消费方按需筛选）。

```bash
curl -H "Authorization: Bearer $BP_TOKEN" \
  "https://example.com/api/v1/market/daily?codes=000300,600036&start=2024-01-01&end=2024-12-31&adjust=hfq"
```

- 未知代码（或该代码没有所请求复权口径的数据）→ **404 `unknown_code`**（`error.codes` 列出未知代码）。
- 已知代码但区间内无数据 → **200**，`data: []`。
- 返回行数达到 `limit` 且仍有更多数据 → `meta.truncated = true`，请缩小日期范围或提高 `limit`。
- `adjust` 仅支持 `bfq` / `hfq`（大小写不敏感）；`qfq` 已永久移除 → **400 `invalid_parameter`**。

### 4.2 `GET /index/valuation`

读取 `bp_index_valuation_daily` 中 `is_primary = TRUE` 的唯一主口径，避免多源重复。

| 参数 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `codes` | 是 | — | 逗号分隔指数代码，最多 50 个 |
| `start` | 否 | — | 起始日期（ISO） |
| `end` | 否 | — | 结束日期（ISO） |
| `fields` | 否 | `pe_ttm,pb,dividend_yield_ttm,erp` | 逗号分隔，可选：`pe_ttm`、`pb`、`dividend_yield_ttm`、`erp` |
| `limit` | 否 | `50000` | 最大返回行数 |
| `format` | 否 | `json` | `json` 或 `csv` |

返回行字段：`code`、`date` + 所请求的 `fields`；`meta` 含 `rows/codes/fields/limit/truncated`。
未知指数代码 → **404 `unknown_code`**；`format=csv` 时列顺序为 `code,date,<fields...>`。

```bash
curl -H "X-API-Key: $BP_TOKEN" \
  "https://example.com/api/v1/index/valuation?codes=000300&start=2024-01-01&end=2024-12-31&fields=pb,erp"
```

### 4.3 `GET /index/percentile`

读取预计算表 `bp_index_percentile`，每个 `(code, metric, window)` 返回**最新 `as_of_date`** 的一行。

| 参数 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `codes` | 是 | — | 逗号分隔指数代码，最多 50 个 |
| `metrics` | 否 | `pe_ttm` | 逗号分隔：`pe_ttm`、`pe_static`、`pb`、`dividend_yield_ttm`、`dividend_yield_lyr`、`erp` |
| `windows` | 否 | `5y` | 逗号分隔：`1y`、`3y`、`5y`、`10y`、`all` |
| `limit` | 否 | `50000` | 最大返回行数（`1..50000`） |
| `format` | 否 | `json` | `json` 或 `csv` |

返回行字段：`code`、`as_of`、`metric`、`window`、`calc_src`、`pct`、`mean`、`sd`、
`p20`、`p50`、`p80`、`min_value`、`max_value`、`sample_size`。
每个 `(code, metric, window)` 取最新 `as_of_date`（同日多行按 `calc_src` 升序确定性取第一行）。
未知指数代码 → **404 `unknown_code`**。

```bash
curl -H "Authorization: Bearer $BP_TOKEN" \
  "https://example.com/api/v1/index/percentile?codes=000300&metrics=pe_ttm,pb&windows=5y,10y"
```

> `pct` 为 0~1 的小数（如 `0.1737` 表示 17.37% 分位），与看板展示口径一致。

### 4.4 `GET /index/detail`

与 `bp_api.repositories_valuation` 同口径的详情读路径（Next Drizzle 实现 `queryValuationDetail`），返回：

- 指数主数据（`index_code`、`name`、`market`、`index_type`、`publisher`、`base_date` 等）
- 最新主口径估值（`pe_ttm`、`pb`、`dividend_yield_ttm`、`erp`、`level_*` 等）
- 最新分位（`percentiles[]`）
- 最新成分股（`constituents[]`）
- 最新跟踪基金（`tracker_funds[]`）

| 参数 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `code` | 是 | — | 单个指数代码，如 `930641` |
| `format` | 否 | `json` | 仅 `json`（当前 Next 实现暂不提供 CSV） |

```bash
curl -H "Authorization: Bearer $BP_TOKEN" \
  "https://example.com/api/v1/index/detail?code=930641"
```

- 未知指数 → **404 `index_not_found`**。

### 4.5 `GET /market/bond-yield`

读取版本化宏观观测视图 `ads.macro_history` 中 `series_code = 'cn_10y_yield'` 的 10 年期国债收益率，
并按 `bp_source_policy` 逐来源过滤（`dataset='macro_rates'`、`allow_mcp = TRUE` 且 `reviewed_at IS NOT NULL`，
默认拒绝）：

- 没有任何放行来源 → **403 `source_not_allowed`**
- 只返回放行 `source`（当前为 `cn`，中债国债收益率曲线）的行，同交易日按 `observed_at DESC` 取最新观测。

| 参数 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `start` | 否 | — | 起始日期（ISO） |
| `end` | 否 | — | 结束日期（ISO） |
| `limit` | 否 | `50000` | 最大返回行数（`1..50000`） |
| `format` | 否 | `json` | `json` 或 `csv` |

返回行字段：`date`、`value`、`unit`、`source`。

```bash
curl -H "Authorization: Bearer $BP_TOKEN" \
  "https://example.com/api/v1/market/bond-yield?start=2024-01-01&end=2024-12-31"
```

### 4.6 `GET /market/last`

读取 `bp_stock_quote_daily` / `bp_etf_quote_daily` / `bp_index_quote_daily` 的最新一条日线，
**只读库内已确认收盘价，不做实时行情兜底**（与回测/清洗口径一致；Excel 现价专用）。

| 参数 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `codes` | 是 | — | 逗号分隔，最多 50 个；`601318.SH` / `02020.HK` / `159915` 皆可，指数可用 `IDX:000300` 强制 |
| `adjust` | 否 | `bfq` | `bfq`（现价用）/ `hfq` |
| `format` | 否 | `json` | `json` / `csv` |

返回行字段：`code, market, currency, kind, name, date, close, prev_close, pct, adjust, source, status`。

- `date`：该代码的数据日期（Excel 侧必须展示，用于判断是否为最新交易日）。
- `status`：`ok`（库内有数据）/ `unknown`（库内无该代码）。
- `meta.latest_trade_date`：覆盖快照中的全市场最新交易日；`meta.price_basis = "last_confirmed_close"`。
- 无法解析的代码不报错，返回 `200` 并在 `meta.invalid` 中列出，便于 Excel 局部刷新。

### 4.7 `GET /market/history`

跨市场历史日线（A 股 / 港股 / ETF/LOF / 指数），**原币计价**，默认不复权。

| 参数 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `codes` | 是 | — | 逗号分隔，最多 50 个 |
| `start` / `end` | 否 | — | ISO 日期（闭区间） |
| `adjust` | 否 | `bfq` | `bfq` / `hfq` |
| `limit` | 否 | 50000 | 1..50000 |
| `format` | 否 | `json` | `json` / `csv` |

返回行字段：`code, kind, market, currency, date, open, high, low, close, volume, amount, pct_change, source, adjust`。

> 同一 `(code, date, adjust)` 若在库内有多个来源，按优先级去重（腾讯/中证/东财 > 其他 > 新浪），
> 保证每行唯一；`volume` 统一为「股」，`amount` 单位「元」（K 线源可能为空）。

### 4.8 `GET /market/fx`

人民币汇率与交叉汇率。人民币腿来自 `fx_sina`（`bp_index_quote_daily`，source=`fx_sina`），
交叉汇率按「A/CNY ÷ B/CNY」由**同一交易日**的两条人民币腿计算。

| 参数 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `pairs` | 是 | — | 逗号分隔，如 `USD/CNY,HKD/CNY,USD/HKD,USD/SGD`（也接受 `USDCNY`），最多 20 个 |
| `start` / `end` | 否 | — | 省略则返回最新快照；给定则为区间序列 |
| `format` | 否 | `json` | `json` / `csv` |

返回行字段：`pair, base, quote, date, price, source`。缺失人民币腿时在 `meta.missing_legs` 中列出。

### 4.9 `GET /fund/nav`

场外基金净值（`bp_fund_nav_daily`），与股票代码命名空间隔离（基金与股票代码可能重号）。

| 参数 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `codes` | 是 | — | 逗号分隔基金代码，最多 50 个 |
| `start` / `end` | 否 | — | ISO 日期（闭区间） |
| `latest` | 否 | `false` | `true` 时每只基金只返回最新一条 |
| `limit` | 否 | 50000 | 1..50000 |
| `format` | 否 | `json` | `json` / `csv` |

返回行字段：`code, name, date, nav, acc_nav, source`。

### 4.10 `GET /market/risk`

资产风险指标（只读，请求时从日线计算；面向 Excel / BI）。`quotes` scope。

| 参数 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `codes` | 是 | — | 逗号分隔，最多 50 个；支持 `601318` / `02020.HK` / `510300` |
| `window` | 否 | 252 | 收益窗口，60~504；默认 252 |
| `format` | 否 | `json` | `json` / `csv` |

口径：

- **波动率** `vol_1y`：最近 `window` 个日收益的 `std(ddof=1) × sqrt(252) × 100`（百分数）；
- **Beta** `beta`：A 股/ETF 对沪深300（`000300`）、港股对恒生指数（`HSI`）；
  `cov(asset, bench, ddof=1) / var(bench, ddof=1)`，按共同交易日对齐后取最后 `window` 个收益；
- **本币口径**：A 股/ETF 用 CNY、港股用 HKD，不做汇率折算；
- **价格口径**：hfq 后复权为主；hfq 落后 bfq >5 个交易日时该只降级 bfq（`basis=bfq_fallback`）；
  ETF hfq 允许拼接 ETL 维护的 `sina_etf_kline:factor` 增量行；跨源拼接先通过重叠日价格校验；
- **样本**：`vol_n/beta_n` 为实际收益数；`<252` 标 `short_sample`，`<60` 返回 null + `insufficient_data`。

返回行字段：`code, code_raw, market, currency, kind, name, vol_1y, vol_n, beta, beta_n,
benchmark, benchmark_name, as_of, benchmark_as_of, basis, status, short_sample, needs_attention`。

`status`：`ok / short_sample / stale_series / insufficient_data / no_data`。
`needs_attention` 在短样本、资产序列陈旧或基准滞后时为 `true`（Excel 橙色高亮依据）。
`meta` 含 `window`、`annualization`、`currency=native`、`benchmarks`（各基准的 as_of/source）、
`invalid/unknown/unsupported`、`method`、`price_basis`。

> 说明：恒生指数为价格指数（库内无 HSI 全收益源），Beta 对价格指数；ETF 的 `:factor` 行
> 由 ETL 维护，已用 510300 验证连续。详细口径见 `docs/market-risk.md`。

### 4.11 `GET /market/data-freshness`（匿名）

全局数据新鲜度（`bp_data_freshness`，由各 ETL/估值任务成功后写入；60s 进程内缓存）。
返回 `data: [{dataset, label, as_of, expected_date, status, is_stale, lag_days, lag_trading_days,
source, note, updated_at}]` 与 `meta: {latest_complete_date, all_complete, expected_date, missing,
cached, generated_at, ...}`；`status ∈ ok / lagging / stale / missing`，`all_complete` 要求每类 status=ok。
未授权/缺失时返回空 `data` 与 `all_complete=false`，不伪造日期。

### 4.12 `GET /market/data-health`（匿名）

公开只读的数据健康摘要（脱敏聚合，不含连接/账户/内部重试明细）：
`data` 含 `freshness`、`index_quote_health`（ok/stale/missing/dead 计数）、`dataset_state`（`bp_etl_dataset_state`）、
`backlog`（`bp_etl_backlog` 按数据集聚合的待补条数）、`source_health_7d`、`unresolved_issues`、`daily_audit`
（并保留 `stat_date` / `checks` 作为 `daily_audit` 的兼容字段）；`meta: {available, sanitized, generated_at}`。
表不可用时返回 `data: null` 与 `meta.available=false`。页面见 `/data-health`。

### 4.13 `GET /market/mvi` · `GET /market/mvi/overlay`

只读已审批的日频 MVI 发布视图 `bp_mvi_published`（`mvi_daily_v2`，样本外门禁通过后自动发布）。
`range ∈ 1y / 3y / 5y / 10y / all`（默认 `5y`，非法值回退 `5y`）。
未发布或校验失败返回 `data: {latest: null, history: [], validation: null}`，**绝不回退旧周频**。

- `market/mvi`：`data = {latest, history, validation}`，`meta = {rows, range, as_of}`；
  `latest` 带 `regime`，`history` 按 `as_of` 升序；`validation` 透传 v2 证据（`mvi_rank_ic/val_rank_ic/.../stability/weights`）。
- `market/mvi/overlay`：额外参数 `index ∈ 000300/000510/000016/000985`（默认 `000300`，其余 → **404 `index_not_supported`**）；
  返回 `data = {index_code, series: [{trade_date, close}], mvi, range}`（同口径 bfq 收盘序列，缺失时 `series: []`）。

### 4.14 `GET /valuation/indices` · `GET /valuation/{code}/history`

`valuation/indices` 读 `bp_index_valuation_latest` 快照（仅 `status='active'` 的跟踪指数；`window ∈ 1y/3y/5y/10y/all`，
缺省 `5y`，非法值 → **400 `invalid_parameter`**；`limit` 默认 `50000`（`1..50000`，越界 → 422），
`offset` 非负整数（非法 → 422 `validation_error`）；`meta = {rows, total, window, limit, offset, as_of}`）。
`valuation/{code}/history` 返回单一估值源的日频序列与区间统计（`metric ∈ pe_ttm/pb/dividend_yield_ttm/erp`，
`window ∈ 1y/3y/5y/10y/all`；返回 `data = {series, stats}`，`meta = {rows, metric, window}`）；未知指数 → **404 `index_not_found`**。
估值分位统一为 midrank 分位 `(count(<x)+0.5·count(==x))/N×100`，样本不足返回空（不补零）。

---

---

## 5. CSV 导出

两种触发方式（等价的任意一种）：

1. 查询参数：`?format=csv`
2. 请求头：`Accept: text/csv`

响应特征：

- `Content-Type: text/csv; charset=utf-8`
- 文件以 **UTF-8 BOM**（`EF BB BF`）开头，Excel / Power Query 双击打开中文不乱码。
- `Content-Disposition: attachment; filename="..."`。
- CSV 不包含 JSON 信封；`meta` 信息（行数、截断状态）请以不传 `format=csv` 的 JSON 请求获取，
  或观察返回行数是否达到 `limit`。
- 错误响应始终是 JSON 信封（HTTP 状态码不变），便于客户端统一处理。

```bash
curl -H "Authorization: Bearer $BP_TOKEN" -H "Accept: text/csv" \
  "https://example.com/api/v1/market/daily?codes=000300&start=2024-01-01&end=2024-12-31" \
  -o market_daily.csv
```

---

## 6. 错误码

| HTTP | `error.code` | 场景 |
|---|---|---|
| 400 | `missing_parameter` | 缺少必填参数（`codes` / `code`） |
| 400 | `too_many_codes` | `codes` 超过 50 个 |
| 400 | `invalid_parameter` | `adjust` / `fields` / `metrics` / `windows` / `window` / `format` 非法 |
| 401 | `unauthorized` | 缺少、非法、过期或已撤销 Token |
| 403 | `forbidden` | Token 缺少端点所需 scope（见 `error.required_scope`） |
| 403 | `source_not_allowed` | 数据源未通过 `bp_source_policy` 审阅（`bond-yield` 默认拒绝） |
| 404 | `unknown_code` | 行情/估值/分位请求的代码不存在（`error.codes` 列出未知代码） |
| 404 | `index_not_found` | 指数详情/历史代码不存在 |
| 404 | `index_not_supported` | `market/mvi/overlay` 的 `index` 不在允许列表 |
| 422 | `invalid_date` | 日期不是严格 ISO `YYYY-MM-DD` |
| 422 | `invalid_range` | `start > end` |
| 422 | `invalid_limit` | `limit` 不在 `1..50000` |
| 422 | `validation_error` | 参数类型错误（如 `limit=abc`、`offset=-1`） |
| 429 | `rate_limited` / `concurrency_limit` | 超过每分钟 60 次或 8 并发的令牌限流，带 `Retry-After` 与 `X-RateLimit-*`（见下一节） |

> 不要依赖 `message` 文本编程；请使用 `error.code`。

---

## 7. 限频与容量建议

`/api/v1` 端点内置令牌级限流（`web/lib/bff/api-token.ts:authorizeApiV1Request` 与
`bp_api/auth.py:require_api_token` 同口径，默认 60 次/分钟，可用 `BP_API_RATE_LIMIT_RPM` 调整）：

- **默认配额**：每个 Token **60 请求/分钟** + 最多 **8 并发**；Next 自实现端点与转发到 FastAPI 的端点都先经 Next 统一令牌闸门
  （同一全局滑动窗口桶），转发端点再由 FastAPI 以同一 Token 复核并写 `bp_api_request_log`。
- 超限返回 **429**（`rate_limited` 或 `concurrency_limit`），并带 `Retry-After: <秒>` 与 `X-RateLimit-Limit/Remaining/Reset`；
  客户端应指数退避（1s、2s、4s…，上限 60s）。
- 单次最多 `50` 个代码、`50000` 行；请优先缩小日期范围，而不是反复请求被截断的大结果。
- 数据按日更新：行情/估值通常每日收盘确认后更新，分位为预计算批次更新；
  同一参数在分钟级重复请求没有收益，建议客户端缓存 5~30 分钟（按 `meta.as_of` 判新旧）。
- 批量拉取多个代码时，尽量一次请求传多个 `codes`（≤50），避免 N 次单代码请求。
- 大盘全量历史建议走 CSV，并在我方低峰时段（收盘后至次日开盘前）执行。

> 限流配额由环境变量 `BP_API_RATE_LIMIT_RPM` 全局配置；`bp_api_token` 本身不承载限频字段。

---

## 8. Excel / Power Query 示例

> Power Query 是**表级**取数，不能像 Wind/iFinD 那样在单个单元格写 `=WSD(...)`。
> 若需要单格函数，需要 VBA UDF 或 Office 加载项，不在本 API 范围内。

1. Excel →「数据」→「获取数据」→「来自其他源」→「空查询」。
2. 在高级编辑器中粘贴：

```m
let
    BaseUrl = "https://example.com/api/v1/market/daily",
    Token   = "bp_live_0123456789abcdef0123456789abcdef",
    Url     = BaseUrl
        & "?codes=000300,600036"
        & "&start=2024-01-01&end=2024-12-31&adjust=hfq&format=json",
    Resp = Web.Contents(
        Url,
        [
            Headers = [
                #"Authorization" = "Bearer " & Token,
                #"Accept" = "application/json"
            ]
        ]
    ),
    Json = Json.Document(Resp),
    Data = Json[data],
    AsTable = Table.FromList(Data, Splitter.SplitByNothing(), null, null, ExtraValues.Error),
    Expanded = Table.ExpandRecordColumn(
        AsTable,
        "Column1",
        {"code", "source", "date", "open", "high", "low", "close", "ret"}
    ),
    Typed = Table.TransformColumnTypes(
        Expanded,
        {
            {"code", type text}, {"source", type text}, {"date", type date},
            {"open", type number}, {"high", type number}, {"low", type number},
            {"close", type number}, {"ret", type number}
        }
    )
in
    Typed
```

3. 若希望直接得到 CSV：把 URL 中的 `format=json` 改为 `format=csv`，并用
   `Csv.Document(Web.Contents(...), [Delimiter=",", Encoding=65001])` 读取。
4. Token 建议放在 Power Query 参数或 Windows 凭据中，不要硬编码进工作簿后分发。

---

## 9. Python 示例

```python
from __future__ import annotations

import time
from typing import Any

import pandas as pd
import requests

BASE_URL = "https://example.com/api/v1"
TOKEN = "bp_live_0123456789abcdef0123456789abcdef"


def get_json(path: str, **params: Any) -> dict:
    """带 401/403/429 处理的 GET；返回完整信封。"""
    headers = {"Authorization": f"Bearer {TOKEN}", "Accept": "application/json"}
    for attempt in range(5):
        resp = requests.get(f"{BASE_URL}{path}", params=params, headers=headers, timeout=30)
        if resp.status_code == 429:
            delay = int(resp.headers.get("Retry-After", "2"))
            time.sleep(delay)
            continue
        if resp.status_code >= 500:
            time.sleep(2 ** attempt)
            continue
        if resp.status_code in (401, 403):
            raise RuntimeError(f"鉴权失败: {resp.status_code} {resp.text}")
        if resp.status_code >= 400:
            raise RuntimeError(f"{resp.status_code}: {resp.json()['error']}")
        return resp.json()
    raise RuntimeError("请求重试耗尽")


def load_market_daily(codes: list[str], start: str, end: str, adjust: str = "hfq") -> pd.DataFrame:
    payload = get_json(
        "/market/daily",
        codes=",".join(codes),
        start=start,
        end=end,
        adjust=adjust,
        limit=50000,
    )
    if payload["meta"].get("truncated"):
        raise RuntimeError("结果被截断，请缩小日期范围或分批请求")
    return pd.DataFrame(payload["data"])


df = load_market_daily(["000300", "600036"], "2024-01-01", "2024-12-31")
print(df.head())
```

CSV + pandas 的等价写法（适合大结果）：

```python
url = f"{BASE_URL}/market/daily"
params = {"codes": "000300,600036", "start": "2024-01-01", "end": "2024-12-31",
          "adjust": "hfq", "format": "csv"}
resp = requests.get(url, params=params,
                    headers={"Authorization": f"Bearer {TOKEN}"}, timeout=60)
resp.raise_for_status()
from io import StringIO
df = pd.read_csv(StringIO(resp.content.decode("utf-8-sig")))
```

---

## 10. 数据口径与注意事项

- `/market/daily` 只读 `bp_quote_clean`；非 CNY 资产已按新浪汇率折算为人民币（`fx_rate` 审计列），
  插值行 `fill_flag = interp`，**插值价不是可成交价**。
- `/index/valuation` 只返回 `is_primary = TRUE` 的主口径；同一指数同日多源数据不会重复返回。
- `/index/percentile` 返回预计算分位，不在请求路径重算；`sample_size` 为窗口内有效样本数。
- `/market/bond-yield` 返回 `cn_10y_yield` 放行来源（`ads.macro_history`，按 `bp_source_policy` 过滤）的原始值（通常单位为 `%`），ERP 口径已在估值表中计算。
- `meta.as_of` 是该次响应中最新的一条数据日期；无数据时为 `null`。
- 该 API 不暴露组合/回测/OTC 数据；如需组合结果，请使用站内登录接口（JWT），不要复用 API Token。
