# Balanced Portfolio 设计系统 · 2026-12-27 定稿（V1 · Quiet Sky）

> 状态：已定稿（用户 2026-12-27 对齐决定：**现有设计系统精炼升级**——白底 + sky 蓝主色 + 深色模式；参考 Vercel / OpenAI 的留白、字体层级与克制动效；首页保持已确认蓝白布局）。
> 变体材料：`docs/design/html-variants/index.html`（三套变体选型页）、`shots/`（截图）。
> 本文是 `docs/design-system.md`（2026-09）的精炼升级版：**token 名与取值保持一致**，只收紧层级、间距、动效与密度；不更换主色、不改涨跌口径、不改四象限映射。

## 1. 选型记录

按计划 Phase B 产出三套同结构、不同 token/排版/密度的 HTML 变体（共享 `body.html` + `base.css` + `app.js`，各变体只覆盖 CSS）：

| 变体 | 特征 | 结论 |
|---|---|---|
| **V1 · Quiet Sky（已选）** | 白底 + sky-600；1px 细线、14px 卡片圆角 / 8px 控件圆角；14px 正文；浅灰轨道 + 白 chip 的分段控件；150–300ms 克制动效 | **全站统一采用**：与现有 `globals.css` / `components/ui/*` / 各页既有样式一脉相承，是对现有设计系统的精炼而非换风格 |
| V2 · Ledger | 面板退化为横线分隔段落、36px 大标题、2px 下划线页签、卡片圆角 4 | 保留为方法论/报告类页面的参考；不作为全站基线（数据密度低） |
| V3 · Desk | 13px 正文、行高 1.45、面板 12–14px 内边距、卡片 8 / 控件 6 圆角 | 保留为高密度盯盘偏好的参考；不作为全站基线（首次访问呼吸感弱） |

**同时修正的偏差（重要）**：此前工作树里出现了一套未获批准的紫色「原型 C · 组合实验室」配色（`web/lib/chart-theme.ts` 的 chart 颜色、`web/app/dashboard/DashboardModeGate.tsx` 的 `.dash-lab` CSS 变量覆盖、`web/app/layout.tsx` 的选区色 `#ebe6f8/#29263F`）。三处均偏离「现有设计系统精炼升级」方向，已回退：

- `web/lib/chart-theme.ts` → 恢复 sky 主色 + 涨跌绿/红（`up=#16A34A`、`down=#DC2626`，与 `--up`/`--down` 同值）的官方调色板；`rdBu` 恢复蓝–白–红；`scaleColor()`（低分位绿 → 中位琥珀 → 高分位红）重新成立。
- `web/app/dashboard/DashboardModeGate.tsx` → 删除 `DASHBOARD_LAB_CSS` 与 `dash-lab` 包装类，Dashboard 回到全站 token。
- `web/app/layout.tsx` → 选区色改回 sky 系（`selection:bg-sky-100 dark:selection:bg-sky-900/60`）。

## 2. 色彩 Token（`web/app/globals.css`）

| Token | Light | Dark | 用途 |
|---|---|---|---|
| `--background` | `#FFFFFF` | `#0A0A0A` | 页面底色 |
| `--bg-subtle` | `#FAFAFA` | `#111111` | 次级底（分段轨道、表头、空态） |
| `--card` | `#FFFFFF` | `#161616` | 卡片/面板/弹层 |
| `--foreground` | `#171717` | `#EDEDED` | 主文字 |
| `--muted-foreground` | `#666666` | `#A1A1A1` | 次级说明、表头 |
| `--weak-foreground` | `#A1A1AA` | `#6E6E6E` | 弱化/占位、衰退象限 |
| `--primary` | `#0284C7`（sky-600） | `#38BDF8`（sky-400） | 唯一强调色：主按钮、链接、选中、图表首色 |
| `--primary-foreground` | `#FFFFFF` | `#082F49` | 主色上的文字 |
| `--border` | `rgba(0,0,0,.10)` | `rgba(255,255,255,.10)` | 1px 分隔/描边 |
| `--up` / `--success` | `#16A34A` | `#4ADE80` | **仅方向性涨/成功态**（绿涨红跌，全站唯一口径） |
| `--down` | `#DC2626` | `#F87171` | **仅方向性跌** |
| `--destructive` | `#E5484D` | `#E5484D` | 危险操作、滞胀象限、高估 |
| `--warning` | `#D97706` | `#FBBF24` | 滞后、过热象限、高估预警 |
| `--weak` | `#A1A1AA` | `#6E6E6E` | 衰退象限 |

