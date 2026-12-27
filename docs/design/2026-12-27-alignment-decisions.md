# 2026-12-27 对齐决定（用户确认）

承继 2026-12-26 设计（[spec](../superpowers/specs/2026-12-26-balanced-portfolio-design.md)、[plan](../superpowers/plans/2026-12-26-balanced-portfolio.md)）与 Codex 进度，用户对本轮 5 个待定问题作出如下决定：

| # | 问题 | 决定 |
|---|---|---|
| Q1 | `bp_next` 生产切换节奏 | **A**：先在服务器跑 `--verify-only` 对账（只读），出差异/容量/回滚报告；用户确认后再排切换窗口 |
| Q2 | 指数估值规范 URL | **B**：`/index-valuation` 为规范页（含 `/index-valuation/[code]`）；旧 `/valuation`（含子路径与 query）308 永久跳转 |
| Q3 | 数据健康 / 数据字典 | **A**：公开只读 `/data-health` + `/data-dictionary`；管理端 `/admin/market-data` 保留重放等操作 |
| Q4 | 全站视觉统一 | **C+A**：Figma 高保真整站原型 + 2–3 套 HTML 设计系统变体（token + 排版/图表/动效 + 代表页），用户选定后统一落地；首页保持已确认的现网蓝白布局 |
| Q5 | 尚无已发布 MVI 时的呈现 | **继续研究**日频 MVI：未通过样本外检验前不公开分数、不读取旧周频；公开页只显示研究状态/说明 |

## 实施要点

- **Q2**：`web/app/valuation` 已更名为 `web/app/index-valuation`；`web/next.config.mjs` 添加 `/valuation` 与 `/valuation/:path+` → `/index-valuation...` 的 308 重定向；导航（`web/lib/nav-links.ts`）、站点地图（`web/app/sitemap.ts` 改用 `web/lib/site-routes.ts`）、robots、首页入口、方法论文档与方法论页链接同步更新；canonical/OG URL 指向 `/index-valuation`。
- **Q1**：对账结果与容量/回滚报告见 [2026-12-27-bp-next-verification](../audit/2026-12-27-bp-next-verification.md)；2026-12-27 16:07–16:41 CST 按此完成冻结、尾差同步、终验与切换，记录见 [2026-12-27-bp-next-cutover](../audit/2026-12-27-bp-next-cutover.md)。旧库 `postgres` 未改、保留回退。
- **Q3**：公开页只读（数据新鲜度、缺口、字段口径/血缘），不暴露连接/用户信息；管理端操作仍受超管/资产编辑者权限约束。
- **Q4**：变体先经用户确认，再动页面代码；首页布局与文案结构已确认，不参与重选。
- **Q5**：`bp_mvi_daily` / 研究证据表只用于后台研究；发布须经用户审阅证据并进入 `bp_mvi_published`。
