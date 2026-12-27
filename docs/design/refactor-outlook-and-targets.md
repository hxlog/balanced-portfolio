# Balanced Portfolio 平台战略定位、演进展望（Outlook）与量化验收目标

> **文档性质**：产品规划与量化工程验收基线（对应 `ORIGINAL_REQUEST.md` R1–R9 与 Acceptance Criteria）  
> **目标受众**：产品负责人、量化研究团队、全栈工程师、开源社区与外部 AI Agent 开发者

---

## 1. 平台战略定位（Platform Positioning）

重构后的 **Balanced Portfolio** 不再是一个仅面向内部测试的单一资产配置回测工具，而是定位为：

> **面向公网二级市场研究者与 AI Agent 的「开源、机构级、AI-Native 跨市场量化投研与金融数据基础设施」。**

核心价值主张体现在三个支柱：
1. **数学与金融工程严谨性（Quant Rigor）**：杜绝任何未来函数、重叠样本统计幻觉与数值求解捷径；风险平价满足长仓 KKT 最优性，场外衍生品定价对齐行业通用标准（`BUS252`/`ACT365` 双时钟），市场择时与加密因子均以严格因果的前瞻 IC/ICIR 检验立身。
2. **机构级多源数据治理（Data Integrity）**：彻底摆脱黑盒第三方包装库（零 `akshare`），以多源交叉验证、异常量级熔断隔离、全市场覆盖（A 股三口径复权、全部指数含中证全指长周期估值、28,000+ 公募基金、CFFEX 期货、Binance 永续合约历史留存）夯实投研底座。
3. **AI-Native 开放与安全平衡（Open yet Protected）**：通过 Next.js 16 SSR/BFF 边界彻底封堵匿名 F12 批量刮削风险，同时借助经过严格反空号审查（GitHub 注册 $\ge 90$ 天 + 公开活跃度）的标准化 `/mcp` 服务，将高质量二次市场数据能力安全、普惠地开放给 Claude Code、Codex、DeepSeek 等现代 Agent 工作流。

---

## 2. 分阶段演进展望（Short / Mid / Long-Term Outlook）

### 2.1 短期目标（本次重构上线周期 · R1–R9 全量交付）
- **数据层清零历史欠账**：完成 `931743`/`931790` 指数点位与挂钩基金跟踪误差全面修复、中证全指 `000985` ≥5 年估值历史补全、2027 年国务院官方交易日历校准、A 股 `bfq/hfq` 两口径同步（qfq 已删除）、Binance 中继增量链路及全市场 OI/大户多空比入库；启用 TimescaleDB 分块压缩，释放生产库 I/O 与存储压力。
- **架构收敛与安全闭环**：完成向 Next.js 16 + React 19 + Drizzle ORM + 内网回环 `bp_quant` 的平滑迁移；封堵全部 `/api/v1/*` 鉴权漏洞与 HTTP 403 故障；上线防 F12 拖库的 BFF 防护体系与 `/mcp` 开发者平台。
- **量化引擎与全站体验焕新**：上线因果日频 MVI、6 种严谨篮子优化算法（默认 `rf = 1.50%`、`band = 5.00%`）、对标金标的 OTC 四大定价器、5 篇深度方法论专栏及全站统一的现代金融终端 UI/UX。

### 2.2 中期演进（上线后 3–6 个月 · 投研深度与因子库扩展）
1. **因子库与资产维度横向扩展**：
   - 接入申万二级行业轮动景气度因子（营收/归母净利润一致预期增速、北向/ETF 资金净流入）、A 股可转债估值（转股溢价率与双低策略）以及商品/股指期权隐含波动率曲面（IV Surface）；
   - 将 Risk Parity 从资产波动率平价进一步深化至论文级「宏观因子风险平价（经济增长/通胀/信用/流动性主成分正交拆解）」，支持全天候回测时的动态目标波动率杠杆与尾部 CVaR 约束。
2. **机构级绩效归因与压力测试**：
   - 在 `/dashboard` 中扩展 Brinson 归因与宏观情景压力测试（复现 2015 流动性危机、2018 去杠杆、2020 疫情冲击、2022 股债双杀等历史极端场景下的组合净值与最大回撤表现）。
