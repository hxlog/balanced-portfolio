# 量化方法论深度审计与校准批判报告

> **审计依据**：
> 1. **场外衍生品校验金标**：`C:\Users\Xingyu Liu\Desktop\autocallables-pricing\`（`analytic_airbag.py`、`barrier_option_mc.py`、`phoenix_mc.py`、`snowball_mc.py`、`date_utils/day_counter.py`）对比 `bp_api/quant/otc/`（`engine.py`、`pricer.py`、`calendar.py`、`schemas_otc.py`）；
> 2. **风险平价理论文献**：钱恩平、李腾等《投资组合再平衡应用量化分析增强投资组合收益》，以及《风险平价简明框架》（国信）、《风险平价模型的常见理解误区剖析》（华泰）、《基于风险平价模型的收益增强策略》（长江），对比 `bp_api/quant/basket.py`、`optimizer.py`、`backtest.py`、`metrics.py`；
> 3. **市场估值与加密因子实证**：`scripts/compute_mvi.py`、`docs/index-valuation/21-mvi-research-report.md`、`bp_ingest/crypto_corr.py`。

---

## 1. 市场估值指数（MVI）方法论批判与重构方案

### 1.1 现行 MVI 模型的核心缺陷（`scripts/compute_mvi.py` & `valuation-v2.tsx`）

1. **仪表盘方向反转 Bug（工程与视觉双重误导）**：
   - 数据库 `bp_market_valuation_index` 约定 `mvi = 100 - cheap_score`（即 `0` 代表极度低估、`100` 代表极度高估；例如 `mvi = 37.30`、`cheap_score = 62.70`）。
   - 然而前端 `web/app/valuation/_components/valuation-v2.tsx:558-590, 667-676` 的 `MviPanel` 将 `score={cheapScore}` 传入 `ScoreGauge`，同时设置 `leftLabel="贵"`、`rightLabel="便宜"` 及反转色盘 `CHEAP_PALETTE`。由于 `ScoreGauge` 角度公式为 $\theta = \pi - \frac{\text{score}}{100}\pi$（$0$ 在最左，$\pi$ 对应最左，$0$ 弧度在最右），导致市场越便宜（`cheapScore` 越高），指针反而**向右侧大幅摆动**；与常规认知及需求规范（**越靠左越便宜 = 低估值绿区，越靠右越贵 = 高估值红区**）完全倒置。

2. **重叠 52 周窗口 IC 幻觉与样本内过拟合**：
   - 现行研究报告（`docs/index-valuation/21-mvi-research-report.md`）与 `compute_mvi.py:56-68` 基于 2022-05 至 2026-11 仅 **237 个周频观测**，在计算未来 252 个交易日收益时采用逐周滑动重叠窗口，得出模型 A 折 1 IC = `0.524`、折 2 IC = `0.839`。
   - **统计学批判**：当预测周期 $H = 52$ 周、采样步长 $\Delta t = 1$ 周时，相邻样本的收益率重叠度高达 $51/52 \approx 98.1\%$。根据 Hansen-Hodrick (1980) 与 Newey-West 序列相关理论，有效独立样本量 $N_{\text{eff}} \approx \frac{N}{H} \approx 4.5$ 个，重叠 Spearman IC 会被高度自相关严重虚高，既不具备跨周期统计显著性，又把固定线性权重 `{ROE: 0.1188, Div: 0.2853, ERP: 0.2347, PB: 0.1927, PE: 0.1686}` 锁定在单一区间内。

3. **周频降采样信息损失与估值分/风险分脱节**：
   - `compute_mvi.py:114-141` 使用 `to_weekly()` 强行舍弃周一至周四日频信号，且 `ROLL_WEEKS = 104`（仅 2 年窗口）无法覆盖 A 股典型的 3–5 年信用与估值周期，导致 MVI 曲线呈现与指数点位“同起同落”的短视特征。
   - 风险分仅采用单一沪深 300 指数的 `0.55 * 60D波动率分位 + 0.45 * 252D回撤分位`（`compute_mvi.py:72-79`），未纳入尾部损失测度（VaR 95%/99%）与全市场横截面离散度，且未验证风险分与未来收益率/回撤之间的因果关系。

### 1.2 日频 MVI 量化重造方案（严格因果 + 对数尺度 + 尾部风险）

1. **全历史日频宽基代理（含补全后的 `000985` 中证全指）**：
   - 覆盖 `000985`（中证全指，权重主锚）与 `000016`、`000300`、`000905`、`000852` 等核心宽基，以日频连续序列（不降采样为周频）按自由流通市值或等权稳健中位数合成全市场状态。
2. **估值分（$\text{ValuationScore}_t \in [0, 100]$，越低越便宜、越高越贵）**：
   - 抛弃易受极值非对称扭曲的原始倒数线性分位，对估值倍数采用**对数尺度（Log-Scale）**与严格因果扩展/10 年滚动分位（仅使用 $\le t$ 的历史观测）：
     - $\ln(\text{PE}_{\text{TTM}, t})$：反映盈利估值水位（对数化后高低估对称）；
     - $\ln(\text{PB}_t)$：反映净资产估值水位（修复 `000985` 历史缺失后全样本可用）；
     - $-\text{ERP}_t = -(1/\text{PE}_{\text{TTM}, t} - y_{10\text{Y}, t})$：股权风险溢价反向映射（ERP 越高则估值分越低/越便宜）；
     - $-\ln(\text{DividendYield}_t + \epsilon)$：现金分红回报反向映射；
     - $\ln(\text{PB}_t / \max(\text{ROE}_t, \epsilon))$：市赚率/盈利质量惩罚项（低 ROE 高 PB 时推高估值分）。
3. **风险分（$\text{RiskScore}_t \in [0, 100]$，越低越安全、越高越危险）**：
   - 综合度量市场波动聚集、尾部黑天鹅风险与拥挤度：
     - **VaR 95% 与 VaR 99%（60D / 252D 历史与参数法尾部亏损分位）**：刻画极端左侧尾部风险；
     - **60D 实现年化波动率分位**：捕捉短期波动聚集；
     - **252D 回撤深度/距高点距离分位**：区分「高估值加速泡沫期」与「危机出清后半程」；
     - **横截面估值离散度（Cross-sectional Dispersion）**：宽基/行业估值分化极端值反映结构拥挤风险。
4. **合成总分 $\text{MVI}_t \in [0, 100]$ 与严格的符号/统计验收标准**：
   - 训练窗口严格限定在 $s \le t - 252$（避免任何未来收益泄露），利用滚动/扩展 Ridge 或 Rank 回归校准 $\text{ValuationScore}$ 与 $\text{RiskScore}$ 合成权重，输出统一方向指标：**$0 = \text{极度低估（仪表盘最左）}$，$100 = \text{极度高估（仪表盘最右）}$**。
   - 检验脚手架 `scripts/validate_mvi_ic.py` 必须输出非重叠样本及 Hansen-Hodrick 校正后的**有符号 Spearman Rank IC 与 ICIR**，并满足：
     - 估值分 $\text{ValuationScore}$ vs 未来 252 日收益：$\text{IC}_{\text{val}} \le -0.25$（低估值分 $\Rightarrow$ 更高未来一年收益）；
     - 风险分 $\text{RiskScore}$ vs 未来 252 日收益：$\text{IC}_{\text{risk}} \le -0.15$（同时对未来 252 日最大回撤 $\ge +0.20$）；
     - 综合 $\text{MVI}$ vs 未来 252 日收益：$\text{IC}_{\text{mvi}} \le -0.35$，且 $|\text{ICIR}| \ge 0.70$（$p < 0.01$）。

---

## 2. 风险平价与再平衡理论批判（结合钱恩平著作与源码）

### 2.1 理论框架对照：再平衡红利、风险贡献与协方差收敛

结合钱恩平、李腾等《投资组合再平衡应用量化分析增强投资组合收益》以及国信、华泰、长江三篇专题研究报告，生产级风险平价组合必须遵守四大金融工程原则：

1. **再平衡红利（Rebalancing Bonus / Volatility Pumping）与阈值带（Threshold Band）**：
   - 钱恩平在书中证明：多资产组合在定期或阈值触发再平衡时，能够内生地“低买高卖”均值回归波动成分，将单个资产波动率方差转化为组合几何复利增益（$\text{Bonus} \approx \frac{1}{2}(\sum w_i \sigma_i^2 - \sigma_p^2)$）。
   - 然而，A 股及 ETF 存在双边佣金（0.03%）、滑点（0.10%）与卖出印花税（0.10%）。阈值带过窄（如 1%）会导致频繁调仓、交易成本侵蚀全部再平衡红利；阈值带过宽（如 15%）则导致股票上涨后风险贡献严重偏移。**5.00% 绝对权重偏离带**是控制换手率与保持风险均衡的经验平衡点。
2. **「风险」的本质在于相关性与协方差，而非单资产波动率**：
   - 华泰《风险平价模型的常见理解误区剖析》实证表明（2004–2020 年万得全 A + 上证国债 + 南华商品）：考虑资产间相关性的完整协方差风险平价（夏普 `3.13`、Calmar `4.78`）显著优于仅用对角方差的简单逆波动率法（夏普 `2.98`、Calmar `4.52`），且在单月暴跌 $<-2.0\%$ 的尾部极端行情中，三类资产对亏损的贡献（`30.03% / 34.05% / 35.92%`）远比忽视相关性时均衡。
3. **短窗协方差噪声与收缩估计（Shrinkage）**：
   - 当样本窗 $T=156$（或 $60$）而资产数 $N=12 \sim 30$ 时，样本协方差矩阵 $\hat{\Sigma}$ 的最小特征值严重向下偏倚，导致 $\hat{\Sigma}^{-1}$ 放大噪声并触发极端角点解与换手暴增。必须采用 Ledoit-Wolf 线性收缩或对角目标收缩来稳定条件数。
4. **无风险利率基准与大类风险预算**：
   - 收益风险比（Sharpe、Sortino）对无风险利率 $r_f$ 高度敏感；中国固收及货基中枢长期处于 `1.5%` 附近，将 $r_f$ 硬编码为 `0.0%` 会系统性高估高波资产的风险调整后收益并扭曲最大夏普/索提诺权重。

### 2.2 现有代码实现逐项缺陷审计（`bp_api/quant/basket.py` & `optimizer.py` & `metrics.py`）

1. **`_min_variance_weights` 违背长仓二次规划 KKT 最优性（严重数学缺陷）**
   - **问题位置**：`bp_api/quant/basket.py:144-165`
   - **缺陷代码**：先求解无约束闭式解 $w_{\text{unc}} = \frac{\Sigma^{-1}\mathbf{1}}{\mathbf{1}^\top \Sigma^{-1}\mathbf{1}}$，再执行 `w = np.clip(w, 0.0, None); return w / w.sum()`。
   - **数学批判**：最小方差组合问题 $\min_{w} \frac{1}{2} w^\top \Sigma w \;\text{s.t.}\; \mathbf{1}^\top w = 1, w_i \ge 0$ 是一个带不等式约束的严格凸二次规划（QP）。当无约束解出现负权重（例如高相关性资产对冲空头）时，直接将负分量截断归零并等比例缩放剩余正权重，**完全不满足 KKT 互补松弛条件**（剩余正权重资产的边际方差 $(\Sigma w)_i$ 不再相等），产出的并非真正的最小方差组合！
   - **修复方向**：改用 `scipy.optimize.minimize(..., method="SLSQP")` 并传入精确解析梯度 $\nabla f(w) = \Sigma w$ 与边界 `bounds=[(0.0, max_w)] * n`，从根源上保证全局唯一最优解。

2. **`risk_budget_ccd` 事后上限截断破坏未触顶资产的精确风险平价（中危数学缺陷）**
   - **问题位置**：`bp_api/quant/optimizer.py:141-190`
   - **缺陷代码**：Spinu 循环坐标下降（CCD）在无上限下迭代收敛至全域无约束精确 ERC/RB 解后，才在第 189 行调用 `w = _apply_max_weight(pd.Series(w), max_weight)` 强行削峰填谷。
   - **数学批判**：当某个低波动债券资产触发 `max_weight` 上限并被硬截断后，其多余权重被按比例分配给其余资产，导致剩余未触顶资产之间的风险贡献不再符合预设风险预算 $b_i$。正确做法是在 CCD 坐标更新步内嵌入投影 $w_i \leftarrow \min(w_{\max}, w_i^*)$ 或采用带活跃集约束（Active-Set）的迭代重求解，保证所有未触顶资产的风险贡献严格满足 $\frac{\text{RC}_i}{b_i} = \frac{\text{RC}_j}{b_j}$。

3. **六种一篮子算法与 `max_sortino` 口径保留及 `rf=1.5%` 校准**
   - **算法覆盖核查**：`bp_api/quant/basket.py:46-53` 提供的 6 种核心方法为：`risk_parity`、`max_sharpe`、`max_sortino`、`min_variance`、`equal_weight`、`risk_budget`（`inverse_vol` 仅作为内部热启动 `warm` 与异常兜底，不暴露为独立策略）。其中 `max_sortino` 基于下偏半方差 $\sigma_{\text{down}}(w) = \sqrt{\frac{1}{T}\sum_t \min(r_t^\top w - r_f/244, 0)^2}$ 求解，能够克服纯方差对上行正向尖峰波动的误惩罚，必须完整保留并统一接入 `rf`。
   - **默认无风险利率错误**：`bp_api/quant/optimizer.py:34` 与 `bp_api/quant/metrics.py:16` 均硬编码 `DEFAULT_RISK_FREE = 0.0`，`bp_api/quant/basket.py:390` 默认 `risk_free = 0.0`，数据库中全部 21 个存量组合均为 `0.000000`。需全面升级为由数据库 `bp_admin_settings['default_risk_free_rate']` 驱动的动态默认值 **`1.5%` (`0.015`)**，并开放超管后台在线调整。
   - **再平衡带显示精度截断**：`web/app/dashboard/DashboardClient.tsx:500-501, 2719-2720` 使用 `.toFixed(1)` 渲染 `5.0%`，而全站财务/量化参数规范要求固定保留两位小数 **`5.00%`**（`0.05`）。

---

## 3. 场外衍生品定价引擎批判（vs `autocallables-pricing/` 金标）

将现有 `bp_api/quant/otc/`（`engine.py`、`pricer.py`、`calendar.py`、`schemas_otc.py`）与人工校验参考库 `C:\Users\Xingyu Liu\Desktop\autocallables-pricing\` 逐行对比，定位出 **5 项实质性定价与状态判定偏差**：

### 3.1 四大产品校验对比矩阵

| 产品类型 | `autocallables-pricing/` 金标规范 | 现有 `bp_api/quant/otc/` 实现 | 偏差性质与影响 | 修复方案 |
|---|---|---|---|---|
| **雪球 (Snowball)** | `snowball_mc.py:20-21,54-56`：严格**双时钟**——路径步长与折现采用 `BUS252`（$dt=1/252$，贴现因子 $e^{-r\cdot \text{BUS252}(t_0,d)}$），票息应计采用 `ACT365`（$\text{coupon}\times \text{ACT365}(\text{start}, d)$） | `pricer.py:101-103` 虽预留 `coupon_day_count` / `discount_day_count`，但默认均回退 `day_count="ACT365"`；`schemas_otc.py:35` 未暴露双时钟字段 | **贴现率时钟偏差**：跨春节/国庆长假时 `ACT365` 与 `BUS252` 贴现年化出现 1%–3% 差异，导致 PV 与 Greeks（Rho/Theta）偏离金标 | `OtcPriceIn` 新增 `coupon_day_count`（默认 `ACT365`）与 `discount_day_count`（默认 `BUS252`），对齐金标双时钟 |
| **凤凰 (Phoenix)** | `phoenix_mc.py:24,57-59`：折现使用 `BUS252`；每个观察日先判断 `st[od] >= coupon_barrier` 即时派息，再判断 `st[od] >= ko_barrier` 终止；`ki` 仅在未敲出条件下判定 | `engine.py:140-175` 逻辑结构与金标一致，但同样受 `pricer.py:103` 默认 `discount_day_count="ACT365"` 影响 | 同雪球，在派息贴现与期末亏损贴现上存在日历基数偏差 | 统一启用 `discount_day_count="BUS252"` 默认基数，并在测试中与 `phoenix_mc.py` 基准用例校验 $\le 0.5\%$ |
| **单边障碍 (Barrier)** | `barrier_option_mc.py:24-25,54-76`：<br>1) 仅在指定 `ko_obs_idx`（月度观察日）判定敲出，而非全路径日频监控；<br>2) 返息为年化应计：`rebate_rate * ACT365(start, ko_date) * notional`（**不乘 `parti`**）；<br>3) 敲出返息按**敲出日 `BUS252`** 折现（非到期日） | `pricer.py:216-226` & `engine.py:206-237`：<br>1) `barrier_payoff` 完全忽略 `ko_observation_dates`，强制按全路径 `paths[:, 1:]` 每日监控；<br>2) `rebate_amt` 错误乘以 `parti`；<br>3) 使用到期日 `mat_discount` 统一折现，而非敲出时刻折现 | **三重结构性偏差**（监控频率过密、参与率误乘返息、时间贴现错误），使离散观察向上敲出看涨与金标价格严重背离 | 显式区分 `rebate_mode="fixed"`（兼容连续解析解与既有单测）与 `rebate_mode="annualized"`（使用 `rebate_rate` 按 `ko_obs_idx`、`ACT365` 应计与 `BUS252` 敲出日即时折现，不乘 `parti`） |
| **安全气囊 (Airbag)** | `analytic_airbag.py:11,60-61`：采用 `QuantLib.AnalyticBarrierEngine` 复制公式 $\text{KIP}\cdot(\text{CDI}-\text{PDI}) + \text{CP}\cdot\text{CDO}$；`T` 采用统一基数 | `engine.py:187-196`（MC）使用 `reset_call_parti` 处理敲入后上行；但 `airbag_analytic`（336-352）与 `airbag_quad`（495-532）忽略 `reset_call_parti` 统一乘 `knockin_parti`；`pricer.py:124` 用 `discount_day_count` | 当 `reset_call_parti != knockin_parti` 时，MC 与解析解/积分法结果发生割裂；`T` 计息基数需显式对齐 | 当 `reset_call_parti != knockin_parti` 时，解析/积分腿精确分解为 `reset_call_parti * cdi - knockin_parti * pdi + call_parti * cdo`；保持三引擎跨参数全一致 |

### 3.2 状态判定原位变异 Bug（`pricer.py:378`）

在 `bp_api/quant/otc/pricer.py:378` 的 `_detect_status()` 函数中：

```python
if not below.empty and status != DealStatus.KNOCKED_OUT:
    status = DealStatus.KNOCKED_IN
    spec["already_ki"] = True   # <-- 直接原位修改调用方传入的 spec 字典！