规则（沿用并强化）：
- `text-up`/`text-down` 只允许出现在方向性数值（收益率、涨跌幅、基差、归因贡献）；状态/象限/告警用 `success/warning/destructive/weak`。
- 低分位（<30）= `text-success`（低估），中性（30–70）= `text-primary`，高分位（>70）= `text-destructive`（高估）——`percentileTone` 阈值 `30/70` 是唯一实现，组件不得自行比较分位。
- 经济象限：过热 `warning` / 滞胀 `destructive` / 复苏 `success` / 衰退 `weak`（首页、Builder、Dashboard、方法论四处一致）。
- 新增颜色：先入 `globals.css` token，再入 `@theme inline` 映射，组件只用语义类。

## 3. 字体与数字

- 西文：`Geist`（`next/font/google`，`--font-geist-sans`）；中文回落 `PingFang SC / Microsoft YaHei / Noto Sans SC`；等宽：`Geist Mono`。
- 数字：**一律 `font-mono tabular-nums`**（表格、KPI、输入、权重组、日期）。
- 层级（V1 定稿）：

| 角色 | 类 | 规格 |
|---|---|---|
| Display（首页 hero） | 首页既有 | 34–44px / 600 / -0.03em（保持已确认首页） |
| 页面标题 | `text-2xl sm:text-3xl font-semibold tracking-tight` | 24–30px（估值等看板页可用 26–30）；`h1` base 层 `-0.02em` |
| 区块标题 | `text-[15px] font-semibold`（面板头）/ `text-base font-medium` | 15–16px / 600 |
| 正文 | `text-sm` 14px / `leading-relaxed` 1.55–1.6 | |
| 次级 / 说明 | `text-xs` 12px `text-muted-foreground` | 刻度、图例最小 12px |
| KPI 数字 | `font-mono text-2xl sm:text-[28px] font-semibold tracking-tight tabular-nums` | 24–30px |
| 表格数字 | `font-mono tabular-nums text-[12.5px–13px]` | 右对齐 |

- 行高：正文 1.55–1.6；标题 1.2；表格 1.4；紧凑控件 1.25–1.3。
- 标题紧排（`-0.02em` ~ `-0.025em`）保留 base 层规则；不在正文上做 letter-spacing。

## 4. 间距、布局与圆角

- 间距栅格 4px：卡片 `p-5 sm:p-6`（紧凑卡片 `p-4`）；区块间 `space-y-6` / `mt-4`；栅格 `gap-4` / `gap-3`。
- 主容器：`max-w-[1440px] mx-auto px-4 sm:px-6 lg:px-8`（看板类页面沿用既有 `max-w-[1600px]` 的宽屏例外，如 `/index-valuation`；首页 hero `max-w-5xl`、`/methodology` 阅读栏 `max-w-6xl`）。
- 左侧目录（ToC）：桌面 `hidden lg:block sticky top-24 self-start w-44 shrink-0`，条目 `text-[13px] leading-6 py-1 px-3`，左边框 `border-l`，激活项 `text-primary font-medium`（`components/DashboardToc.tsx` 为唯一实现，看板/方法论文档共用；表单类窄栏 `max-w-4xl`）。
- 圆角：卡片 `rounded-xl`（14px，由 `--radius: .625rem` 派生）；控件 `rounded-md`（8px）；徽章/胶囊 `rounded-full`；弹层 `rounded-lg`。
- 阴影：**扁平**——卡片零投影，只靠 1px border；弹层保留层级阴影（Dialog/Sheet `shadow-lg`、Popover/Select `shadow-md`）；固定悬浮按钮 `shadow-sm` 例外。
- 按钮高度：默认 36px（`h-9`），紧凑 32px（`h-8`），大 44px（`h-11`）；可点目标 ≥32px，移动端 ≥40px。
- 表格：表头 11.5–12px `text-muted-foreground` 字重 500；行 hover `bg-muted/40`；首列左对齐 + `font-medium`，数字列右对齐等宽；移动端 `overflow-x-auto` 横滚。