3. **MCP 工具生态扩展**：
   - 在现有的「A 股、指数估值、公募基金」三大工具族基础上，逐步审慎开放 CFFEX 股指期货基差期限结构、加密合约大户多空比及场外衍生品快速希腊字母（Greeks）测算工具，并提供 Python/TypeScript SDK 与研究 Notebook 模板。

### 2.3 长期愿景（6–12 个月+ · 自动化治理 SLA 与 AI 投研 Harness）
1. **可观测的数据治理 SLA 平台**：
   - 构建自动化「端到端数据血缘图谱 + 实时异常自愈机器人」，实现上游断点秒级告警、自动切换备用源并触发下游衍生表（MVI、基金风险、相关性与 IC）局部增量重算，打造公开透明的数据可靠性 SLA（可用性 $\ge 99.9\%$）。
2. **AI-Native 自主投研工作流（Research Harness）**：
   - 让外部研究者或社区 Agent 能够通过 `/mcp` 检索标准数据资产、调用无未来函数因果检验原语生成可复现研究报告，形成「公开数据 $\to$ Agent 因子假设 $\to$ 样本外验证 $\to$ 社区同行评审」的开放式量化研究闭环。

---

## 3. 可量化验收指标与 KPI 目标（Measurable KPIs & Targets）

所有交付物在上线前必须通过下表所列的硬性量化与工程验收门槛：

### 3.1 数据治理与质量 SLA 指标

| 评估维度 | 现行缺陷基线 | 重构验收目标（Target KPI） | 验证方法 |
|---|---|---|---|
| **第三方黑盒依赖** | 12 个文件强依赖 `akshare` | **`0` 处 `akshare` 导入**（`requirements.txt` 与生产代码全移除） | AST 静态扫描测试 `test_no_akshare_imports` |
| **指数点位与跟踪误差** | `931743` 8–10x 价格错配；挂钩 ETF 跟踪误差 `78.75%–79.01%` | 污染行全清；`931743` 全链路跨源偏差 `< 1%`；挂钩 ETF `tracking_error_1y < 5%` | `dbx` 核查 `bp_index_quote_daily` 与 `bp_fund_risk` |
| **`000985` 估值完整性** | 仅 38 天记录，`PB/ROE` 全 `NULL` | 历史估值覆盖 **`>= 5 年`（≥1,200 交易日）**，包含完整 `pe_ttm/pb/div/roe/erp` | `dbx` 查询 `bp_index_valuation_daily` |
| **股票与基金宇宙覆盖** | A 股缺 `hfq`；基金缺统一 `benchmark` | A 股在续股票 **`bfq` + `hfq`** 两口径日更同步（qfq 已删除）；28k+ 公募基金元数据与净值增量就绪 | `bp_etl_dataset_state` 与抽样对账 |
| **2027 A 股交易日历** | 7 处与国务院安排矛盾（`2027-02-05` 等） | **100% 吻合 `国办发明电〔2026〕10号`**（`confidence = 'official'`），2027 全年 19 个法定休市工作日精确无误 | `test_trading_calendar_2027` 自动化回归 |
| **加密历史留存与采集** | `5m` 表 0 行、`contract_daily` 缺 OI、停滞于 `12-15` | 经广州中继正常采集；**`76,979` 条存量 `top_ratio_history` 100% 保留零丢失**；`BINANCE_TOTAL` OI 日更连续 | `dbx` 行数与最新日期核验 |
| **数据库压缩与性能** | 4 张超表未压缩，chunk > 1,270 | 4 张超表均开启 90 天自动压缩策略；大表查询在覆盖索引下 **P95 延迟 `< 100ms`** | TimescaleDB `hypertable_compression_stats` & `EXPLAIN ANALYZE` |

### 3.2 量化模型精度与统计严谨性指标

