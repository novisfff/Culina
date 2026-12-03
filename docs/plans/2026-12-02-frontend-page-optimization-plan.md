# Culina 前端页面全面优化落地计划（多 PR 分步实施版）

> **状态**：进行中（`PR-FE-01` #173、`PR-FE-02` #177、`PR-FE-03` #187、`PR-FE-04` #189、`PR-FE-05` #192、`PR-FE-06` #194 已合入；`PR-FE-08` 已完成开发、自动化验证与多视口视觉自检，待用户手测验收；`PR-FE-07` 按约定等待 AI 重构落地后推进）
> **基线提交**：`503123b9`（`main`） · **开发工作区**：`.worktrees/frontend-page-optimization`（分支 `feature/frontend-page-optimization` 或按每 PR 从最新 `main` 切分短分支）
> **规范依据**：[frontend-code-standards.md](../frontend-code-standards.md)、`frontend-ui-style`（含 `visual-system.md` / `component-patterns.md` / `responsive-and-overlays.md` / `ai-draft-patterns.md`）、`frontend-ui-engineering`、`frontend-code-audit`

---

## 一、背景、目标与边界

### 1.1 背景与核心痛点

基于 `main`（`503123b9`）全前端只读审计，当前前端（539 个生产 TS/TSX、74,993 行 CSS）已完成业务闭环，但因多轮改版叠加出现三类结构性失衡：

1. **直接影响用户的 P1 功能与显示缺陷**：如 AI 非批准草稿误报“已完成”、快速记餐 6 天前显示“今天”、计划编辑 UTC+8 日期左移 1 天、历史页“记一餐”关闭后假死、手机采购抽屉 `z-index: 76` 被底栏遮挡、手机食材详情指标消失、桌面库存「食物」筛选泄漏、模型用量 `<input type="month">` 在 Safari/Firefox 锁死、多个查询报错伪装空态及搜索失败永久转圈。
2. **移动优先与平板（768–1023px）体验退化**：全站 5 个核心工作台桌面/移动整树双挂载（发现页三树同挂）、手机端多处触控热区缩至 `14–40px`、AI 与做菜顶栏缺安全区、营销感大 Hero 与 `vw` 视口字号挤占首屏、62 处非规范断点导致平板竖屏布局断层。
3. **视觉漂移与 CSS 巨量技术债**：全站实心品牌橙按钮泛滥（一屏 6–12 个）、74,993 行 CSS 中含 **648 处 `!important`**、**1,154 个未引用死选择器**、**76 处重复选择器**、**50 处 token 门禁命中**（`13px/17px/rgba(0,0,0)`），且 [style-contract.mjs](../../frontend/scripts/style-contract.mjs) 已有 4 项治理棘轮在 `main` 上超标。

### 1.2 目标

- **体验真实可靠**：清零全部已识别 P1 交互/显示/状态真实性缺陷，确保 loading、empty、error、stale、busy 与危险确认完整可理解。
- **真·移动优先与平板可用**：统一 `767 / 1023 / 1024px` 三层设备断点，所有手机/平板独立热区达到 `>=44px`（高频控件 `48px`），补齐安全区与软键盘适配，消除全部工作台双树挂载。
- **回归温暖家庭厨房视觉**：收敛全站主 CTA 数量（单页/单容器至多 1 个最强品牌橙）、统一 `4/3` 主图比例与 canonical token、去除企业后台腔/营销大 Hero/强毛玻璃/违规缩放动画。
- **净减法瘦身**：每个 PR 同步删除对应域的死组件、死样式与 `!important`，显著降低 CSS 体积并让 `style-contract.mjs` 全部棘轮回归绿灯。

### 1.3 范围与非目标（与系统整改方案 M5 的边界）

本计划聚焦**纯前端页面体验、视觉规范、响应式与前端工程减债**，**零后端接口破坏、零数据库迁移**，可立即独立于后端架构整改推进：

- **纳入本计划（并提前交付 M5 部分前端目标）**：各工作台单树渲染（对应 M5-01）、非阻塞首屏壳层呈现（M5-02a 前半）、移动端功能补齐（手机吃什么周计划、AI 端侧对齐）、死代码/死 CSS 清理与 `{ c: any }` 清理。
- **明确非目标（留待 [2026-11-30-system-architecture-overhaul-plan.md](./2026-11-30-system-architecture-overhaul-plan.md) 对应里程碑协同后端推进）**：
  - 后端分页接口改造与前端无限滚动/分页切换（依赖 M2-06）。
  - 后端统一库存模型改造（依赖 M2-01~03）或裁撤重计费子系统（依赖 M4-01/D4）。
  - Service Worker 真离线缓存 `sw.js`（M5-04）与全站 URL History 路由重写（M5-03）。
  - 修改后端 API 契约、新增数据库字段或重构后端 AI Skill/Runtime。

---

## 二、多 PR 拆分总览与执行纪律

### 2.1 拆分原则与依赖图

按**“底座先行 → 核心业务域逐页收口 → 家庭/用量/全站治理收官”**拆为 **8 个可控 PR（`PR-FE-01` ~ `PR-FE-08`）**。每个 PR 聚焦单个清晰业务域，避免跨全站大爆炸改动，也不拆成过度琐碎的微 PR；每个 PR 均包含**功能修复 + 移动/平板优化 + 同域 CSS 瘦身**，做到“单 PR 可独立审计、单 PR 可完整手测、合入即见效”。

```mermaid
flowchart TD
    FE01["PR-FE-01: 全局底座、壳层、登录与全局搜索"]
    FE02["PR-FE-02: 首页体验重构与单树瘦身"]
    FE03["PR-FE-03: 吃什么发现页、食物详情与周计划"]
    FE04["PR-FE-04: 菜谱编辑、烹饪模式与小灶助手"]
    FE05["PR-FE-05: 餐食记录、快速记一餐与照片灯箱"]
    FE06["PR-FE-06: 食材、库存、盘点与购物清单"]
    FE07["PR-FE-07: AI 助手工作区状态真实性与大瘦身"]
    FE08["PR-FE-08: 家庭/模型用量/AI 服务与全站治理收官"]

    FE01 --> FE02
    FE01 --> FE03
    FE03 --> FE04
    FE01 --> FE05
    FE01 --> FE06
    FE01 --> FE07
    FE01 --> FE08
    FE02 --> FE08
    FE04 --> FE08
    FE05 --> FE08
    FE06 --> FE08
    FE07 --> FE08
```

### 2.2 总进度跟踪表（8 个 PR）

| 编号 | 建议分支名 | 核心主题 | 关键交付与净减法 | 依赖 | 状态 |
| --- | --- | --- | --- | --- | --- |
| **PR-FE-01** | `fe/pr-01-shell-login-search` | 全局底座、应用壳、登录与全局搜索 | 移除阻塞 Google Fonts、非阻塞首屏壳、`QueryClient` 默认缓存策略、移动顶栏 44px、全局搜索错误态/键盘/焦点陷阱、登录页体验、收口 `00-ui-kit.css` 按钮 `!important` | 无（最先做） | `[x] 已合入 (#173)` |
| **PR-FE-02** | `fe/pr-02-home-dashboard` | 首页体验重构、单树渲染与样式瘦身 | 单树挂载 + ARIA ID 修复、非菜谱卡重复按钮修复、推荐/周历失败与陈旧态、手机去大 Hero + 紧急项前置 + 2×2 统计、平板 2 列/2×2、清理 137 死选择器与 183 重复块 | `PR-FE-01` | `[x] 已合入 (#177)` |
| **PR-FE-03** | `fe/pr-03-eat-food-plan` | 吃什么发现页、食物详情与周计划 | 修 2 处日期错乱 Bug、修详情过期绿标/刷新丢草稿/桌面遮罩错位、补齐手机周计划入口与纵向食物流、单树挂载、修备齐度漏依赖与搜索卡死、清 `{ c: any }` 与食物死 CSS | `PR-FE-01` | `[x] 已合入 (#187)` |
| **PR-FE-04** | `fe/pr-04-recipe-cook-mode` | 菜谱编辑、沉浸烹饪模式与小灶助手 | 修编辑保存报错隐藏与 `<1024px` 落底、补做菜顶栏安全区/`+30秒`/关键要点/44px 热区、合重复退出、精简完成向导并修合并文案、清 ~1,000 行死语音代码与 92 `!important` | `PR-FE-03` | `[x] 已合入 (#189)` |
| **PR-FE-05** | `fe/pr-05-meal-logs-composer` | 餐食记录、快速记一餐与照片灯箱 | 修“记一餐”关闭假死与默认餐次、修复盘保存报错/上传锁/缩略图/假按钮、修 `meal-responsive.css` 层级覆盖（全紫/无分割线）、升级多图灯箱与安全区、清 550+ 死样式与 8 处黑阴影 | `PR-FE-01` | `[x] 已合入 (#192)` |
| **PR-FE-06** | `fe/pr-06-ingredients-inventory` | 食材、库存、盘点与购物清单 | 修手机采购抽屉 `z-index: 76` 遮挡与详情指标消失、修桌面 Toast `z-index: 80`、修库存「食物」筛选泄漏与搜索卡死、补全双端采购 CRUD 与删除确认、修后台刷新丢草稿、清 175 `!important` 与死 CSS | `PR-FE-01` | `[x] 已合入 (#194)` |
| **PR-FE-07** | `fe/pr-07-ai-workspace` | AI 助手工作区状态真实性与样式瘦身 | 修复全部非批准态草稿误导文案、迁 2 个裸样式特化编辑器入 `draft-ui/`、单树挂载与端侧对齐、修移动顶栏安全区/32px 撤销/吸底失效、止 N+1 请求风暴、修 Markdown 代码块与表格、清 152 `!important`/46 死类/15 死文件 | `PR-FE-01`（待 AI 重构落地后推进） | `[ ] 暂缓（待 AI 重构）` |
| **PR-FE-08** | `fe/pr-08-family-usage-governance` | 家庭/模型用量/AI 服务优化与全站治理收官 | 修 `<input type="month">` 锁死、补 Owner 请求明细归属列、修搜索更换死卡片与配置检查明细、修 36px 返回键与手机 2 列挤压、`02-family-settings.css` 迁出首屏清 122 `!important`、清 68 死类、治理基线收紧 | `PR-FE-01` | `[~] 待手测验收` |

### 2.3 每个 PR 的强制 4 步合入闸门（开发 → 自动化 → 审计 → 手测）

> [!IMPORTANT]
> **严格遵循“未审计、未手测不合并”原则**。每个 PR 必须依次通过以下 4 道关口，方可合并到 `main`：

1. **Step 1 · 范围开发与净减法检查**
   - 仅从最新 `main` 切出当前 PR 分支，严禁跨 PR 夹带无关页面改动。
   - 对照本 PR 的「改动清单」与「删除清单」逐项完成，新增/修改交互逻辑同步补齐或更新 Vitest 单测（测用户行为与可见状态，不堆砌纯 class 断言）。
2. **Step 2 · 自动化门禁全绿**
   - 定向 Vitest（覆盖本 PR 修改的所有页面/hooks/model）。
   - `npm run frontend:typecheck` 与 `npm --prefix frontend run check:style-tokens`（确认无新增漂移，并人工审阅报告）。
   - `node frontend/scripts/style-contract.mjs` 与 `node frontend/scripts/css-layer-contract.mjs`（确认本域 `!important`、死选择器、重复选择器指标只降不升）。
   - 涉及路由/壳层/构建预算或关键路径时，补跑 `npm run frontend:build` 与 `npm run frontend:e2e:p0`（以及 `git diff --check`）。
3. **Step 3 · 独立代码与视觉审计**
   - 以 `frontend-code-audit` + `frontend-ui-style` 对本 PR 的 `git diff main...HEAD` 做只读审计：核查职责边界、query/缓存隔离、并发/失败态、单主 CTA、canonical token、热区、无障碍与删除清单兑现度。
   - **所有 P0/P1 审计发现清零**，P2 发现修复或记录明确原因后进入手测。