```

当外部调用方（或情景分析 / Greeks / 生命周期回溯序列）复用同一个 `spec` 字典时，一次历史状态扫描会永久性地污染 `spec["already_ki"] = True`，导致后续模拟更早估值日或不同 `spot` 假设时误判为“期初已敲入”。修复措施为在 `_detect_status` 与 `price_deal` 入口对 `spec` 执行浅拷贝隔离（`spec = dict(spec)`），禁止对入参产生副作用。

---

## 4. 加密货币合约数据挖掘与统计严谨性批判

1. **现有维度缺失与指标噪音**：
   - 当前 `/crypto` 板块停留在简单的多资产滚动相关性（`pearson/spearman/kendall/hoeffding`）和滞后图展示，`CryptoFuturesHome.tsx:33-65` 顶部堆砌 5 个缺乏预测指向性的汇总卡片，且未能把**全市场未平仓总量（Total Open Interest）**、**BTC/ETH 大户多空账户数比与持仓量比**与价格走势联动对齐。
2. **前瞻收益率统计挖掘的严谨性要求**：
   - 在检验「大户多空比 / OI 变化率 / 资金费率」对币价的预测能力时，**严禁使用同期相关性或重叠未来收益假象充当因子有效证据**。
   - 必须构建严格因果的前瞻检验流水线：在任意截断日期 $t$，仅使用 $\le t$ 的因子截面与时序分布，考察其与严格滞后窗口 $r_{t \to t+h}$（$h \in \{3\text{D}, 7\text{D}, 14\text{D}, 30\text{D}\}$）之间的 **Spearman Rank IC、Pearson IC、ICIR、样本数 $N$、t-stat 与双侧 p-value**，并在看板中同步展示时序 IC 柱状图与分位组收益率单调性，消除“事后看图说话”的伪规律。