| 量化模块 | 验收目标（Target KPI） | 验证方法 |
|---|---|---|
| **日频 MVI 因果检验** | 严格因果（非重叠 / Hansen-Hodrick 校正）vs 未来 252 日收益：<br>• 估值分 $\text{IC}_{\text{val}} \le -0.25$<br>• 风险分 $\text{IC}_{\text{risk}} \le -0.15$（对未来最大回撤 $\ge +0.20$）<br>• 总分 $\text{IC}_{\text{mvi}} \le -0.35$，且 **$|\text{ICIR}| \ge 0.70$**（$p < 0.01$） | `scripts/validate_mvi_ic.py` 离线复现报告与单元测试 |
| **MVI 仪表盘方向** | `0 = 极度低估（最左）`，`100 = 极度高估（最右）`，日频每日收盘后自动刷新 | Playwright UI 视觉与数值一致性验证 |
| **风险平价优化内核** | • `_min_variance_weights` 满足长仓单纯形 KKT 条件（残差 `< 1e-6`）<br>• `risk_budget_ccd` 箱式约束在未触顶集保持精确等风险比<br>• 完整保留 6 种方法（含 `max_sortino`）；默认 `rf = 1.50%`（后台可配）；`band = 5.00%`；100% 无未来函数 | `pytest bp_api/tests/test_basket.py bp_api/tests/test_optimizer.py` |
| **OTC 定价器对齐** | 雪球、凤凰、气囊、障碍 4 大产品对齐 `autocallables-pricing/` 金标：<br>• 解析法/固定路径偏差 **`< 0.01%`**<br>• MC 基准用例（双时钟 `BUS252/ACT365`、Barrier `rebate_mode`、Airbag `reset_call_parti`）偏差 **`<= 0.50%`**<br>• `_detect_status` 零入参字典原位变异 | `pytest bp_api/tests/test_otc_pricing.py bp_api/tests/test_otc_gold_standard.py` |
| **加密衍生品数据挖掘** | 全市场 `BINANCE_TOTAL` OI + BTC/ETH 大户多空比与 `3D/7D/14D/30D` 因果前瞻收益计算完整 Spearman/Pearson IC、ICIR、t-stat、p-value 并落库 | `/api/bff/crypto/ic` 与 `pytest` 回归 |

### 3.3 安全防护、MCP 服务与全栈工程质量指标

| 工程与安全维度 | 验收目标（Target KPI） | 验证方法 |
|---|---|---|
| **防 F12 拖库与隔离** | • 公网对 `:8000` 端口连接拒绝/不可达<br>• 未带有效 Token 访问 `/api/v1/valuation/*` 返回 `401`<br>• 伪造或绕过 `Origin`/`proxy.ts` BFF Cookie 批量拉取 `/api/bff/*` 返回 `403` / `429` | `curl` 渗透测试脚本 + `test_internal_guard.py` + Vitest BFF 守卫测试 |
| **SQL 注入清零** | Next.js 16 全部 API 路由 100% 采用 Drizzle 参数化查询；零动态 f-string 拼接 SQL | 代码静态审计 + `drizzle-kit check` |
| **数据健康与资产池** | 数据健康页面（`/data-health`）与管理端均 **0 次 HTTP 403**；`/assets` 首屏挂载触发 **0 次列表查询**（严格输入后检索） | Playwright 自动化网络面板抓包验证 |
| **GitHub OAuth & MCP** | • 拦截注册不满 `90 天` 或无公开活动的 GitHub 账号（HTTP 403）<br>• 单账号每日 `100 次` 配额精确拦截（第 101 次返回 HTTP 429 / `-32029`）<br>• 并发上限 `2`、单次历史跨度 `<= 3 年 / 500 行` | Vitest MCP 集成测试 + 端到端 `/mcp` 调用验证 |
| **全栈构建与渲染验证** | • `python -m pytest bp_api/tests -q` 100% 通过<br>• `cd web && npm run typecheck && npm test && npm run build` 100% 通过<br>• Playwright 遍历全站 10 个核心路由：过渡动画平滑、图表无重叠、**控制台 Error = 0**、HTTP 5xx = 0 | CI 门禁 + Playwright 浏览器全路由巡检 + 腾讯云广州线上冒烟 |