4. **Step 4 · 真实多视口手测验收**
   - 启动本地前后端（或真实联调环境），按本 PR 专属「合并前手测清单」逐项勾选验证。
   - **必测视口矩阵**：手机 `375×812` / `390×844`（开启触控模拟与长中文内容）、平板竖屏 `768×1024`、平板横屏 `1024×768`、桌面 `1440×900`；涉及 iOS 安全区或软键盘的 PR（`PR-FE-01/04/05/06/07`）额外在真机 Safari/PWA 或模拟安全区下抽测。
   - 手测全部通过并记录结果到 PR 描述后合并，同步勾选本文档 2.2 进度表。

### 2.4 开工前一次性环境准备

在执行 `PR-FE-01` 前，在 worktree 根目录完成基础依赖初始化：

```bash
cd /Users/zyf/IdeaProjects/Culina/.worktrees/frontend-page-optimization
npm run frontend:install
npm run frontend:typecheck
npm --prefix frontend run check:style-tokens
node frontend/scripts/style-contract.mjs
```

> **提示**：由于主仓库中存在 `FoundationLegacyStylesUsage.test.ts`、`RecipeLegacyStylesUsage.test.ts`、`AiLegacyStylesUsage.test.ts`、`MealLogWorkspaceUsage.test.ts` 等样式契约测试，以及 `scripts/bundle-budgets.json` 和 `scripts/style-token-drift-baseline.json`，在各 PR 清理旧样式或重排文件时，**须同步检查对应测试并只在明确收口旧基线时下调（绝不放宽）门禁基线**。

---

## 三、PR-FE-01｜全局底座、应用壳、登录与全局搜索优化

### 3.1 目标与边界

- **目标**：夯实全站加载速度、字体可用性、全局导航触控热区、登录体验与全局搜索可用性，清掉 `ui-kit` / `shell` 层最影响全站的样式覆盖障碍，为后续 7 个业务域 PR 铺平道路。
- **非目标**：不重构 `App.tsx` 内部各业务域的 `routeContext` 业务归属（留给各域 PR 逐步下沉）、不改动各业务域主体页面布局、暂不搬移 `02-family-settings.css`（待 `PR-FE-08` 迁移 `ImageComposer` 后移出）。

### 3.2 详细改动清单