## 5. 组件规范（`web/components/ui/*`）

既有 17 件原语（badge/button/calendar/card/checkbox/command/dialog/input/popover/progress/select/sheet/switch/table/tabs/tooltip/alert-dialog）+ empty-state/error-state/loading/skeleton/reveal。本次按 V1 新增/统一的共享件：

| 组件 | 位置 | 规格 |
|---|---|---|
| **Segmented** | `components/ui/segmented.tsx`（新） | 浅灰轨道 `rounded-md border border-border bg-bg-subtle p-0.5` + 激活 chip `bg-card text-foreground shadow-sm`；`role="group"`、`aria-pressed`；180ms 颜色过渡；用于窗口/指标/模式切换（`分位带·标准差`、`四象限·一篮子` 等）。`PillTabs`（`rounded-full` outline + 激活 `bg-foreground text-background`）保留用于首页模块筛选/列表页。 |
| **Panel** | `components/ui/panel.tsx`（新） | `rounded-xl border border-border bg-card`；`PanelHeader`：标题 15px/600 + 可选 hint 12px muted + 右侧 aside；统一 `p-5 sm:p-6`（紧凑 `p-4`）。替代页面内重复的 ChartCard/SectionHeading（保留旧导出做兼容或迁移后删除）。 |
| **MetricCard** | `components/ui/metric-card.tsx`（新） | 标签 12px muted → 数值 24–30px mono 600 tabular → 可选副行（分位/徽章/迷你趋势）；用于宽基卡、篮子卡指标行、MVI 分项。 |
| **Badge 语义** | `components/ui/badge.tsx` | 沿用 outline 徽章 + 语义色 10% 底 / 25–35% 边：低估 `success`、中性 `primary`、高估 `destructive`、滞后 `warning`、示例 `weak`（「示例 · 只读 · 可复制」）。 |
| **DataFreshnessBadge** | `components/ui/data-freshness-badge.tsx`（由 `app/index-valuation/_components/valuation-freshness-badge.tsx` 提升为公共件） | 绿点 +「数据更新至 YYYY-MM-DD」；未全量完成时琥珀点；点击/hover 弹出 8+ 类数据集明细（读 `bp_data_freshness` / `/api/v1/market/data-freshness`）。页头右侧位置固定。 |
| **ToC** | `components/DashboardToc.tsx` | 见 §4；如页面需要「本页目录」标题时使用 12px muted 文案（不使用大写英文 eyebrow）。 |
| **空态 / 错误态 / 骨架** | `components/ui/{empty-state,error-state,skeleton}.tsx` | 空态 = 一句说明 + 可选行动；错误态 = 说明 + 重试按钮；骨架尺寸与真实内容一致（局部 loading，不做整页遮罩，页头/导航永不骨架）。 |
| **反馈** | sonner toast + AlertDialog | 轻提示 toast；破坏性操作 AlertDialog + destructive Action；禁止 `window.alert/confirm`。 |

## 6. 图表主题（`web/lib/chart-theme.ts`）

一切图表颜色必须经 `getChartTheme(isDark)` 读取，禁止组件内硬编码 hex；面积填充透明度用 `withAlpha()`。