#### A. P1 功能与可用性修复
1. **全局搜索补齐错误态、键盘导航与焦点生命周期** — [GlobalSearchOverlay.tsx](../../frontend/src/features/search/GlobalSearchOverlay.tsx#L97-L185)
   - 处理 `searchQuery.isError`：展示 `StateBlock status="error"`（说明“搜索暂时失败，请稍后重试”）并提供「重试」按钮，避免请求失败后浮层无声塌缩。
   - 接入 `useOverlayFocusLifecycle`（焦点陷阱 + 关闭后焦点恢复至触发按钮）；增加 `ArrowUp / ArrowDown / Enter` 高亮并打开结果项；将结果列表语义修正为 `role="listbox"` + `role="option"`（或 `<ul><li>` 包裹 `<button>`）。
2. **首屏非阻塞加载与 React Query 合理默认缓存策略** — [App.tsx](../../frontend/src/App.tsx#L782-L790)、[useAppWorkspaceQueries.ts](../../frontend/src/app/useAppWorkspaceQueries.ts#L25)、[main.tsx](../../frontend/src/main.tsx#L39)
   - `App.tsx` 首屏仅在 `authInitializing || shell.familyQuery.isLoading || shell.membersQuery.isLoading` 时展示全局启动页，其余业务查询交由各工作区局部 loading / 骨架屏承接，消除 11–12 路并行慢查询锁死整站导航。
   - 在 `main.tsx` 为 `QueryClient` 配置合理的 `defaultOptions.queries`（如 `staleTime: 30_000`、`retry: 1`、`refetchOnWindowFocus: false` 或按需在关键协同查询开启），避免切窗口即全量 refetch 引发抖动与草稿丢失。

#### B. 体验、字体与响应式升级
3. **消除中国网络 Google Fonts 首屏阻塞** — [00-foundation.css](../../frontend/src/styles/00-foundation.css#L1)、[index.html](../../frontend/index.html#L6)
   - 移除 `00-foundation.css:1` 的外链 `@import url('https://fonts.googleapis.com/...')`，改用系统优先暖体字体栈（`'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', 'Noto Sans SC', sans-serif`）或本地自托管轻量字体文件（如确需品牌字体）。
   - 将 `index.html:6` 的 `<meta name="theme-color" content="#f28f60" />` 校准为 canonical `--bg`（`#FAF8F5`）。
4. **登录页基础表单体验与无障碍完善** — [LoginScreen.tsx](../../frontend/src/components/LoginScreen.tsx#L27-L69)、[legacy-primitives.css](../../frontend/src/styles/legacy-primitives.css#L35-L42)
   - 为用户名/密码框补充 `autoComplete="username"` / `"current-password"`、`required`、前端空值提示与密码显隐切换按钮（`aria-label` 清晰、`44px` 命中区）。
   - 提交按钮补充 `aria-busy={isLoading}`，错误提示增加 `role="alert"` 并改用 `var(--danger)`；`.login-card h1` 改用 canonical `--text-display`（桌面）/ `--text-2xl`（手机），移除 `4vw` 视口字号。
5. **全站壳层触控热区、通知无障碍与导航收口** — [AppShell.tsx](../../frontend/src/app/AppShell.tsx#L243-L246)、[shell.css](../../frontend/src/styles/shell.css#L246-L434)、[shell-responsive.css](../../frontend/src/styles/shell-responsive.css#L69-L225)、[compatibility-responsive.css](../../frontend/src/styles/compatibility-responsive.css#L137-L155)
   - 移除 `AppNotificationCenter` 整个 `role="dialog"` 上的 `aria-live="polite"`（改为仅状态摘要区按需播报）；检查桌面 sidebar 通知浮层在平板 `768–1023px` 不被裁切。
   - `.sidebar-toggle` 尺寸由 `24×24px` 提升至 `36px`（桌面 compact 工具）或 `44px` 命中区，移除 hover `scale(1.05)`；`.sidebar-family-meta-active` 改用 canonical `--success` / `--success-soft`，移除无限循环 `sidebar-pulse` 动画。
   - [compatibility-responsive.css](../../frontend/src/styles/compatibility-responsive.css#L137-L154) 全站移动端顶栏操作按钮统一从 `38×38px` 提升至 `44×44px` 命中区（视觉图标收口至 `20px`、`var(--text)`），一次性修好所有业务页移动顶栏热区。

#### C. 视觉漂移与底层 CSS 减债
6. **全局搜索与基础层视觉对齐** — [09-global-search.css](../../frontend/src/styles/09-global-search.css#L15-L308)、[00-ui-kit.css](../../frontend/src/styles/00-ui-kit.css#L1655-L1760)、[legacy-primitives.css](../../frontend/src/styles/legacy-primitives.css#L10-L24)
   - 全局搜索：backdrop 改用 `var(--overlay-backdrop)`，面板收口为 `--radius-lg (28px)`、`--shadow-lg`、`--surface-2`（去除 `blur(24px)` 强毛玻璃与 `0 30px 80px` 重阴影），清除键提至 `44px`，断点由 `720px` 对齐 `767px`，实体色收敛至 canonical 语义 token。
   - 移除 `legacy-primitives.css` 全局 `.card/.login-card/.workspace-modal/.workspace-drawer` 上无意义的 `backdrop-filter: blur(10px)`（降低全站 GPU 合成开销）。
   - 清理 `00-ui-kit.css:1655-1760` 中弹层 footer 按钮的硬编码渐变、硬编码 hex（`#5c4330`/`#b84538`）、`transition: all` 与大段 `!important`（统一走 `--brand-button-bg` / `--accent-strong` / `--danger`），将 `900px` / `1099px` 断点对齐 canonical 层级，并移除 `00-ui-kit.css:1989` 处的 `rgba(0, 0, 0, 0.08)`。

### 3.3 删除清单
- 删除 `00-foundation.css` 的 Google Fonts 外部 `@import`。
- 删除 `shell-responsive.css:69-192` 与 `:200-224` 对 `.mobile-bottom-nav` 的重复定义块。
- 删除 `shell.css` 无限循环 `@keyframes sidebar-pulse` 与 `legacy-primitives.css` 的 `.page-glow` / 全站 `.card` 毛玻璃滤镜。
- 删除 `00-ui-kit.css` 中至少 40+ 处冗余 `!important` 与硬编码按钮渐变。

### 3.4 自动化验证与审计重点
- **命令**：
  - `npm --prefix frontend test -- src/app/AppShell.test.tsx src/app/AppOverlayHost.test.tsx src/components/ui-kit/`
  - `npm run frontend:typecheck`
  - `npm --prefix frontend run check:style-tokens`
  - `node frontend/scripts/style-contract.mjs && node frontend/scripts/css-layer-contract.mjs`
  - `npm run frontend:build`
- **审计重点**：确认非阻塞首屏不会导致未就绪数据渲染出误导性“空状态”（重点核对 `Home` / `Ingredients` / `Eat` 在 `family` 已就绪但业务 query 仍在加载时的过渡态）；确认清除 `00-ui-kit.css` `!important` 后各业务弹窗 footer 按钮样式未被旧 CSS 反向覆盖；确认 `FoundationLegacyStylesUsage.test.ts` 与 bundle budget 通过。

### 3.5 合并前手测清单
- [ ] **登录页（390×844 & 1440×900）**：空提交弹出明确错误提示；密码显隐按钮可切换；密码管理器可识别 `username/current-password`；错密提示清晰可读；登录成功后快速进入壳层无长时间白屏锁死。
- [ ] **离线/弱网首屏（DevTools Slow 3G，1440×900 & 390×844）**：Network 面板确认**零 `fonts.googleapis.com` 请求**；进入主页后应用壳与导航立即出现，慢接口不再卡死全局 splash。
- [ ] **全局搜索（1440×900 & 390×844）**：输入关键词可用 `↑/↓/Enter` 选结果，`Esc` 关闭后焦点回到搜索按钮；用 DevTools 拦截 `/api/search` 返回 500，浮层明确展示错误态与「重试」按钮且点击重试可恢复。
- [ ] **全局壳层与通知（375×812、768×1024、1440×900）**：移动顶栏搜索/通知按钮点击热区舒适无误触；桌面侧栏折叠/展开正常无缩放闪烁；通知浮层在平板竖屏不被侧栏截断；底部导航悬浮正常、软键盘弹起时自动隐藏。

---

## 四、PR-FE-02｜首页（Home）体验重构、单树渲染与样式瘦身

### 4.1 目标与边界
- **目标**：把首页还原为“今日任务工作台”，修齐推荐/周历/待处理三大核心模块的 P1 缺陷，实现桌面/移动单树挂载，彻底改善手机首屏占比与平板竖屏可读性，大瘦身 6,690 行首页 CSS。
- **非目标**：不改后端 `/api/food-recommendations` / `/api/food-plan` / `/api/activity-highlights` 接口字段；不改动首页之外工作区的样式。

### 4.2 详细改动清单

#### A. P1 缺陷修复
1. **单树条件渲染 + ARIA ID 唯一化 + 语义 `<h1>`** — [HomeDashboard.tsx](../../frontend/src/features/home/HomeDashboard.tsx#L591-L1031)、[HomeRequiredActions.tsx](../../frontend/src/features/home/HomeRequiredActions.tsx#L72-L76)、[HomeHighlightTimeline.tsx](../../frontend/src/features/home/HomeHighlightTimeline.tsx#L28-L31)
   - 接入 `isPhoneViewport` 条件渲染 `<HomeMobileDashboard>` 或桌面 `<main className="dashboard-page">`，消除双树挂载及桌面偷载手机 Hero 图。
   - `HomeRequiredActions`、`HomeHighlightTimeline` 改用 `useId()`；桌面 `PageHeader` 渲染语义 `<h1>首页</h1>`（样式维持 `--text-2xl`）。
2. **修复非菜谱推荐卡重复按钮** — [HomeDashboard.tsx](../../frontend/src/features/home/HomeDashboard.tsx#L936-L988)、[HomeMobileDashboard.tsx](../../frontend/src/features/home/HomeMobileDashboard.tsx#L90-L116)
   - 非菜谱推荐食物卡左侧主操作改为直接触发 `openCompactRecord`（「记录吃了」），右侧日历图标按钮保留「加入餐食计划」，彻底消除两个完全相同功能的按钮并打通快捷记录路径。
3. **补齐“今天吃什么”与“这周怎么吃”的真实 Loading / Error / Stale 状态** — [useFoodPlanQueries.ts](../../frontend/src/app/useFoodPlanQueries.ts#L10-L27)、[AppWorkspaceRouteComposition.tsx](../../frontend/src/app/AppWorkspaceRouteComposition.tsx#L61-L136)、[HomeCompactCalendar.tsx](../../frontend/src/features/home/HomeCompactCalendar.tsx#L33-L55)
   - 参照 `HomeHighlightTimeline` 契约透传推荐与周历的 `phase / hasRefreshError / isPlaceholderData / onRetry`；切周加载中展示轻量加载态而非闪空；接口报错展示 `StateBlock status="error"` + 「重试」按钮，刷新失败保留旧数据并提示陈旧。
4. **修复计划详情完成/记录未等待候选餐加载** — [HomeDashboardDialogs.tsx](../../frontend/src/features/home/HomeDashboardDialogs.tsx#L154-L252)
   - 接入 `canSubmitWithCandidateResolution`，候选餐 `isFetching` 时禁用确认按钮，`isError` 时展示错误与重试入口。
5. **修复手机推荐卡键盘嵌套误触发** — [HomeMobileDashboard.tsx](../../frontend/src/features/home/HomeMobileDashboard.tsx#L51-L118)
   - 拆掉 `<article role="button">` 嵌套 `<button>` 结构（改为标题/封面独立触发按钮 + 底部独立动作区）。

#### B. 移动优先与平板体验升级
6. **重构手机端首屏信息架构与任务优先级** — [HomeMobileDashboard.tsx](../../frontend/src/features/home/HomeMobileDashboard.tsx#L186-L333)、[home-responsive.css](../../frontend/src/styles/home-responsive.css#L767-L1827)
   - 将 348px 大插画 Hero 收敛为紧凑温暖家庭顶栏（去掉营销大屏占位，“新增食材”降级为次级快捷入口），把首屏留给核心任务。
   - 当存在过期/临期或紧急待采购项时，将「今天需要处理什么」自动前置到周历之前（无紧急项时保持安静摘要）。
   - 4 格统计条改为 `2×2` 紧凑摘要卡，移除全部 `vw` 视口字号改用 `--text-xl / --text-meta / --text-sm`；移动端点击周历日期时自动展开当日餐次安排，减少二次点击。
7. **修复平板（768–1023px）拥挤、热区不足与媒体查询顺序错误** — [01-home-dashboard.css](../../frontend/src/styles/01-home-dashboard.css#L2110-L4261)、[home-responsive.css](../../frontend/src/styles/home-responsive.css#L1678-L2374)
   - 768–1023px 推荐区改为 2 列网格（禁止把第 2、3 张推荐卡藏进无提示横向滚动），周历餐次改为 `2×2` 网格避免每列仅容 3 字。
   - 统一唯一恢复按钮 `.home-highlight-refresh-warning`、周历餐次项（原 `28px`）、“整周餐食计划”（原 `32px`）、区块头按钮与卡片操作至桌面 `44px` / 移动平板 `44–48px`。
   - 纠正 `home-responsive.css` 中 `max-width: 360px` / `380px` 写在 `max-width: 767px` 之前的倒置顺序。

#### C. 视觉层级、工程性能与 CSS 减债
8. **收敛单主 CTA、统计卡语义、封面比例与周历层级** — [HomeDashboard.tsx](../../frontend/src/features/home/HomeDashboard.tsx#L878-L997)
   - 页面级仅保留 1 处最强品牌橙 CTA（有紧急处理项时聚焦首位紧急处理，否则聚焦推荐区主动作），其余并列卡片操作降为次级暖底/描边按钮；周历标题图标底改为 `--accent-soft / --accent-strong`。
   - 可直达统计卡改为真实 `<button>` 跳转（如待采购→食材采购、需处理→库存优先、本周餐食→滚动/展开周历），不可点击卡彻底移除 `:hover` 变框。
   - 推荐卡主图统一 `aspect-ratio: 4 / 3`、标题允许 2 行截断；拍平周历内层多余边框，从 4 层嵌套减至 2 层；`HomeInventoryFeedback` 嵌入区块内容区保留标题与「核对库存」按钮，重试时显示明确 loading 态；统一空态为 `StateBlock`，桌面补齐表单提交 `busy` 与弹层就近报错，统一使用 `businessDateKey`。
9. **拆解 `HomeDashboard.tsx` 与缓存 `useAppHomeViewModel`** — [HomeDashboard.tsx](../../frontend/src/features/home/HomeDashboard.tsx#L188-L574)、[useAppHomeViewModel.ts](../../frontend/src/app/useAppHomeViewModel.ts#L70-L214)
   - 抽离 `useHomeQuickRecordState.ts`（减少 `HomeDashboard.tsx` ~380 行）；为 `useAppHomeViewModel` 补齐 `useMemo` 并在非首页路由短路非侧栏派生计算，消除 `window.resize` 监听抖动。
10. **首页 CSS 深度清理** — [01-home-dashboard.css](../../frontend/src/styles/01-home-dashboard.css)、[home-responsive.css](../../frontend/src/styles/home-responsive.css)
    - 清理 `137` 条死选择器、`183` 处重复覆盖、失效变量 `var(--tap-large)`、自定义 `--home-ink/muted/faint`、3 处 `13px` 圆角、`scale(1.03)/scale(0.985)` 缩放动画、非规范弹窗覆写（`580/600px` 宽、`22/24px` 圆角）以及越权修改 `.sidebar-shell` / `.app-shell` 的跨层选择器；收敛全部断点至 `767 / 1023 / 1024px`。

### 4.3 删除清单
- 删除已无入口的 `homeMealDetail` 弹窗（[HomeDashboardDialogs.tsx](../../frontend/src/features/home/HomeDashboardDialogs.tsx#L383-L468)）与 `homeRestock*` 死状态链。
- 删除 `HomeDashboard.tsx` 13 个未使用 props（`homeInventoryActionGroups` 等）及宽泛 `unknown[]`。
- 删除 `01-home-dashboard.css` 与 `home-responsive.css` 中三代历史死样式（目标削减 40%–50% 行数，约 2,500–3,200 行）。

### 4.4 自动化验证与审计重点
- **命令**：
  - `npm --prefix frontend test -- src/features/home/ src/app/useAppHome*.test.ts`
  - `npm run frontend:typecheck && npm --prefix frontend run check:style-tokens`
  - `node frontend/scripts/style-contract.mjs && node frontend/scripts/dead-selectors.mjs`
  - `npm run frontend:e2e:p0`（首页关键路径）
- **审计重点**：确认单树挂载后 DOM 中只有一个 `<h1>`、无重复 `aria-labelledby` ID；确认 `home-responsive.css` `13px` 命中清零（3 → 0）；确认切周请求慢响应/失败时不再闪空。

### 4.5 合并前手测清单
- [ ] **手机（375×812 & 390×844）**：首屏不出现超大插画挤占；有过期/待买项时优先可见；2×2 统计卡文案完整无截断；点选周历任意日期一次展开当日餐次；非菜谱推荐卡左键直接「记录吃了」、右键「加入计划」互不重复。
- [ ] **平板（768×1024 竖屏 & 1024×768 横屏）**：推荐区呈 2 列无隐藏横滑；周历餐次呈 2×2 完整显示菜名；所有按钮与恢复条点击热区 >=44px。
- [ ] **桌面（1440×900）**：整页主次 CTA 层次清晰（不再满屏橙块）；点击统计卡可正确跳转；切上一周/下一周无闪烁；用 DevTools 模拟推荐接口与周历接口 500，各自显示局部错误态与「重试」且不清空其余卡片。
- [ ] **计划详情完成**：打开未记录计划点「记录已吃」，弱网下候选餐加载完成前按钮禁用，不产生重复餐食记录。

---

## 五、PR-FE-03｜吃什么发现页、食物详情与周计划（Eat / Food / Plan）

### 5.1 目标与边界
- **目标**：彻底修掉发现页/计划页两处日期错乱与过期色标 Bug，补齐手机端「吃什么」缺失的周计划与纵向浏览体验，消除三树同挂、搜索卡死与 `{ c: any }` 透传袋，清掉食物域死 CSS 与 35 `!important`。
- **非目标**：本 PR 不改动 `RecipeCookView` / `CookingAssistantPanel` / `RecipeCookFinishDialog` / `RecipeEditorView`（归入紧随其后的 `PR-FE-04`），仅保持入口 props 契约稳定。

### 5.2 详细改动清单

#### A. P1 缺陷修复
1. **修复两处高危日期错乱 Bug**
   - [FoodQuickMealDialog.tsx](../../frontend/src/components/foods/FoodQuickMealDialog.tsx#L113-L116)：停止按数组下标 `index === 0/1` 硬编码“今天/明天”，改为按 `dateKey` 比对 `todayDate`（复用 `lib/date.ts` 相对日期文案），修复 6 天前误显“今天”。
   - [FoodPlanDetailModal.tsx](../../frontend/src/components/foods/FoodPlanDetailModal.tsx#L49-L54)：删除局部 `addDateDays`，改用 `lib/date.ts` 的 `addDateKeyDays` / `createFoodPlanDateOptions`，修复 UTC+8 编辑计划日期全员左移 1 天。
2. **修复桌面 Eat 弹层挤偏背景、刷新丢草稿与静默失败**
   - [12-eat-workspace.css](../../frontend/src/styles/12-eat-workspace.css#L159-L167)：移除 `:not(:has(.eat-task-body-overlay-root))` 误判，避免打开 fixed 弹层时背景食物库突然收缩半宽。
   - [EatFoodTaskBody.tsx](../../frontend/src/features/eat/taskBodies/EatFoodTaskBody.tsx#L177-L267)：为 `handleSubmitPlan` 补齐 `try/catch` 错误展示；编辑态（`isEditing === true`）下不因同 `food.id` 后台 `updated_at` 刷新重置表单（改为提示陈旧）。
   - [EatWorkspace.tsx](../../frontend/src/features/eat/EatWorkspace.tsx#L203-L230)：为 `load-error` 补齐真实「重试」按钮。
3. **修复详情页过期错显绿标 + 计划删除补齐 `ConfirmDialog`**
   - [FoodDetailDrawer.tsx](../../frontend/src/components/foods/FoodDetailDrawer.tsx#L184-L435)：精简重复渲染的外食/成品信息区块；第 406 行传入真实 `props.expiry` 判定 `danger / warning / success`（修复已过期食物错显绿色）；修复缺失字段传空串不显 `warning`；手机端保留 sticky footer 主操作。
   - [FoodPlanDetailModal.tsx](../../frontend/src/components/foods/FoodPlanDetailModal.tsx#L98-L131) & [EatPlanTaskBody.tsx](../../frontend/src/features/eat/taskBodies/EatPlanTaskBody.tsx#L368-L376)：删除餐食计划接入 `ConfirmDialog`（明确对象与不可逆后果，默认焦点不落危险按钮）。
4. **修复发现页数据响应与搜索卡死**
   - [useFoodWorkspaceData.ts](../../frontend/src/components/foods/useFoodWorkspaceData.ts#L72-L88)：`useMemo` 补入 `args.inventoryStates` 依赖，库存状态变更后立即刷新菜谱备齐度与缺料预览。
   - [useFoodWorkspaceSearch.ts](../../frontend/src/components/foods/useFoodWorkspaceSearch.ts#L21-L48)：请求报错时结束 loading 并暴露 `error + retry`，避免搜索框永久转圈；`FoodWorkspace.tsx:834-836` 透传真实 `foodsQuery` loading/error/retry 态。

#### B. 移动优先与平板体验升级
5. **手机端「吃什么」补齐周计划入口 + 改纵向食物流 + 修空库 CTA** — [FoodMobileView.tsx](../../frontend/src/components/foods/FoodMobileView.tsx#L70-L314)、[FoodPlanWeekMobilePage.tsx](../../frontend/src/components/foods/FoodPlanWeekMobilePage.tsx#L15-L54)、[food-responsive.css](../../frontend/src/styles/food-responsive.css#L612-L736)
   - 在 `FoodMobileView` 接入紧凑“本周计划摘要/入口”并真正绑定 `onOpenPlanDialog`；升级 `FoodPlanWeekMobilePage` 支持上下周切换、新增计划项与完成状态标记。
   - 将食物库由横向分页 2 列（内嵌横向 badge 滚动、单卡 155px 过窄）改为纵向 1 列（或宽松双列纵滚）卡片流，补齐卡片一致的「加入计划」路径。
   - 空库态按 `hasFoodFilters` 分流：无筛选时展示主 CTA「新增食物」，有筛选时展示「清空筛选」；手机端卡片/区块操作按钮统一提至 `44–48px`。
6. **修复平板（768–1023px）断层与第 4 项计划不可达** — [FoodPlanSurface.tsx](../../frontend/src/components/foods/FoodPlanSurface.tsx#L75-L150)、[06-food-workspace.css](../../frontend/src/styles/06-food-workspace.css#L3726-L5407)
   - 收敛十余处非规范断点（`901–1180 / 1199` 等）到 `767 / 1023 / 1024px`，消除 768–900px 竖屏空白断层。
   - 平板计划「另有 N 项」改为展开全部项（确保第 4 项及之后可达）并补充加餐快捷入口；平板/粗指针卡片操作与图标按钮提升至 `>=44px`。

#### C. 单树挂载、视觉收口与工程减债
7. **消除三树同挂、强类型替换 `any` 透传袋与 A11y/ui-kit 收敛**
   - [FoodDiscoverSurface.tsx](../../frontend/src/components/foods/FoodDiscoverSurface.tsx#L34-L35) 与 [FoodWorkspaceDiscoverDesktop.tsx](../../frontend/src/components/foods/FoodWorkspaceDiscoverDesktop.tsx#L91-L103)：按视口条件渲染单套视图（桌面 / 平板 / 手机三选一）。
   - 替换 [FoodWorkspaceOperationalOverlays.tsx](../../frontend/src/components/foods/FoodWorkspaceOperationalOverlays.tsx#L6) 的 `{ c: any }` 与 [FoodWorkspaceEditorSurface.tsx](../../frontend/src/components/foods/FoodWorkspaceEditorSurface.tsx#L4) 的 `{ context: any }` 为显式强类型接口；移除 `FoodWorkspace.tsx:669` render 期写 ref 与 `:850` 缺失目标误回退 `foods[0]`；移除子视图嵌套 `<main>` 与卡片 `<article role="button">` 内嵌 `<button>`；[EatWorkspace.tsx](../../frontend/src/features/eat/EatWorkspace.tsx#L65-L142) 桌面侧栏移除误标 `aria-modal="true"` 并复用焦点管理；`FoodEditorForm` 日期/数量单位/单选组迁移至 `ui-kit`（`DatePickerField`/`QuantityUnitField`/`OptionChipGroup`），为编辑关闭补齐未保存草稿确认。
8. **食物/吃什么视觉与 CSS 清理** — [06-food-workspace.css](../../frontend/src/styles/06-food-workspace.css)、[food-responsive.css](../../frontend/src/styles/food-responsive.css)、[12-eat-workspace.css](../../frontend/src/styles/12-eat-workspace.css)、[eat-responsive.css](../../frontend/src/styles/eat-responsive.css)
   - 食物列表卡主操作降级避免满屏实心橙；食物主图比例统一 `4 / 3`（替代 `1.45/1`、`1.75/1`、`2/1`）；清理 `06-food-workspace.css:3814` 的 `13px` 圆角、35 处 `!important`、55 处非标圆角与旧推荐条/库存条死样式；移除 `eat-responsive.css:19` 对 `home-dashboard-sheet-enter` 跨业务动画的依赖及 `FoodDetailDrawer.tsx:162` 跨业务类 `inventory-maintenance-chip`。

### 5.3 删除清单
- 删除 `FoodPlanDetailModal.tsx` 局部 `addDateDays`。
- 删除 `{ c: any }` / `{ context: any }` 透传袋与 `EatTaskBodies` 各子文件中 ~135 行重复未使用 import/helper。
- 删除 `06-food-workspace.css` & `food-responsive.css` 死样式（`.food-quick-strip`、`.food-recommendation-*`、`.mobile-food-stock-strip`、`.food-editor-map-*` 等）与 35 处 `!important`。

### 5.4 自动化验证与审计重点
- **命令**：
  - `npm --prefix frontend test -- src/features/eat/ src/components/foods/`
  - `npm run frontend:typecheck && npm --prefix frontend run check:style-tokens`
  - `node frontend/scripts/style-contract.mjs`
  - `npm run frontend:e2e:p0`
- **审计重点**：验证 UTC+8 边界日期（含 00:00–08:00 与跨月）下的快速记餐和计划修改；确认三树改单树后所有桌面/平板/手机测试仍通过；确认 `06-food-workspace.css:3814` `13px` 漂移归零。

### 5.5 合并前手测清单
- [ ] **日期核对（1440×900 & 390×844）**：点击食物「开始做」打开快记日期条，当天正确标“今天”而非 6 天前；打开本周某条计划点「修改」，7 天日期与星期完全对齐不偏 1 天。
- [ ] **手机吃什么（375×812 & 390×844）**：首页签内可直接查看并进入本周计划（可切周、新增计划）；食物库纵向流畅滚动无嵌套横滑冲突；新建空家庭进入空库看到「新增食物」主按钮；点进过期成品食物详情，到期卡显示红色 danger 而非绿色，底部主按钮随时可达。
- [ ] **平板（768×1024 & 1024×768）**：竖屏无布局错位/断层；同一餐次放 4 个计划项时全部可展开并点击打开。
- [ ] **桌面（1440×900）**：打开食物详情/计划详情弹层时背后列表不跳动收缩；删除计划弹出二次确认框；断网搜索食物停止转圈并出现错误重试提示。

---

## 六、PR-FE-04｜菜谱编辑、沉浸烹饪模式与小灶助手（Recipe & Cook）

### 6.1 目标与边界
- **目标**：把厨房高频使用的「沉浸式做菜 + 小灶助手 + 完成烹饪 + 做法编辑」打磨到单手/湿手友好、零信息丢失、零隐藏报错，并彻底清理 1,000 行死语音代码与 6,016 行菜谱 CSS 中的历史包袱。
- **非目标**：不改动后端烹饪助手 SSE/语音协议或菜谱写内核 API；不重新引入已下线的独立菜谱库导航 Tab。

### 6.2 详细改动清单

#### A. P1 缺陷修复
1. **修复做法编辑保存错误静默 + 移动/平板任务落底** — [EatRecipeTaskBody.tsx](../../frontend/src/features/eat/taskBodies/EatRecipeTaskBody.tsx#L190-L205)、[RecipeEditorView.tsx](../../frontend/src/components/recipes/RecipeEditorView.tsx#L603-L610)、[EatWorkspace.tsx](../../frontend/src/features/eat/EatWorkspace.tsx#L322-L470)
   - 将 `RecipeEditorView` 表单保存报错从 `{showAiDraftAction && ...}` 解耦，独立渲染在表单顶部或提交区附近（`StateBlock status="error"` + `role="alert"`）；修复 `EatRecipeTaskBody` 仅传自身场景标签导致无法选择已有家庭场景。
   - `<1024px` 时将 `ready-recipe` 任务纳入 `WorkspaceOverlayFrame` 或独立全屏任务视图，不再排在整个食物列表最底端。
2. **修复烹饪模式静默吞通知、破坏性重置缺确认与完成向导文案失实**
   - [EatCookTaskBody.tsx](../../frontend/src/features/eat/taskBodies/EatCookTaskBody.tsx#L186-L204)：接入真实 `useNotice` 展示缺料采购与烹饪失败提示，不再写死 `() => undefined`。
   - [RecipeCookView.tsx](../../frontend/src/components/recipes/RecipeCookView.tsx#L263-L276)：合并顶栏重复的「‹ 关闭」与「退出烹饪」为单一清晰退出入口；「重新开始」接入 `ConfirmDialog`。
   - [RecipeCookFinishDialog.tsx](../../frontend/src/components/recipes/RecipeCookFinishDialog.tsx#L331-L405)：第 4 步依据 `target.kind` 准确展示“将合并至已有餐食记录”或“将新建 1 条餐食记录”；补齐 `busy={isCooking}` 阻止提交中关闭；将 4 步向导精简为更顺手的 2 步（库存扣减+餐次日期一屏确认 → 可选反馈/评分，减少 5 连弹窗摩擦）并补齐份量清空的字段报错。

#### B. 厨房移动/平板高频体验升级
3. **修复做菜模式顶部安全区、恢复被隐藏的核心厨房功能与热区达标** — [recipe-responsive.css](../../frontend/src/styles/recipe-responsive.css#L336-L1133)、[03-recipe-workspace.css](../../frontend/src/styles/03-recipe-workspace.css#L3109-L4309)
   - 沉浸顶栏 `.recipe-cook-header` 补齐 `padding-top: max(10px, env(safe-area-inset-top, 0px))`。
   - 取消 CSS 对倒计时 `+30 秒` 按钮、每步“关键要点”（改为紧凑展示或可展开）与“全部步骤”总览 tab 的强行隐藏。
   - 全面拉齐热区：多计时器删除 `×`（原 `14×14px`）、新增 `+`（原 `26×26px`）、小灶头部播报/清除/关闭（原 `34×32px`）、退出烹饪（原 `32px`）、小灶输入与发送/语音（原 `36px`）全部达到 `>=44px` 命中区（高频输入与主按钮 `48px`）。
   - 优化悬浮小灶入口与底部「下一步」主按钮的互斥避让，不遮挡烹饪主 CTA；将 `RecipeCookView.tsx:467-495` 渲染 120 个 `<button>` 的自定义计时器网格替换为可访问的数字步进/双列选择控件。

#### C. 编辑器、A11y 与大规模死代码/CSS 减债
4. **菜谱编辑器与小灶无障碍打磨** — [RecipeEditorView.tsx](../../frontend/src/components/recipes/RecipeEditorView.tsx#L340-L658)、[CookingAssistantPanel.tsx](../../frontend/src/components/recipes/CookingAssistantPanel.tsx#L300-L508)、[RecipeShoppingDialog.tsx](../../frontend/src/components/recipes/RecipeShoppingDialog.tsx#L181-L210)、[RecipeDetailView.tsx](../../frontend/src/components/recipes/RecipeDetailView.tsx#L260-L299)
   - `RecipeEditorView`：合并重复的“回到食物/取消”按钮；为 `tips` 补齐 `maxLength={200}`；移除伪 `::` 拖拽符号或补齐真实上移/下移按钮；加入未保存草稿关闭确认。
   - `CookingAssistantPanel`：收起态增加 `inert` 防止键盘 Tab 进入隐藏控件；清除对话确认改用 `ConfirmDialog`；收窄 `aria-live="polite"` 仅用于最新状态而非整块流式区；补齐发送按钮 `aria-label` 并经 `resolveAssetUrl` 解析头像路径。
   - `RecipeShoppingDialog`：列表外 `useMemo` 预建 `availabilityMap`（消除 `O(N^2)` 计算），补齐 `+` 按钮 `aria-label`；`RecipeDetailView` 将 `created_by` 映射为成员昵称、缺料超 3 项补“等 N 项”、使用 `StatusBadge`。
   - 烹饪页区分步骤推进主按钮（唯一 primary）与计时器/小灶次级强调按钮，移除多实心橙抢视觉。
5. **菜谱 CSS 减债与规范对齐** — [03-recipe-workspace.css](../../frontend/src/styles/03-recipe-workspace.css)、[recipe-responsive.css](../../frontend/src/styles/recipe-responsive.css)
   - 清理 `recipe-responsive.css:17-272`（整段 256 行 0 引用 `.mobile-recipe-*`）及 `03-recipe-workspace.css` 中旧独立菜谱库与旧周计划表死样式；收敛 92 处 `!important`、76 处非标圆角、`16/10` 封面比例（→ `4/3`）、任意 `z-index: 230/520`（→ `--z-*`）与 8 处非规范断点（`600/680/900/1050/1199/1281px` → `767/1023/1024px`）。

### 6.3 删除清单
- 删除 0 引用死语音模块：[CookingVoiceControls.tsx](../../frontend/src/components/recipes/CookingVoiceControls.tsx)（107 行）、[useCookingRealtimeVoiceSession.ts](../../frontend/src/components/recipes/useCookingRealtimeVoiceSession.ts)（500 行 + 386 行单测）以及 `CookingAssistantPanel.tsx` 中从未触发的 `queueVoiceSend/pendingVoiceSend` 死分支。
- 删除 `recipe-responsive.css` 256 行 `.mobile-recipe-*` 与 `03-recipe-workspace.css` 旧独立菜谱库/周计划表死 CSS（同步更新 `RecipeLegacyStylesUsage.test.ts`）。

### 6.4 自动化验证与审计重点
- **命令**：
  - `npm --prefix frontend test -- src/components/recipes/ src/features/eat/`
  - `npm run frontend:typecheck && npm --prefix frontend run check:style-tokens`
  - `node frontend/scripts/style-contract.mjs`
  - `npm run frontend:e2e:p0`
- **审计重点**：确认删除死语音模块后零残留引用、烹饪会话 `localStorage` 恢复链路完整；确认合并完成向导后库存扣减预览、日期/餐次合并与 409 冲突处理完全保真；确认 `03-recipe-workspace.css` `!important` 显著下降。

### 6.5 合并前手测清单
- [ ] **手机做菜（375×812 & 390×844，模拟顶部安全区）**：进入沉浸做菜，顶栏不顶刘海、只有一个清晰退出键；单步能看到关键要点；开启多计时器，可点 `+30 秒`、新增/删除计时器不误触；「重新开始」弹出二次确认；打开小灶对话发送与清除确认可用，且收起小灶后不挡「下一步」。
- [ ] **平板做菜（768×1024 & 1024×768）**：步骤、用料勾选、计时器与小灶面板布局舒展，输入框高度 48px。
- [ ] **完成烹饪流程（桌面 & 手机）**：分别测试“新建餐食记录”与“合并到同日已有餐食”，最终确认摘要文字准确，提交期间不可误点遮罩关闭，完成后「查看这餐」正常跳转。
- [ ] **查看/编辑做法（390×844 & 1440×900）**：手机从首页/搜索跳入做法，直接全屏/抽屉呈现不再落到食物库最底端；模拟保存 409/422 报错，表单明确展示错误提示且保留编辑内容。

---

## 七、PR-FE-05｜餐食记录、快速记一餐与照片灯箱（Meals）

### 7.1 目标与边界
- **目标**：一次性修好餐食记录域的全部 P1 缺陷（“记一餐”按钮假死、复盘保存报错吞没、手机餐别变全紫与分割线消失、候选餐加载红框报错），升级多图照片灯箱与平板弹窗结构，清理 550+ 行死样式与 8 处黑色阴影。
- **非目标**：不改动后端 `/api/meal-logs` 与组合编辑 409 合并协议。

### 7.2 详细改动清单

#### A. P1 缺陷修复
1. **修复历史页“记一餐”关闭假死与默认餐次** — [EatMealTaskBodies.tsx](../../frontend/src/features/eat/taskBodies/EatMealTaskBodies.tsx#L316-L381)、[AppWorkspaceRouteComposition.tsx](../../frontend/src/app/AppWorkspaceRouteComposition.tsx#L326-L334)
   - `EatFreeMealComposerBody` 关闭时同步调用 `props.onClose()` 退出 `meal-create` 任务路由，彻底解决取消后再次点“记一餐”无响应。
   - 默认餐次由硬编码 `'dinner'` 改为调用 `mealTypeFromBusinessInstant()`。
2. **修复复盘补充弹窗（Enrichment）4 项核心缺陷** — [useMealEnrichmentState.ts](../../frontend/src/features/meals/useMealEnrichmentState.ts#L75-L118)、[MealEnrichmentModal.tsx](../../frontend/src/features/meals/MealEnrichmentModal.tsx#L44-L65)、[MealLogWorkspace.tsx](../../frontend/src/features/meals/MealLogWorkspace.tsx#L398-L408)、[MealLogEnrichment.tsx](../../frontend/src/features/meals/MealLogEnrichment.tsx#L450-L544)
   - `save()` 捕获非 409 错误写入 `saveError` 并通过 `role="alert"` 展示，增加 `isBusy` 防重锁。
   - 照片上传期间（`photoUploader.state.isGenerating`）同步锁定弹层 `busy` 与保存/关闭，防止丢图。
   - `MealLogWorkspace` 透传 `availableFoods={props.foods}` 恢复食物缩略图；无新增回调时隐藏不可点击的假按钮；修复备注 `<label>` 仅包裹字数计数导致读屏名称为 `"0/300"`；复盘照片网格改用 `resolveMediaUrl(photo, 'card')` + `srcSet` 不直拉原图。
3. **修复 `meal-responsive.css` 层级覆写破坏手机端餐食列表** — [meal-responsive.css](../../frontend/src/styles/meal-responsive.css#L13-L401)
   - 删除覆盖新版餐别语义色的硬编码紫色 `.mobile-log-record-meal`、旧 3 列 `.mobile-log-record-row` 及失效 `:last-child` 去底线规则；恢复早/午/晚/加餐语义色、2 列布局、`.mobile-log-record-block + .mobile-log-record-block` 分割线与统一 `16px` 页面左右边距。
   - 将手机端 `.mobile-log-hero h1` 从 `33–43px / 950` 收敛至规范 `--text-xl (24px) / 700`。
4. **修复 `MealComposer` 候选加载误报红框 + 补齐历史页失败/空态区分** — [EatMealTaskBodies.tsx](../../frontend/src/features/eat/taskBodies/EatMealTaskBodies.tsx#L370-L374)、[MealComposer.tsx](../../frontend/src/features/meals/MealComposer.tsx#L338-L342)、[MealLogWorkspace.tsx](../../frontend/src/features/meals/MealLogWorkspace.tsx#L296-L303)、[useMealComposerData.ts](../../frontend/src/features/meals/useMealComposerData.ts#L26-L49)
   - 候选餐加载态拆分独立中性 `statusMessage`（`role="status"`），不再塞入 `error`；`MealFoodCombobox` 展示检索失败重试态并补齐 `role="combobox"` / `aria-expanded` / `aria-controls`。
   - 历史页接入 `mealLogsQuery.isError / refetch`，区分「加载失败（带重试）」「首次未记录（带记一餐）」「筛选无结果（带清空筛选）」。

#### B. 交互体验、灯箱、并发与响应式升级
5. **升级照片灯箱与统一双快记入口** — [MealLogEnrichment.tsx](../../frontend/src/features/meals/MealLogEnrichment.tsx#L77-L254)、[MealQuickRecordView.tsx](../../frontend/src/features/meals/MealQuickRecordView.tsx#L81-L201)
   - 灯箱支持多张照片左右切换（按钮 + 键盘方向键）、切图重置缩放/旋转、破图占位、`touch-action: none`、头尾补齐 `env(safe-area-inset-top/bottom)` 与 4 个按钮 `aria-label`，`z-index` 改用 canonical token。
   - 抽离共享 `MealDateStrip` 与 `MealTypeSegment` 统一 `MealComposer` 与 `MealQuickRecordView`（消除 4+3 不对称日期网），为 `MealQuickRecordView` 补齐 `createPortal(..., document.body)`，补全日期 `role="option"`。
6. **修复行内评分并发竞态与组合编辑器布局/超时恢复** — [useMealRecordResultState.ts](../../frontend/src/features/meals/useMealRecordResultState.ts#L243-L288)、[MealCompositionEditor.tsx](../../frontend/src/features/meals/MealCompositionEditor.tsx#L238-L385)、[MealInlineRating.tsx](../../frontend/src/features/meals/MealInlineRating.tsx#L17-L118)
   - `useMealRecordResultState.rate()` 加 `isRating` 防重锁、失败回滚局部评分、成功时第 279 行补传 `args.foods` 修复封面闪烁清空。
   - `MealInlineRating` 改用支持键盘的 `ui-kit/StarRatingInput` 并降级保存按钮为 `secondary`（手机 `>=44px`）。
   - `MealCompositionEditor` 将操作区移入 `WorkspaceModal.footerActions`、透传 `busy`、在 `AppWorkspaceRouteComposition` 补接 `refetchMealLog`、手机端改为 2 行卡片布局（输入框 `48px`，不再硬挤 4 列）；如不开放份量修改则同步清理死校验或补齐份量步进。

#### C. 单树渲染与 CSS 减债
7. **单树渲染 + 清理 8 处黑阴影、未定义变量、平板滚动缺陷与 550+ 死样式** — [MealHistorySurface.tsx](../../frontend/src/features/meals/MealHistorySurface.tsx)、[08-meal-log.css](../../frontend/src/styles/08-meal-log.css)、[13-meal-composer.css](../../frontend/src/styles/13-meal-composer.css)
   - 按 `isPhoneViewport` 单树渲染，消除双 `<main>` 与 `MealRecordResultBar` 双份 1s 倒计时；搜索/筛选/空态收敛至 `SearchField` / `OptionChipGroup` / `StateBlock`（手机筛选 chip `40px → 44px`）。
   - 清理 `08-meal-log.css` 8 处 `rgba(0,0,0,...)`（改用暖棕暗色）、2 个未定义变量（`--input-height-lg` / `--accent-dark`）、移除 `641–1120px` 弹窗 `overflow: auto`（恢复仅 body 滚动）、移除 `PageHeader` `padding-right: 308px` 绝对定位覆写、详情标题允许换行并保留记录人；收敛 6 个非规范断点与 550+ 行 0 引用旧统计/表格死 CSS，照片报错改用 `--danger` + `role="alert"`。

### 7.3 删除清单
- 删除 `MealInlineRating.tsx` 自建无键盘 `InlineStars` 与重复餐别三元映射。
- 删除 `08-meal-log.css` 与 `meal-responsive.css` 中 550+ 行 0 引用死样式（`.meal-log-command-grid`、`.mobile-log-stat-*` 等）及重复覆盖块。

### 7.4 自动化验证与审计重点
- **命令**：
  - `npm --prefix frontend test -- src/features/meals/ src/features/eat/`
  - `npm run frontend:typecheck && npm --prefix frontend run check:style-tokens`
  - `node frontend/scripts/style-contract.mjs`
  - `npm run frontend:e2e:p0`
- **审计重点**：确认 `08-meal-log.css` 的 8 处 `rgba(0,0,0)` 全部清零；确认组合编辑 409 三方合并测试与 `MealLogWorkspaceUsage.test.ts` 通过；确认取消“记一餐”后路由状态干净归位。

### 7.5 合并前手测清单
- [ ] **历史页记一餐（1440×900 & 390×844）**：点击「记一餐」→ 点「取消」→ 再次点「记一餐」能正常重开；默认餐次匹配当前时段（非固定晚餐）；切换日期/餐次加载候选时不再闪红框报错。
- [ ] **手机餐食记录（375×812 & 390×844）**：早/午/晚/加餐胶囊显示不同语义色（不再全紫）；同日多餐分割线清晰；筛选 chip 热区 >=44px；组合编辑弹窗手机端不挤变形且提交中不可误关。
- [ ] **复盘补充 & 多图灯箱（768×1024 平板 & 390×844 手机）**：平板下弹窗页头页脚固定仅滚动内容；食物缩略图正常显示、无不可点假按钮；上传照片中保存与关闭按钮锁定；多张照片点开灯箱可左右切换并正常避开安全区；模拟保存报错弹窗内出现明确红字提醒。
- [ ] **刚记录结果条行内评分**：快速连点不同星级不触发并发 409，评分成功后食物封面不闪烁消失。

---

## 八、PR-FE-06｜食材、库存、盘点与购物清单（Ingredients & Inventory）

### 8.1 目标与边界
- **目标**：解决食材/库存域最高危的手机抽屉遮挡、详情摘要缺失、桌面报错 Toast 被遮罩压住、桌面库存「食物」筛选泄漏、搜索卡死与双端采购清单能力割裂，同时拿下全仓最大的 CSS 技术债（14,056 行、175 处 `!important`）。
- **非目标**：不改变后端批次/状态型食材双模型契约（M2 范畴）；不重写盘点/采购入库后端提交协议。

### 8.2 详细改动清单

#### A. P1 缺陷修复
1. **修复 3 处高危层叠与可见性缺陷**
   - [ingredients-responsive.css](../../frontend/src/styles/ingredients-responsive.css#L1230-L1239)：删除 `.mobile-ingredient-shopping-drawer-root { z-index: 76; }` 覆写（恢复 `var(--z-overlay)` = `1000` 高于底栏 `180`），并将操作按钮放入 `WorkspaceDrawer` footer。
   - [ingredients-responsive.css](../../frontend/src/styles/ingredients-responsive.css#L1577-L1735)：取消对 `.ingredient-detail-metric-grid` 的 `display: none`，手机端改为 `2×2` 紧凑摘要卡恢复总库存/默认单位/关联菜谱/提醒指标。
   - [04-ingredients-workspace.css](../../frontend/src/styles/04-ingredients-workspace.css#L6588-L6592) & [IngredientWorkspaceOverlays.tsx](../../frontend/src/components/ingredients/IngredientWorkspaceOverlays.tsx)：将通知 Toast 桌面 `z-index` 从 `80` 提至弹层之上，并在入库/消耗/加采购弹层内补齐就近 `role="alert"` 表单错误区与 `busy` / `aria-busy`。
2. **修复桌面库存「食物」筛选泄漏、搜索永久转圈与主查询错误态**
   - [IngredientWorkspaceViewModel.ts](../../frontend/src/components/ingredients/IngredientWorkspaceViewModel.ts#L77-L83)：显式处理 `args.quickFilter === 'food'` 返回 `[]`（只展示成品食物，不再混入全部食材）。
   - [useIngredientWorkspaceSearch.ts](../../frontend/src/components/ingredients/useIngredientWorkspaceSearch.ts#L27-L85)：基于 `isError` 结束搜索 spinner 并暴露错误重试；`inventoryOverviewQuery` 改为仅库存/移动端视图激活时 `enabled`。
   - [AppWorkspaceRouteComposition.tsx](../../frontend/src/app/AppWorkspaceRouteComposition.tsx#L351-L416) & `IngredientWorkspace`：透传主查询 `isError / isStale / onRetry`，避免断网伪装“还没有食材/待买”。
3. **补齐双端采购清单维护闭环 + 修复 `InventoryActionDialog` 刷新丢草稿**
   - 桌面 [ShoppingWorkRow.tsx](../../frontend/src/components/ingredients/ShoppingWorkRow.tsx#L65-L76)：补齐「编辑」「删除（经 `ConfirmDialog`）」「仅标记已买」次级入口（可收入行内轻操作/更多菜单，不堆满屏实心橙）。
   - 手机 [IngredientMobileView.tsx](../../frontend/src/components/ingredients/IngredientMobileView.tsx#L226-L230,L727-L887)：删除待买项接入 `ConfirmDialog`，去掉 `.catch(() => undefined)` 吞错并补失败提示，折叠提供「已购买记录」。
   - [InventoryActionDialog.tsx](../../frontend/src/features/inventory/InventoryActionDialog.tsx#L180-L190)：仅在打开弹窗、切换 `group.id` 或显式 `review_again` 时重置草稿，后台刷新仅保留仍存在的已选项，避免改期/勾选被刷没。

#### B. 高频任务效率与移动端体验升级
4. **优化库存聚焦、详情处理闭环与常备调料快捷态**
   - [useIngredientWorkspaceState.ts](../../frontend/src/components/ingredients/useIngredientWorkspaceState.ts#L119-L226) & [workspaceModel.ts](../../frontend/src/components/ingredients/workspaceModel.ts#L454-L487)：默认库存位置聚焦改为 `'all'`（尤其提醒入口），位置卡支持再次点击取消聚焦，动态汇总自定义存放位置（如「阴凉柜」/「其他位置」）。
   - [IngredientDetailView.tsx](../../frontend/src/components/ingredients/IngredientDetailView.tsx#L183-L308)：顶部提醒横幅与过期批次直接挂载「处理过期/调整提醒」按钮（复用 `InventoryActionDialog`）；修复 `!tracksQuantity` 死分支，为「仅记有无」常备调料提供「充足 / 少量 / 用完」快捷更新入口。
5. **移动端库存改为纵向流、消灭 `<44px` 热区与嵌套交互** — [IngredientMobileView.tsx](../../frontend/src/components/ingredients/IngredientMobileView.tsx#L539-L785)、[ingredients-responsive.css](../../frontend/src/styles/ingredients-responsive.css)
   - 将主库存列表由横向翻页双列网格改为纵向滚动列表，消除浏览几十种食材时的横滑翻页阻力。
   - 拆分采购卡 `<article role="button">` 内嵌 `<button>` 为兄弟交互元素；手机详情抽屉去掉内层重复 header 与双滚动容器；所有移动端与盘点/临期弹层按钮、chip 统一提至 `>=44px`（高频操作 `48px`）。

#### C. CSS 巨量技术债清理与工程减负
6. **拆弹 `04-ingredients-workspace.css`（8,527 行、175 `!important`）与 `11-inventory-maintenance.css`**
   - 清理全部死样式：旧 `.destroy-expired-*`（横跨 3 文件）、已完全失效的整份 [inventory-responsive.css](../../frontend/src/styles/inventory-responsive.css)（83 行）、旧 `.ingredients-status-chip` 与 `.ingredients-restock-matched-*`。
   - 清除后 1,500 行的三轮 `!important` 覆盖（不再把卡片 `tone="secondary"` 全刷成实心品牌橙；收口对 `.ui-option-chip` 的双向 `!important` 战争）；迁出越权覆写的全局 `.page-header` 与菜谱域 `.recipe-*`。
   - 收敛 `13px` 等 156 处非标圆角、4 处 `rgba(0,0,0)` 阴影、9 处非规范断点（`560/600/900/980/1100/1199px`）、手机大标题 `9.2vw`、无限 `pulse-bell` 动画与散落 Emoji；维护弹层去除 DOM 双份渲染 `footerActions`；逐步用 `DatePickerField` / `DropdownSelect` / `ActionButton` / `StateBlock` 替换裸原生控件。
7. **单树渲染、定时器修正与死组件清理**
   - `IngredientHubPage` 按 `isPhoneViewport` 条件渲染单套桌面/移动视图；移除 `IngredientMobileView` 重复的成品筛选逻辑改复用 `inventoryOverviewModel.ts`；修正撤销倒计时定时器（不可撤销时停表，结果页定时刷新过期状态）；成品库存变更 `await invalidateAfterFoodChanged(queryClient)`。

### 8.3 删除清单
- 删除全仓无引用的 [IngredientCreatePage.tsx](../../frontend/src/components/ingredients/IngredientCreatePage.tsx)（110 行）、双端均为 `display: none` 的 `IngredientMobileQuickBar` 与未使用的 `ScrollableChipRail` prop 链。
- 删除整份死样式 [inventory-responsive.css](../../frontend/src/styles/inventory-responsive.css) 及 `04-ingredients-workspace.css` / `compatibility-responsive.css` 中全部 `.destroy-expired-*` 死样式（目标削减 3,000+ 行 CSS 并清除绝大部分 `!important`）。

### 8.4 自动化验证与审计重点
- **命令**：
  - `npm --prefix frontend test -- src/components/ingredients/ src/features/inventory/`
  - `npm run frontend:typecheck && npm --prefix frontend run check:style-tokens`
  - `node frontend/scripts/style-contract.mjs`
  - `npm run frontend:e2e:p0`
- **审计重点**：确认 175 处 `!important` 大幅归零后入库/盘点/购买入库/临期处理弹层在桌面/平板/手机无样式塌陷；确认 `04-ingredients-workspace.css` 与 `11-inventory-maintenance.css` 的 `13px` 及 `rgba(0,0,0)` 命中全部清零；确认采购入库和盘点撤销窗口到期后按钮状态同步更新。

### 8.5 合并前手测清单
- [ ] **手机采购与详情（375×812 & 390×844）**：点击任意待买项打开底部抽屉，抽屉清晰浮于底栏之上，「加库存/修改/详情/删除」按钮完全可见且点删除弹出二次确认；点击任意食材打开详情抽屉，首屏清晰看到总库存/默认单位/关联菜谱/提醒摘要，且无双滚动条；库存列表自然纵向滚动。
- [ ] **桌面库存与筛选（1440×900）**：进入「库存」默认看到全部存放位置（含冷冻/常温/自定义位置）；点击「食物」快捷筛选仅出现成品速食不混入食材；采购列表可编辑、仅标记已买、删除待买项；入库弹层故意填错数量提交，错误就近显示在弹层内不再被遮罩挡住。
- [ ] **过期处理与常备调料（桌面 & 手机）**：在食材详情页直接点击处理过期批次；修改临期改期弹窗内容期间在后台切回窗口触发刷新，表单输入不丢失；常备调料可一键切换「充足/少量/用完」。
- [ ] **平板（768×1024 & 1024×768）**：快捷盘点、批量采购入库弹窗布局无跳变，全部芯片与按钮热区 >=44px。

---

## 九、PR-FE-07（拆分为 PR-FE-07a + PR-FE-07b）｜AI 助手工作区状态真实性、交互修复与 CSS/治理收官

> **2026-12-03 校准与完成说明**：在 `PR-H1-01 ~ PR-H2-03`、`#199` 及 `PR-FE-08` 合并至 `main` 后，将本阶段拆分为两个边界清晰、回归可控的子 PR 并已全部落地：
> - **`PR-FE-07a`（已合入 #203）**：全部功能与状态真实性修复（14 类草稿视图五态真实性、2 个特化编辑器迁入 `draft-ui/`、单树按视口渲染、移动端安全区/热区/`<=1023px` 吸底/历史抽屉、`PlanProgressCard` 与 `Steer` 适配、止住 N+1 `getAiRunEvents`、Markdown 表格与完整代码块、StrictMode 附件上传与重试、结果卡与无障碍修复）。
> - **`PR-FE-07b`（收官 PR）**：`09-ai-workspace.css`（10,840 → 8,763 行，30 → 8 个规范 `@media` 块，152 → 0 `!important`，5 → 0 非规范断点，3 → 0 未定义变量，8 → 0 token 漂移，25 → 1 跨文件重复草稿规则，恢复 `--font-sans` / `15px/1.6` 正文 / `--accent-soft` 用户气泡 / 去强毛玻璃 `20px` 输入栏与欢迎卡移动图文分离）、AI 15 个零生产引用重构脚手架精准清理 + `AiWorkspace.tsx` 接入 `useAiSidebarState` 并统一使用 `lib/storage.ts`、全站 Token 漂移基线 `8 → 0` 清零及治理基线锁紧。

### 9.1 目标与边界
- **目标**：守住 Culina 最核心的 AI 状态真实性红线（绝不在非批准态显示“已完成/待确认/绿色已勾选”），补齐 2 个裸样式特化审批编辑器与组合方案草稿适配，解决移动端安全区/32px 撤销/审批底栏吸底失效/双挂载与端侧分叉，止住切换历史会话 N+1 请求风暴与 Markdown 断代码块问题，并在 `PR-FE-07b` 重度瘦身 10,466 行 AI CSS、清零全站最后 8 处 Token 漂移。
- **非目标**：不修改后端 SSE 事件协议、Tool/Skill 定义、草稿 payload 契约或 `aiWorkspaceContracts` 结构（仅修前端渲染与交互）。

### 9.2 详细改动清单

#### A. P1 状态真实性红线与裸样式修复（最高优先）
1. **彻底修复全部非批准态审批草稿的误导文案**
   - [AiInventoryOperationEditor.tsx](../../frontend/src/components/ai/AiInventoryOperationEditor.tsx#L149-L155) 与 [AiSpecializedApprovalEditors.tsx](../../frontend/src/components/ai/AiSpecializedApprovalEditors.tsx#L109-L148)：按 `approved / rejected / expired / cancelled / canceled` 严格分支文案，非 `approved` 态绝不渲染“已按确认内容完成变更/切换”。
   - [AiFoodProfileDraftView.tsx](../../frontend/src/components/ai/draft-ui/views/AiFoodProfileDraftView.tsx#L132-L202) 及 `AiShoppingListDraftView` / `AiMealPlanDraftView` / `AiIngredientProfileDraftView` / `AiMealLogDraftView`：抽离共享状态文案 helper，补全 `cancelled/canceled` 分支，杜绝已取消草稿回退成“待确认”或“确认后会保存”。
2. **两个特化审批编辑器迁入 `draft-ui/` 体系** — [AiSpecializedApprovalEditors.tsx](../../frontend/src/components/ai/AiSpecializedApprovalEditors.tsx#L154-L315)、[09-ai-draft-ui.css](../../frontend/src/styles/09-ai-draft-ui.css)
   - `AiIngredientTrackingTransitionApproval` 与 `AiMealCompositionCorrectionApproval` 统一使用 `AiDraftSummaryCard` / `AiDraftSection` / `AiDraftItemCard` / `AiDraftImpactNote` / `ApprovalSelectField`（替换裸 `<select>`），补齐缺失布局样式，告别裸 HTML 渲染。

#### B. 端侧对齐、移动端安全区/热区与审批可用性
3. **消除桌面/移动双树挂载与端侧体验分叉** — [AiWorkspace.tsx](../../frontend/src/components/ai/AiWorkspace.tsx#L1677-L1945)、[AiMobilePage.tsx](../../frontend/src/components/ai/AiMobilePage.tsx#L100-L339)
   - 按 `isPhoneViewport` 条件单挂载，停掉隐藏端常驻 `visualViewport` 监听、60s 撤销定时器与重复审批资源水合请求；清理 `useAiMobileViewport` 的 `setTimeout(80/260)` 泄漏。
   - 抽取共享判断逻辑统一桌面与移动：`isLatestAssistant`、`isThinking`、移动端补齐“当前模型不支持图片识别”明确说明与真实 `aiStatusLabel`（顶栏不再写死绿点“AI 助手”），修复语音按住直发后误 `focus()` 弹软键盘。
4. **修复移动端顶栏安全区、热区与 `<=1023px` 审批操作栏吸底失效** — [09-ai-workspace.css](../../frontend/src/styles/09-ai-workspace.css#L1867-L2724,L9973-L10253)、[AiMobileChrome.tsx](../../frontend/src/components/ai/AiMobileChrome.tsx#L27-L102)
   - 移动顶栏改为固定 `56px` + `padding-top: env(safe-area-inset-top, 0px)`（移除 `calc(100vw * 0.1622)`）。
   - 补齐所有热区至 `>=44px`：返回键（`34px`）、唯一恢复动作「撤销」（`32px`）、历史键（`38px`）、附件/语音（`38px`）、附件删除（`26px`）、消息操作（`32px`）、回底键（`38px`）。
   - 修复 `<=1023px` 外层 `overflow: hidden` 破坏 `.ai-approval-actions` 吸底的问题，确保长草稿审批确认/拒绝操作随时可达；`visualViewport` 软键盘弹起时重新锚定最后一条消息不遮挡。
   - 移动端历史抽屉改用 `WorkspaceOverlayFrame`（补齐 `role="dialog"`、`aria-modal`、Escape、焦点陷阱、底部安全区与 canonical `z-index`）。

#### C. 性能、Markdown 可读性、错误恢复与 A11y
5. **止住 N+1 请求风暴、修 Markdown 与优化流式渲染**
   - [AiWorkspace.tsx](../../frontend/src/components/ai/AiWorkspace.tsx#L702-L739)：仅对未完成状态（`pending/running/waiting_*`）助手消息拉取 `getAiRunEvents`，切历史会话不再并发 20 次无效请求。
   - [AiConversationThread.tsx](../../frontend/src/components/ai/AiConversationThread.tsx#L310-L477) & [MarkdownMessage.tsx](../../frontend/src/components/ai/MarkdownMessage.tsx#L79-L127)：取消 `/\n\n+/` 拆段避免含空行代码块被腰斩；补齐 Markdown 表格解析与局部横向滚动；为 `MessageBubble` / `MarkdownMessage` 加 `React.memo` 并合并流式自动滚动到单帧 rAF；将相邻 `run_activity` 聚合为可折叠过程摘要（完成后默认折叠）；合并相邻图片进同一 `AiMessageImageGrid`。
6. **补齐错误恢复、时区口径与无障碍细节**
   - [AiWorkspace.tsx](../../frontend/src/components/ai/AiWorkspace.tsx#L1488-L1505) & [useAiAttachmentState.ts](../../frontend/src/components/ai/useAiAttachmentState.ts#L88-L126)：将 `api.uploadMedia` 与 `URL.createObjectURL` 移出 state updater（防 StrictMode 重复上传与 Blob 泄漏）；发送失败保留输入草稿并支持重试；附件失败支持重试；`planFeedback` 按 `success/warning/danger` 区分语义色与安全区。
   - [AiMealPlanDraftView.tsx](../../frontend/src/components/ai/draft-ui/views/AiMealPlanDraftView.tsx#L292)：新增计划默认日期由 UTC `toISOString().slice(0,10)` 改为 `todayKey()`。
   - 结果卡：截断超 6 项补“还有 N 项”、推荐卡去多实心橙主按钮、中文化 `easy/dinner` 枚举、移动操作结果卡字号回归 `12–13px`；上滑离开底部即常驻回底按钮。
   - A11y：折叠审批卡加 `inert` + `visibility: hidden`（或条件卸载 body）；`<div role="button">` 改为 `<button>`；补齐主 `<textarea>` 与图标按钮 `aria-label`；消息操作栏补 `:focus-within` 并移除无后端持久化的假赞/踩按钮；用 `ui-kit/ComboboxField` 替换自建 `UnitComboboxInput`；已处理审批无备注时隐藏空 disabled 框；资源下拉避开卡片 `overflow: hidden` 裁切。

#### D. 10,313 行 CSS 瘦身与死脚手架清理
7. **瘦身 `09-ai-workspace.css`（10,313 行、152 `!important`）** — [09-ai-workspace.css](../../frontend/src/styles/09-ai-workspace.css)、[09-ai-draft-ui.css](../../frontend/src/styles/09-ai-draft-ui.css)
   - 删除 46 个生产零引用死类、删除与 `09-ai-draft-ui.css` 重叠的 66 个旧草稿覆盖块及重复复制块（`L6329-6373 == L6548-6592`），按需拆清 shell/thread/cards/debug 区块并清除绝大部分 `!important`。
   - 对齐 canonical 规范：恢复 `--font-sans`、助手正文 `15px / 1.6`、用户气泡改用 `--accent-soft` 无发光渐变、Composer 收口 `20px` 圆角（去 `blur(20px) !important`）、清零 6 处 `13px` 圆角与 2 处 `rgba(0,0,0,0.04)`、欢迎态收敛 `20px` 圆角与页面标题字阶（移动图文分离确保对比度）、断点对齐 `767/1023/1024px`、`z-index` 收敛至 `--z-*`。

### 9.3 删除清单
- 删除 15 个生产零引用重构脚手架文件（`src/components/ai/state/*`、`useAiConversationMutations.ts`、`useAiSidebarState.ts`、`aiWelcomeSuggestions.ts` 及空壳 `views/*`，或先将 `AiWorkspace.tsx` 复用接线后删除重复实现；统一改用 `lib/storage.ts`）。
- 删除 `AiConversationThread.tsx:23,43,64-67` 失效的 `void Lazy*` 桩代码并接通真实按需懒加载。
- 删除 `09-ai-workspace.css` 中 46 个死类与多轮历史叠加规则（目标净减 3,500–4,500 行 CSS）。

### 9.4 自动化验证与审计重点
- **命令**：
  - `npm --prefix frontend test -- src/components/ai/ src/lib/aiWorkspaceContracts.test.ts`
  - `npm run frontend:typecheck && npm --prefix frontend run check:style-tokens`
  - `node frontend/scripts/style-contract.mjs`
  - `npm run frontend:build && npm run frontend:e2e:p0`
- **审计重点**：**逐一核对全部 11 种草稿视图在 `pending / approved / rejected / expired / cancelled` 五态下的标题、摘要、图标语义和不可提交状态**；核对 `aiWorkspaceContracts.test.ts` 与 `AiLegacyStylesUsage.test.ts` 全绿；确认 `09-ai-workspace.css` 的 6 处 `13px` 与 2 处 `rgba(0,0,0)` 全部清零。

### 9.5 合并前手测清单
- [ ] **审批五态真实性（1440×900 & 390×844）**：触发库存变更、采购清单、餐食计划、追踪模式切换、餐食组合修正草稿，分别执行「拒绝」「取消」「过期」与「确认」——确认非批准态绝不显示“已完成/确认后会保存/待确认”；2 个特化草稿卡片排版清晰美观，无裸下拉框。
- [ ] **手机 AI 对话（375×812 & 390×844）**：顶栏避开顶部安全区；发送文本/图片/语音（含按住说话后不误弹键盘、当前模型不支持视觉时显示明确提示）；长审批草稿操作区吸底随时可点；操作结果卡「撤销」按钮 >=44px 易点；历史抽屉支持 Esc/遮罩关闭且底部避开安全区。
- [ ] **历史会话与 Markdown（1440×900）**：打开含 10+ 轮对话的历史会话，Network 面板确认**不触发 N+1 `run/events` 风暴**；含空行的代码块完整渲染不被截断，Markdown 表格正常展示可横滑；多工具过程折叠为紧凑摘要。
- [ ] **错误恢复**：断网发送消息后草稿文案保留可一键重试；附件上传失败可单点重试；折叠历史审批卡后按 Tab 焦点不掉入隐藏表单。

---

## 十、PR-FE-08｜家庭设置、模型用量、AI 服务配置与全站治理收官

### 10.1 目标与边界
- **目标**：修复家庭/用量/AI 服务三大子页的全部 P1 功能缺陷与移动端挤压问题，去企业后台化，把 2,125 行的 `02-family-settings.css` 迁出首屏并清零 122 处 `!important`，并完成全站 CSS 治理棘轮、token 漂移基线与路由按需加载的收官验收。
- **非目标**：不改变后端模型计费模式架构（留待 M4/D4 决策）与 RBAC 权限接口。

### 10.2 详细改动清单

#### A. P1 功能缺陷修复
1. **修复模型用量统计周期在 Safari/Firefox 锁死 + 补齐 Owner 请求归属字段**
   - [ModelUsageDesktopView.tsx](../../frontend/src/features/model-usage/ModelUsageDesktopView.tsx#L41-L48) & [ModelUsageMobileView.tsx](../../frontend/src/features/model-usage/ModelUsageMobileView.tsx#L35-L42)：替换原生 `<input type="month">` 为跨浏览器稳定的月份切换控件（上月/下月按钮 + `DropdownSelect` 年月选择，可见标签 + `44/48px` 高度）。
   - [ModelUsageRequestLogs.tsx](../../frontend/src/features/model-usage/ModelUsageRequestLogs.tsx#L24-L56)：Owner `familyItem` 模式展示成员标签（`subject_label`）及 `provider / billing_model` 副信息；无结果时使用 `StateBlock` + 「清除筛选」恢复按钮。
2. **修复家庭表单静默空提交与改密强制登出无提示** — [useFamilySettingsState.ts](../../frontend/src/features/family/useFamilySettingsState.ts#L219-L290)、[FamilySettingsModals.tsx](../../frontend/src/features/family/FamilySettingsModals.tsx#L95-L567)
   - 为 5 个弹窗补齐必填校验内联报错（`aria-invalid` + `aria-describedby` + `role="alert"`）。
   - `PasswordChangeModal` 明确提示“修改密码成功后将退出当前登录，需要重新登录”。
3. **修复智能搜索更换死卡片、配置检查隐藏错误详情与 `Escape`/返回误退**
   - [SearchProfilePanel.tsx](../../frontend/src/features/family-model-settings/SearchProfilePanel.tsx#L230-L502)：目标模型摘要改为读取服务端 `replacement` 或独立提交快照（不再依赖已清空的 `preview`）；`rates.length === 0` 时展示配置价格引导；模型输入改用 `ComboboxField` + `onDiscoverModels`。
   - [ConfigurationCheck.tsx](../../frontend/src/features/family-model-settings/ConfigurationCheck.tsx#L114-L263)：渲染结构化 `validationErrors` 具体原因并附「前往修改」直达对应分区按钮。
   - [FamilyModelSettingsWorkspace.tsx](../../frontend/src/features/family-model-settings/FamilyModelSettingsWorkspace.tsx#L321-L337)：`Escape` 在文本输入聚焦时不退出工作区，移动端 `Escape` 与 `popstate` 优先弹出 `mobileTaskStack`。

#### B. 移动/平板体验、产品气质与交互状态
4. **修复移动端热区与请求明细 2 列挤压** — [family-responsive.css](../../frontend/src/styles/family-responsive.css#L120-L860)、[14-model-usage-requests.css](../../frontend/src/styles/14-model-usage-requests.css#L130)
   - 修复活动页返回键（`36px`）、日期预设（`34px`）、自定义日期/重置（`36px !important`）、平板主次按钮（`40px`）至 `>=44px / 48px`。
   - 修复 `14-model-usage-requests.css:130` 在 `<=767px` 强制 2 列反杀单列筛选的问题，确保 375px 手机下拉框宽敞可读。
5. **消除重复误导入口、去企业后台化与补齐实时反馈**
   - [FamilySettings.tsx](../../frontend/src/features/family/FamilySettings.tsx#L193-L471) & [FamilyMobileView.tsx](../../frontend/src/features/family/FamilyMobileView.tsx#L49-L316)：按 `isPhoneViewport` 单树渲染；桌面仅保留 1 处主 CTA（合并重复邀请按钮）；移除手机顶栏误导性 `more` 图标与重复编辑入口，普通成员页“主理人管理家庭信息”改为纯信息卡；`FamilySettings` 加载失败补「重试」按钮。
   - 子页切换：`AppFamilyWorkspace.tsx` 懒加载 `Suspense` 补齐 `PageLoadingState`（不再白屏闪烁），Owner 用量页“未定价”提示增加一键跳转至 AI 服务价格配置；去除面向普通用户的 `MODEL_USAGE_MODE 设为 simple` 技术运维文案，将 `primary/fallback/reference/search` 统一映射简体中文；评估桌面 AI 服务改为顶部紧凑分段导航缓解双侧栏挤压。
   - 趋势图与明细表：趋势图增加可聚焦/可点击数据点查看单日费用并修正手机端 `28px` SVG 裁切；明细表未定价状态复用 `StatusBadge` 保留 `warning` 语义，统一手机端各分组 `data-label`；监听 `online/offline` 事件实时更新离线横幅；`useFamilyModelSettingsActions.ts:122` 在自动保存与用户“检查连接/立即检查”间排队等待，避免并发锁冲突报错。
   - `ui-kit` 与 A11y：`ProfileEditModal` / `FamilyEditModal` 改用 `ui-kit/ImageComposer`（保留生成失败不关 prompt）；活动筛选日期改用 `DatePickerField`；修复嵌套 `<main>` 与 `tablist` 缺 `role="tab"`；`deriveAppQueryScope` 按 `state.family.view` 精确收敛查询（profile 补 `needsShopping`，usage/aiServices 不再误拉菜谱/餐食日志）；`activityLogList` 补 `familyId` 隔离，活动预览图标按实体语义映射。

#### C. CSS 迁出首屏、大瘦身与全站治理收官
6. **`02-family-settings.css` 迁出首屏 & 11,084 行 CSS 大清理**
   - `ProfileEditModal` 迁至 `ui-kit/ImageComposer` 后，将 `02-family-settings.css` 从 [route-shell.css](../../frontend/src/styles/route-shell.css#L4) 移回 `family-route.css` 按路由懒加载；清零 `02-family-settings.css` 的 **122 处 `!important`**、9 处 `rgba(0,0,0)`、`17px` 圆角、`vw` 视口字号与 `scale(1.08) rotate(4deg)` 违规 hover。
   - 清理 `14-model-usage.css` 约 **999 行 / 71 个死 class** 与 80 处重复覆盖；合并 `15-family-model-settings.css` 66 处后置补丁与 3 个零散 `767px` 区块，消除对 `.app-content` 的反向覆盖与硬编码 hex。
7. **全站收官治理 Sweep**
   - 审阅并按域归位 `responsive.css` 中可随路由懒加载的样式（结合 `style-contract.mjs` 与 `bundle-budgets.json` 验证首屏 CSS 体积显著下降）。
   - 复核全仓 `style-contract.mjs`、`check:style-tokens`、`dead-selectors.mjs` 与 `frontend-health-metrics.mjs`，将下降后的门禁基线锁定，防止后续回退。

### 10.3 删除清单
- 删除 `FamilySettingsModals.tsx` 中约 170 行重复手写头像/家庭图上传与 AI 生图 UI（改复用 `ImageComposer`）并拆分大文件。
- 删除 `route-shell.css:4` 对 `02-family-settings.css` 的全站首屏预载。
- 删除 `02-family-settings.css` 122 处 `!important` 与约 80 行隐藏桌面端死样式、`14-model-usage.css` 71 个死 class（~999 行）、`15-family-model-settings.css` 66 处重复补丁。

### 10.4 自动化验证与审计重点
- **命令**：
  - `npm --prefix frontend test -- src/features/family/ src/features/model-usage/ src/features/family-model-settings/ src/app/useAppFamilyViewModel.test.ts`
  - `npm run frontend:quality`（全量 typecheck + 全量 Vitest + `check:style-tokens`）
  - `npm run frontend:build`（含 bundle budget 强校验）
  - `node frontend/scripts/style-contract.mjs && node frontend/scripts/css-layer-contract.mjs && node frontend/scripts/dead-selectors.mjs`
  - `npm run frontend:e2e:p0`
- **审计重点**：确认非首页路由（如首页直接点击侧栏「编辑个人信息」）在 `02-family-settings.css` 迁出首屏后 `ProfileEditModal` 样式完全正常；确认普通成员无法绕过访问 Owner 专属 `aiServices` 且权限提示清晰；确认 4 项 CSS 治理棘轮全绿。

### 10.5 合并前手测清单
- [ ] **跨浏览器用量页（Safari/Firefox + Chrome，1440×900 & 390×844）**：月份切换顺畅不锁死；Owner 进入请求明细可清晰看到成员、模型服务与模型名；手机 375px 下筛选下拉单列舒展不挤压；点击趋势图数据点可查看单日费用。
- [ ] **家庭设置与个人资料（390×844 & 1440×900）**：在首页直接点桌面侧栏「编辑个人信息」，弹窗与头像 `ImageComposer` 排版完整；5 个表单空提交有明确红字提示；改密弹窗显示强制重新登录提醒；活动页手机返回键、日期筛选热区 >=44px；普通成员页无误导点击。
- [ ] **Owner AI 服务配置（1440×900 & 390×844）**：配置检查页能看到具体报错条目并一键跳转对应分区；编辑输入框时按 `Esc` 不误退页面，手机子任务页按返回只退一层；智能搜索更换模型可用下拉联想且提交后正常展示目标模型摘要；修改配置后立即点「检查连接」不因自动保存撞锁报错。
- [ ] **全站端到端回归闭环（390×844 & 768×1024 & 1440×900）**：完整走通一次家庭日常闭环：**首页查看待办 → 食材入库/购物清单勾选 → 吃什么挑菜/排本周计划 → 沉浸做菜 + 小灶 → 完成记一餐 + 复盘传图看灯箱 → AI 对话确认/拒绝草稿 → 家庭查看动态与用量**。

---

## 十一、全 8 个 PR 收官后的量化验收结果

| 指标 | 基线实测（`503123b9`） | 收官目标 | `PR-FE-07b` 收官实测 |
| --- | --- | --- | --- |
| 已识别 P1 页面/交互/状态真实性缺陷 | 30+ 项 | **0 项（全部清零并有回归测试）** | **0 项（含 AI 14 类草稿五态矩阵 128 条单测与全站回归覆盖）** |
| 桌面/移动整树双挂载（或三树）工作台 | 5 个核心域 | **0 个（全站单树按视口条件渲染）** | **0 个（Home / Eat / Ingredients / AI / Family 全部单树挂载）** |
| `check:style-tokens` 基线漂移命中（`13px/17px/rgba(0,0,0)`） | 50 处 | **接近 0（所有页面级漂移清零，基线同步下调）** | **0 处（38 个 CSS 文件全清零，基线已锁死为 `0`）** |
| CSS 总行数 / `!important` 数量 | 74,993 行 / 648 处 | **总行数显著下降，`!important` 降至 < 50 处** | **66,818 行（含同期新业务样式新增，净降 8,175 行） / 26 处 `!important`（业务域全 0，仅 `ui-kit` 26 处，例外上限锁死为 26）** |
| `style-contract.mjs` 选择器棘轮（`unused / duplicate / ownerMissing / dynamic`） | `1154 / 76 / 484 / 21` | **全部大幅压降并锁紧基线** | **`549 / 41 / 365 / 27`（`unused / duplicate / ownerMissing` 全部远低于原基线并已锁紧；仅既有非 AI 域 `[data-*]` 动态属性选择器维持 27，留待后续单列治理）** |
| 非规范媒体查询断点 | 62 处 | **收口至 `767 / 1023 / 1024px` 规范体系** | **11 处（AI 域 `5 → 0`，例外上限锁死为 `11`）** |
| 移动端/平板关键触控热区（`<44px`）与安全区缺口 | 全站多处（14–40px） | **0 处主操作/返回/关闭/恢复动作低于 44px，全面屏安全区全覆盖** | **全站已收口并经 `1440 / 768 / 375` 三视口实测与 P0 E2E 验证** |