| 键 | Light | Dark | 用途 |
|---|---|---|---|
| `text` / `subtext` | `#171717` / `#666666` | `#EDEDED` / `#A1A1A1` | 轴标签、刻度 |
| `axisLine` / `splitLine` | `rgba(0,0,0,.15)` / `rgba(0,0,0,.06)` | `rgba(255,255,255,.15)` / `.08` | 轴线/网格 |
| `up` / `down` | `#16A34A` / `#DC2626` | `#4ADE80` / `#F87171` | 与 CSS 涨跌 token 同值 |
| `palette` | `#0284C7, #16A34A, #D97706, #DC2626, #7C3AED, #0891B2, #DB2777, #65A30D` | `#38BDF8, #4ADE80, #FBBF24, #F87171, #A78BFA, #22D3EE, #F472B6, #A3E635` | 分类序列，sky 为首色 |
| `rdBu` | `#2166AC … #F7F7F7 … #B2182B` | 同（中点为深灰 `#2A2A2A`） | 相关性热力发散色 |
| `cffex` | IF sky / IH amber / IC red / IM green | 对应亮色档 | 股指期货四品种 |
| `crypto` | btc amber / sp500 sky / nasdaq violet / gold `#B45309` / dxy cyan | 对应亮色档 | 加密与宏观 |
| `otc` | ki `#ef4444` / ko `#10b981` / pnl `#f59e0b` | 对应亮色档 | 场外路径示意 |

约定：
- 估值热力连续色阶（`valuation-chart-model.ts:scaleColor`）= `up`(绿, 0) → `palette[2]`(琥珀, 50) → `down`(红, 100)；恢复 sky 调色板后该函数自然成立（旧紫色主题已回退）。
- 分类序列不用 `up`/`down` 语义色（篮子权重环等用 `palette` + `muted-foreground/weak`）；`up`/`down` 只表达方向性涨跌。
- 折线切换保持坐标区高度不变（`CrossFade` + 固定高度容器），hover 同日双值（左轴估值 / 右轴收盘），缺失日断线不补前值。
- 图例 inline、紧凑，12px；tooltip 跟随鼠标，白底 1px 边框 + `shadow-md`（暗色 `#1C1C1E`）。

## 7. 动效

| Token | 值 | 用途 |
|---|---|---|
| `--dur-fast` | 150ms | hover 颜色/边框、徽章切换 |
| `--dur-base` | 180ms | 分段/页签激活、交叉淡入 |
| `--dur-enter` | 300ms | 首屏区块入场（opacity 0→1 + translateY 8px→0），40ms stagger |
| ease | `cubic-bezier(.22,.61,.36,1)`（柔和） / `cubic-bezier(.16,1,.3,1)`（expo） | |

- 只做有意义的状态变化（数据切换、hover、展开）；不做滚动视差、不做自动轮播。
- 数字刷新：旧值 → 新值 200ms 淡入（不整块闪烁）。
- 全部动效尊重 `prefers-reduced-motion: reduce`（降为 0.001ms / 直接切换）。
- 图表切换：保持高度，不产生 layout shift。

## 8. 错误、空态与数据口径文案

- 所有「缺值」显示 `—`，不以 0 / 等权 / 前值回填。
- 错误文案 = 发生了什么 + 下一步（重试按钮）；不道歉、不模糊。
- 页头不再写「数据截至…」长句；用 `DataFreshnessBadge` 承担时点信息。
- 指数列表不再渲染「行情滞后」徽标（滞后指数按退役规则从列表移除，而非贴标签）。
- 公开分数只读已审批视图（MVI 只读 `bp_mvi_published`；加密 IC 只读 `bp_crypto_ic_published`）；未发布时展示研究状态与说明，绝不回退旧周频。

## 9. 落地清单（Phase C 通用改动）

1. `components/ui/segmented.tsx`、`panel.tsx`、`metric-card.tsx`、`data-freshness-badge.tsx` 新建并加单测（如可测）；既有页面逐步替换为这些共享件。
2. `globals.css`：新增 `--dur-fast/base/enter`、`--ease-soft` 与 `@media (prefers-reduced-motion)` 兜底；不改既有颜色 token。
3. `chart-theme.ts` 已恢复 sky 调色板；`DashboardModeGate` 已删紫色覆盖；`layout.tsx` 选区色已回 sky。
4. `components/DashboardToc.tsx` 保持唯一 ToC 实现，供 Dashboard/Builder/Crypto/Methodology 复用。
5. 逐页验收：1280 / 1600 桌面 + 390 移动；浅/深色；键盘可达；无内容截断/意外横滚；控制台 0 error；图表 0 重叠。
