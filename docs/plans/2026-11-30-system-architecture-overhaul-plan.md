# Culina 系统架构与业务逻辑全面整改方案

> **状态**：`M0`（#153）、`M1`（`PR-M1-01` ~ `PR-M1-06C` + 后置审计修复 #170）与 `M4`（#155/#156/#159/#162）均已合入 `main`；当前进入 **`M2`**（拆解为 10 个单域可控小 PR：`PR-M2-01` ~ `PR-M2-06`，严格遵循 Expand → Backfill → Switch → Contract），正在落地 **`PR-M2-01`**。
> **背景与范围**：基于全仓后端领域、AI 运行时、安全/检索/部署和前端交互审计形成 6 个递进里程碑（28 个原子任务），聚焦收口双写、统一库存模型、精简过度设计与改善移动端/离线体验；不在单次 PR 中跨里程碑混改。
> **方案目标**：不是继续往系统里叠新层，而是通过 **6 个递进里程碑（M0 → M5）、28 个按依赖排序的原子任务**，一次性解决审计暴露的 P0/P1 故障、三套库存本体分裂、REST/AI 双写漂移、AI 高摩擦审批、企业级计费倒挂和前端双树/伪离线问题，实现**业务逻辑收口、系统净复杂度显著下降**。

---

## 一、总体依赖与执行节奏

```mermaid
flowchart TD
    M0["M0: 止血 + 第一波纯减法 (1-2周)"]
    M1["M1: 唯一 Domain Write Service 内核 (2-3周)"]
    M2["M2: 统一库存批次 + 撤销 + 生命周期 + 分页 (3-4周)"]
    M3["M3: AI 门禁瘦身 + 批量建档 + 分层解耦 (2-3周)"]
    M4["M4: 基础设施/计费/媒体减重 (2周)"]
    M5["M5: 前端单树渲染 + 按需加载 + 真离线 PWA (2-3周)"]

    M0 --> M1
    M1 --> M2
    M1 --> M3
    M0 --> M4
    M2 --> M3
    M2 --> M5
    M3 --> M5
```

### 里程碑总览

| 阶段 | 核心主题 | 关键净减法（越改越轻的抓手） | 数据库迁移 | 建议顺序 |
| --- | --- | --- | :---: | :---: |
| **M0** | P0/P1 紧急止血 + 死代码清零 | 删假生效自动执行设置、`composite_operation`、4 个死执行函数、前端死工具文件 | 1 个（删废弃设置表） | 第 1 步（必先做） |
| **M1** | 建立唯一 Domain Write Service | 消灭 6 个核心域 REST/AI 双写、淘汰 AI `baseUpdatedAt` 平行 OCC | 无（纯逻辑收口） | 第 2 步（M2 前置） |
| **M2** | 统一库存批次 + 撤销 + 归档 + 分页 | 3 套库存收敛为 1 套批次模型，删 `food_stock.py` 与 `foods` 旧库存列 | 4 个（严格 Expand→Contract） | 第 3 步（核心大变） |
| **M3** | AI 瘦身与交互提效 | 删 1,245 行脆弱正则门禁、消灭 5 轮逐条审批、断双向循环依赖 | 0～1 个 | 第 4 步（紧接 M2） |
| **M4** | 基础设施/计费/媒体减重 | `model_usage` 默认轻模式、消除媒体 8x 写入放大与 30MB 缓冲 | 0～1 个 | 可与 M1/M2 并行 |
| **M5** | 前端减负与真·移动优先 PWA | 消灭 6 工作台双树挂载、删重复业务计算与 `context: any`、落地离线缓存 | 无 | M2 分页落地后收尾 |

### 贯穿全程的 5 条铁律（防越改越复杂）

> [!IMPORTANT]
> 1. **每个任务必须带“删除清单”**：只新增抽象而不删除旧路径的 PR 视为未完成。
> 2. **Schema 变更严格走 `Expand → Backfill → Switch → Contract`**：第 4 步 `Contract`（删旧列/旧分支）必须在同一里程碑内紧接着合入，不留长期兼容开关。
> 3. **唯一写内核红线**：M1 完成后，任何 `backend/app/api/*.py` 和 `backend/app/services/ai_operations/*.py` 禁止直接修改核心业务表 ORM。
> 4. **单 PR 单域小步合入**：绝不把 2 个里程碑混进同一个巨型分支；常规 PR 控制在 8–20 个文件（机械式跨端改名/删夹具单独拆出），先扩后切、零破坏过渡，每个迁移在真实本地 MySQL 验证 `upgrade` + 核心读写。
> 5. **端到端家庭闭环验收**：每次里程碑结束，必须验证真实场景闭环（**买菜入库 → 做菜扣减 → 临期处理与撤销**），不能只看单测全绿。

### 后续里程碑小 PR 拆解总览（M1 ～ M5）

| 里程碑 | 建议小 PR 拆解 | 推进时机 |
| --- | --- | --- |
| **M1（当前推进）** | `PR-M1-01` ～ `PR-M1-06C`（共 **12 个小 PR**，跟踪清单见第四节） | **立即开始**（解锁 M2 & M3 主干） |
| **M4（独立减重）** | `M4-01a` 轻量计费模式 `MODEL_USAGE_MODE=simple/off` + 删死队列 → `M4-01b` 前端简版用量页 → `M4-02a` MinIO 单例/分块流式读/防像素炸弹/浏览器缓存 → `M4-02b` 菜谱食物共享图去重 + 孤儿对象 GC → `M4-03` 去掉 `include_all_running=True` + 轻量 `docker-compose.lite.yml` | **可与 M1 穿插或 M1 后立刻做**（互不阻塞） |
| **M2（领域重构）** | `M2-01` `inventory_items` 扩展与成品回填迁移 → `M2-02a` 读路径统一 → `M2-02b` 写路径统一 + 记餐扣成品库存 → `M2-02c` 首页临期纳入成品 → `M2-03` 删除 `foods` 7 个旧库存列与 `food_stock.py` → `M2-04a` 直接扣库存补台账 + 统一 1h 撤销窗 + 修复撤销锁序/权限 → `M2-04b` 新增 `RecipeCookLog` 整单撤销 → `M2-05` 强约束 + 软归档 + 成员完整生命周期 + 忌口生效 → `M2-06` 全核心接口分页与 90 天窗口下推 | M1 完成后 |
| **M3（AI 瘦身）** | `M3-01a` 结构化明确性校验替代正则 + 降级可编辑审批单 → `M3-01b` 删除 `intent_evidence.py` 千行正则与位置垫片 → `M3-02` 开放批量建档 + 修补 Skill 契约冲突 → `M3-03a` 解除 `ai/` ↔ `ai_operations/` 双向循环 + AST 守卫 → `M3-03b` 拆分 `runner.py` & `workspace_service.py` → `M3-04` 有界 SSE 线程池 + Trace 自动清理 + Checkpoint 批量写 | M1 + M2 完成后 |
| **M5（前端减负）** | `M5-01` 按 6 个工作台拆 6 个小 PR 消灭双树挂载并删对应死 CSS → `M5-02a` 首屏分层加载 + 停空转轮询 → `M5-02b` `queryKeys` 家庭隔离 + 缓存失效补全 + 清单/计划 15s 轻量协同 → `M5-03` 消灭 `context: any` + 合并食物/快记弹层 + URL/返回栈 → `M5-04` 真离线厨房 PWA (`sw.js`) | M2/M3 稳定后 |

---

## 二、开工前需确认的 4 项关键架构决策

> [!WARNING]
> 以下 4 个决定会直接影响 M2–M4 的设计与删除范围，建议在启动对应里程碑前拍板确认：

1. **【D1 · 库存统一形态（影响 M2-01~03）】**
   - **推荐方案 A（最小破坏）**：扩展现有 `InventoryItem` 表支持 `target_type ('ingredient' | 'food')` + 可空 `food_id`（约束 `ingredient_id XOR food_id`），保留 `IngredientInventoryState` 专管“不计数量调料”，并给 `Food` 增加可选 `linked_ingredient_id` 桥接双角色物品（牛奶/鸡蛋/豆腐）。
   - **备选方案 B（激进合并）**：将 `Food` 与 `Ingredient` 彻底合表。*不推荐：改造成本极大，且破坏“菜谱原料”与“餐桌菜品”的自然区分。*
2. **【D2 · 统一撤销时间窗（影响 M2-04）】**
   - **推荐方案**：将领域操作（盘点/入库/记餐/做菜）与 AI 操作统一为 **1 小时**（或统一 30 分钟），彻底消除“同一张表 REST 15 分钟、AI 1 小时”的割裂规则。
3. **【D3 · AI 免确认门禁去留（影响 M3-01）】**
   - **推荐方案**：删除 1,245 行中文正则解析 [intent_evidence.py](../../backend/app/services/ai_auto_execution/intent_evidence.py)，保留“服务端 5 动作白名单 + 结构化参数校验 + 数量硬限 + 每消息最多 1 次 + 1 小时一键撤销”作为安全闭环；不依赖脆弱的字面正则拦截口语。
4. **【D4 · `model_usage` 重计费账本去留（影响 M4-01）】**
   - **推荐方案**：第一阶段先落 `MODEL_USAGE_MODE=simple`（只记轻量调用日志与月度汇总，默认开启，绕开预留/HMAC 回执/对账机）；稳定 1～2 周后，如确认无商业多租户计费诉求，**直接整体裁撤重计费子系统**（可净减后端 ~1.5 万行、前端 ~8 千行代码）。

---

## 三、Milestone 0（M0）：P0/P1 紧急止血 + 第一波纯减法

> **目标**：在不改变大架构的前提下，先修掉“默认部署不可用、安全绕过、静默算错账、运行时崩溃”等高危缺陷，同时做第一波零风险纯减法。

### M0-01｜修复默认部署 AI 不可用与计费配置死锁（P0）
- **对应审计问题**：默认 `deploy/.env.example`（`MODEL_USAGE_REQUIRED=false`）启动后所有 AI 能力因 `receipt_integrity_keyring_required` 报错；`MODEL_USAGE_DEFAULT_HARD_LIMIT=true` 锁死无预算新家庭；`deploy/README.md` 漏列生产必填变量且媒体文档自相矛盾。
- **整改方案**：
  1. 在 [preflight.py](../../backend/app/services/model_usage/preflight.py#L254-L294) 为 `ENVIRONMENT=local` 且 `MODEL_USAGE_REQUIRED=false` 提供明确的“无回执签名轻量模式”或本地自动生成回执 keyring（复用 `credential_keyring_store.py` 机制），不再无条件抛 `receipt_integrity_keyring_required`。
  2. 移除 [factory.py](../../backend/app/ai/runtime/factory.py#L259-L270) 中硬编码的 `model_usage_required=True`，统一尊重 `settings.model_usage_required`；同步检查 [ai_audio/service.py](../../backend/app/services/ai_audio/service.py#L399-L440)、[ai/images/jobs.py](../../backend/app/ai/images/jobs.py#L654)、[search/hybrid.py](../../backend/app/services/search/hybrid.py#L262)、[search/jobs.py](../../backend/app/services/search/jobs.py#L1707)。
  3. 修复 [policies.py](../../backend/app/services/model_usage/policies.py#L301-L312) 与 [reservations.py](../../backend/app/services/model_usage/reservations.py#L203-L210)：`monthly_budget_cny is None` 时不得初始化 `hard_limit_enabled=True` 导致全家锁死。
  4. 更新 [deploy/README.md](../../deploy/README.md) 补齐生产环境变量列表，删除第 111 行关于 nginx `/media` 代理的矛盾描述。
- **验收**：用干净 `deploy/.env.example` 启动后，Owner 配置好 Provider 即可直接完成对话、生图、能力测试；运行 `npm run backend:test:service` 相关用例。

### M0-02｜修补安全边界与部署暴露面（P1）
- **对应审计问题**：SSRF `ipv4_mapped`（`[::ffff:100.100.100.200]` / `100.64.0.0/10`）绕过；出口代理模式下非流式 HTTP 与 WebSocket 未做 IP Pinning；Compose 暴露 `3306/9000/9001` 到 `0.0.0.0`；生产环境未校验 `QDRANT_API_KEY` 与 `JWT_SECRET` 强度；WS 票据未绑定 `sid` 且异常未关闭会话。
- **整改方案**：
  1. 在 [network_policy.py](../../backend/app/services/family_model_settings/network_policy.py#L172-L187) 的 `classify_ip()` 首行解包 `if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None: address = address.ipv4_mapped`。
  2. 在 [transport.py](../../backend/app/services/family_model_settings/transport.py#L426-L440) 与 L554-L560，让 `EgressProxyHttpDialer.request()/download()` 和 `PinnedWebSocketDialer.connect()` 复用 `PinnedProxyBackend` 固定已授权 IP，消除代理侧二次 DNS 解析；移除 redirect 拦截前多余的 `Location` DNS 解析（L663/L680）。
  3. 修改 [docker-compose.yml](../../deploy/docker-compose.yml#L19-L41)：将 MySQL `3306`、MinIO `9000/9001` 绑定改为 `127.0.0.1`（与 Qdrant 一致）。
  4. 在 [config.py](../../backend/app/core/config.py#L203-L263) 生产校验中增加 `JWT_SECRET` 最小长度（≥32）与启用 Qdrant 时的 `QDRANT_API_KEY` 非空校验。
  5. 在 [access_tickets.py](../../backend/app/services/access_tickets.py#L136-L164) 为实时语音 WS 票据绑定 `sid` 并在建连时校验 `AuthSession` 有效；在 [api/ai_audio.py](../../backend/app/api/ai_audio.py#L660-L680) 用幂等 `teardown_session` 与 `try ... finally` 包裹循环，捕获 malformed JSON、检查 `session.expires_at` 并确保统一释放会话、取消进行中轮次并收口 lease；[nginx.conf](../../frontend/nginx.conf#L85-L86) 现有的 HSTS 与 CSP 策略属于 `test_nginx_security.py` 锁定的生产反代 TLS 安全契约，本阶段保持不动。
- **验收**：新增单测覆盖 `[::ffff:100.100.100.200]`、`[::ffff:100.64.0.1]`、`[::ffff:127.0.0.1]` 全部被拦截；覆盖代理 IP pinning 与 WS 畸形帧清理。

### M0-03｜修复后端 4 处核心业务静默算错账与崩溃 Bug（P1）
- **对应审计问题**：
  - (a) 建/改菜谱静默把 `unit` 改成 `default_unit` 却不换算 `quantity`；改食材单位/换算表不查菜谱和采购引用导致全家推荐页 400。
  - (b) 成品食物库存扣到 0 不清空 `expiry_date`，导致 overview 统计和 AI 把空成品报成“有库存且临期”。
  - (c) 自由文本采购项默认 `unit="份"` 导致入库时触发数学死锁。
  - (d) `POST /api/food-plan/{id}/complete` 未拦截菜谱型食物；`POST /api/meal-logs` 允许 `servings <= 0`；`GET /api/activity-logs` 日期筛选未走 `clock.py` 差 8 小时。
- **整改方案**：
  1. 修改 [recipe_ingredient_refs.py](../../backend/app/services/recipe_ingredient_refs.py#L61-L70)：若提交了 `unit` 且不同于 `ingredient.default_unit`，调用 `ingredient_units` 换算并按库表精度（`Numeric(10, 2)`）量化校验，不支持的单位或换算后低于存储精度（`<= 0.00`）均在入库前返回结构化 422 错误，绝不静默篡改单位或写入 `0.00` 坏行。
  2. 修改 [api/ingredients.py](../../backend/app/api/ingredients.py#L179-L200) 与 [ai_operations/ingredients.py](../../backend/app/services/ai_operations/ingredients.py#L80-L92)：仅当实际变更 `default_unit` 或移除受支持单位时，检查计量型 `InventoryItem`、`RecipeIngredient`、`ShoppingListItem` 是否引用了**被移除的单位**（排除 `not_track_quantity` 食材/待买项，也不阻塞备注修改或新增换算）；引用被移除单位则拒绝变更并列出冲突项。
  3. 修改 [food_stock.py](../../backend/app/services/food_stock.py#L187-L255)：库存归零时清空 `food.expiry_date = None`；修改 [inventory_overview.py](../../backend/app/services/inventory_overview.py#L327-L331) 统计 `expiring_count` 排除 `tone == "empty"`；修改 [ai/tools/catalog/inventory.py](../../backend/app/ai/tools/catalog/inventory.py#L202-L203) 及 `read_available/expiring/expired/summary` 排除空库存成品。
  4. 修改 [inventory_intake.py](../../backend/app/services/inventory_intake.py#L571-L580) 与前端 `shoppingIntakeModel.ts`：当自由文本待买项携带系统占位单位（空或 `"份"`）并关联到目标食材/成品时，自动切换为目标默认单位（食材支持全量受支持单位选择，成品切为 `food.stock_unit`）打破 `"份"` 死锁；若用户显式输入了其它业务单位（如 `"箱"`），仍严格按单位兼容性校验。
  5. 修改 [food_plan_completion.py](../../backend/app/services/food_plan_completion.py#L115-L225) 显式拒绝 `food.recipe_id is not None`；修改 [schemas/meal_logs.py](../../backend/app/schemas/meal_logs.py#L13) 增加 `servings: Decimal = Field(..., gt=0)`；修改 [api/activity_logs.py](../../backend/app/api/activity_logs.py#L33-L36) 使用 `clock.py` 家庭时区日界转换为 UTC 范围。
- **验收**：逐项补齐定向回归测试（`backend/tests/recipes/`、`inventory/`、`shopping/`、`meal_logs/`、`activity/`、`ai_infra/`）。

### M0-04｜修复 AI 运行时崩溃、竞态与搜索队头饿死（P1）
- **对应审计问题**：`intent_evidence.py` `"一半"` 触发 `KeyError: '半'`；同轮第 2 份草稿在草稿 1 自动执行后抛 `LookupError("确认请求不存在")`；删除/改可见性 AI 会话漏拦 `"cancelling"` 状态；Qdrant 宕机导致 `SearchIndexWorker` 无退避重试饿死 MySQL 规范建索引（另核验 `generate_recipe_draft` 隔离围栏状态）。
- **整改方案**：
  1. 在 [intent_evidence.py](../../backend/app/services/ai_auto_execution/intent_evidence.py#L1224-L1238) 修复含 `'半'` 复合数词解析（如 `"一半"=0.5`、`"一斤半"`/`"两半"` 或安全返回 `None` 不抛 `KeyError`）。
  2. 修复 [draft_capture.py](../../backend/app/ai/workflows/orchestrator/draft_capture.py#L142-L180)、[tools.py](../../backend/app/ai/workflows/orchestrator/tools.py#L245-L251)、[results.py](../../backend/app/ai/workflows/orchestrator/results.py#L76-L95)：仅当存在**待人工确认草稿**时才触发 `enforce_single_draft_per_call` 阻断；草稿 1 已 `auto_executed` 后，草稿 2 正常走完校验并因 `auto_execution_attempted=True` 降级为人工确认审批单，彻底兑现规范契约。
  3. 在 [api/ai.py](../../backend/app/api/ai.py#L268-L305) 将活动运行状态检查扩展为 `{"pending", "running", "cancelling"}`；并复核 [workspace_service.py](../../backend/app/ai/workspace_service.py#L247-L358) 的 `generate_recipe_draft`（已确认在 `main` 上接入 `RunExecutionScope` + `ExecutionFence` + `GuardedChatProvider`，`provider_started=True` 已落库，无需改动）。
  4. 修改 [search/jobs.py](../../backend/app/services/search/jobs.py#L792-L814)：为失败任务增加指数退避（按 `updated_at + backoff` 过滤或新增 `next_retry_at`），并将 **MySQL 规范文档任务（`search_profile_id IS NULL`）** 与 **Qdrant 向量/删除任务** 拆分独立领取配额（至少保留 1 个槽位永远专供 MySQL 规范建索引），彻底杜绝 Qdrant 宕机拖垮常规搜索。
- **验收**：运行 `npm run backend:test:ai` 和 `npm run backend:test:search`，补充双草稿、`"买一半盒牛奶"`、Qdrant 故障下新实体仍能被 MySQL 关键字搜到的集成测试。

### M0-05｜修复前端 4 个立即影响使用的 P1 Bug（P1）
- **对应审计问题**：桌面食材详情页因隐藏挂载移动端 Popover 锁死滚动和 `Tab` 焦点；手机端全站无退出登录入口且横屏强制锁死；直接落地 `ingredients` 页 `foods=[]` 导致成品采购降级和扣减退化；前端菜谱卡片忽略状态型食材误报缺料；全站零 React `ErrorBoundary`。
- **整改方案**：
  1. 修改 [IngredientWorkspace.tsx](../../frontend/src/components/ingredients/IngredientWorkspace.tsx#L786-L811)：改为由 `isPhoneViewport` 条件渲染 `<IngredientDetailPage>` 或 `<IngredientWorkspaceMobileDetailPopover>`，不再同时挂载两棵树。
  2. 修改 [FamilyMobileView.tsx](../../frontend/src/features/family/FamilyMobileView.tsx#L157-L184) 与 [AppShell.tsx](../../frontend/src/app/AppShell.tsx#L571)：在移动端“家庭 → 我的账号”中正式提供「退出登录」按钮（带二次确认）；在 [shell.css](../../frontend/src/styles/shell.css#L104-L123) 移除强制全站横屏拦截遮罩（或仅在极矮高度做柔和提示而非锁死界面）。
  3. 修改 [appNavigationModel.ts](../../frontend/src/app/appNavigationModel.ts#L532-L538) 在 `ingredients` 页开启 `needsFoods: true`（或在打开 `ShoppingIntakeDialog` / 点击成品扣减前先 `ensureQueryData(queryKeys.foods)`）；修改 [components/recipes/workspaceModel.ts](../../frontend/src/components/recipes/workspaceModel.ts#L169-L190) 将 `inventoryStates` 纳入 `not_track_quantity` 食材可做性判定（与后端一致）。
  4. 新增 `frontend/src/app/AppErrorBoundary.tsx`，包裹根应用与 [AppWorkspaceRouter.tsx](../../frontend/src/app/AppWorkspaceRouter.tsx#L10-L12)（检测 `ChunkLoadError` / 动态导入失败时展示友好恢复页与一键刷新按钮）。
- **验收**：运行定向 Vitest + `npm run frontend:typecheck` + `npm run frontend:e2e:p0`（验证 390×844 退出登录、1440×900 食材详情 `Tab`/滚动正常、状态型食材菜谱可做性准确）。

### M0-06｜第一波“纯减法”清理（无风险降噪）
- **删除清单（必须全部删干净）**：
  1. 后端删除已失效的自动执行开关 API（[api/ai_auto_execution.py](../../backend/app/api/ai_auto_execution.py#L70-L160) 仅保留 `POST /api/ai/operations/{operation_id}/revert`）、删除 [services/ai_auto_execution/settings.py](../../backend/app/services/ai_auto_execution/settings.py) 读写旧表逻辑与 `repos/ai_auto_execution.py`、删除 `routing.py` 中对 `evaluate_draft` 的重复二次评估；新增 Alembic migration 删除 `ai_auto_execution_preferences` 与 `ai_family_auto_execution_policies` 两张废表；删除前端 `features/ai-auto-execution/` 下的 5 个死设置组件及对应 CSS（保留 `useAiOperationRevert`）。
  2. 删除 760 行未开放的 `composite_operation` 死代码（`services/ai_operations/composite.py`、`draft_specs/composite.py` 及注册引用），同步更新 [docs/ai-assistant-standards.md](../../docs/ai-assistant-standards.md#L456)。
  3. 删除 `services/ai_operations/draft_specs/{profiles,planning}.py` 中被 [registry_specs.py](../../backend/app/services/ai_operations/registry_specs.py#L28-L36) 静默覆盖掉的 4 个死 `_execute_*` 函数，改为显式直接绑定真实 receipt 执行器。
  4. 删除前端零生产引用的历史遗留文件（`frontend/src/lib/helpers.ts`、`seed.ts`、`mockAi.ts`、`types.ts` 及仅测它们的孤立测试）和 [App.tsx](../../frontend/src/App.tsx#L15-L22) 顶部 11 个未使用静态 import。
- **验收**：`npm run backend:quality`、`npm run frontend:quality`、`npm run frontend:build`、`npm run backend:migrate` 全部通过；确认净代码量明显下降。

---

## 四、Milestone 1（M1）：立起唯一 Domain Write Service 内核，彻底消除 REST/AI 双写

> **核心原则**：一次只迁 1 个业务域，每域/每切面 1 个独立可控小 PR（共拆为 **12 个小 PR：`PR-M1-01` ～ `PR-M1-06C`**）。Domain Write Service 负责**按全局锁序锁定目标 → 校验归属/`row_version` 与业务不变量 → 写 ORM → 写 `ActivityLog`（及必要 `ActivityHighlight`）→ 入队 `SearchIndexJob`**，**不负责 `commit()`**（事务边界留在 REST Route 或 `DraftCommitCoordinator`）。

### M1 小 PR 执行进度表（12 个小 PR）

| 编号 | 对应任务 | 核心主题 | 范围 | 依赖 | 状态 |
| --- | --- | --- | --- | --- | --- |
| **PR-M1-01** | M1-01 | `Food` 唯一写内核（`food_writes.py`）+ `Recipe ↔ Food` 同步与 `pending_image_job_id` 时序修复 + 删 `_load_food_for_recipe` | 纯后端 | M0 (#153) | `[x] 已合入 (#154)` |
| **PR-M1-02A** | M1-02 | `ShoppingListItem` 唯一写内核（`shopping_writes.py`）+ `OPEN-002` 同目标同单位合并 + 精度/单位校验 + AI 合并撤销保护（注：按 #76 首页动态契约，待买 CRUD 保持纯审计不刷首页动态，`SHOPPING` 动态专供采购入库） | 纯后端 | PR-M1-01 | `[x] 已合入 (#157)` |
| **PR-M1-02B** | M1-02 | 放开 AI 购物清单自由文本待买项 + Skill 文档与前端 `AiShoppingListDraftView` 适配 | 前后端 | PR-M1-02A | `[x] 已合入 (#158)` |
| **PR-M1-03A** | M1-03 | `FoodPlanItem` 唯一写内核（`food_plan_writes.py`）+ `OPEN-001` 防重 + 保护已关联餐食计划 + 补齐 6 处搜索索引 + 暴露 `row_version`（Expand） | 纯后端 | PR-M1-01 | `[x] 已合入 (#160)` |
| **PR-M1-03B** | M1-03 | 前端接入 `FoodPlanItem.row_version` + 后端 `PATCH/DELETE /api/food-plan/{id}` 强制 OCC（Switch） | 前后端 | PR-M1-03A | `[x] 已合入 (#161)` |
| **PR-M1-04A** | M1-04 | `MealLog` 写内核收口 + 多菜/参与人修复 + 可选 `participant_user_ids` + 做菜/餐食评分语义统一 | 后端为主 | PR-M1-03A | `[x] 已合入 (#163)` |
| **PR-M1-04B** | M1-04 | 彻底删除坏掉的 `InventoryDeductionSuggestion` 死表、阻塞查询与前后端契约（纯减法 + Alembic 迁移） | 迁移+前后端 | PR-M1-04A | `[x] 已合入 (#164)` |
| **PR-M1-05A** | M1-05 | `Recipe` & `Ingredient` 写内核（`recipe_writes.py` / `ingredient_writes.py`）+ 追踪模式切换联动未完成待买项 | 纯后端 | PR-M1-01, 02A | `[x] 已合入 (#165)` |
| **PR-M1-05B** | M1-05 | 统一 `AICacheScope` 单一事实源 + 补齐 `"recipe"` 与撤销作用域动态推导（前后端锁步） | 前后端 | PR-M1-05A | `[x] 已合入 (#166)` |
| **PR-M1-06A** | M1-06 | OCC 基础层：`recipes.row_version` 迁移 + `bump_recipe_collection` + 全量 AI 读工具暴露 `rowVersion`（Expand） | 迁移+前后端 | PR-M1-05A | `[x] 已合入 (#167)` |
| **PR-M1-06B** | M1-06 | REST 餐食计划完成、做菜完成与菜谱更新切换整数 `expected_row_version`（含旧 `localStorage` 会话兼容） | 前后端 | PR-M1-03B, 06A | `[x] 已合入 (#168)` |
| **PR-M1-06C** | M1-06 | AI 全链路切换 `expectedRowVersion` + 升级 `commit_coordinator` 重试校验 + 删旧时间戳 OCC 代码（Contract） | 后端 AI+测试 | PR-M1-06A, 06B | `[x] 已合入 (#169)` |
| **M1 后置修复** | M1 收口 | 10 项外审问题 + 3 轮双审计与 MySQL 8.4 并发死锁/快照加固 | 前后端 | PR-M1-06C | `[x] 已合入 (#170)` |

### M1-01｜收口 `Food` 写入内核与 `Recipe ↔ Food` 同步契约
- **新建**：`backend/app/services/food_writes.py`（提供 `create_food`、`update_food`、`set_food_favorite`）。
- **核心修正**：
  1. 统一强制执行 `selfMade` / `recipe_id` 保护规则与同步图保护，REST（[api/foods.py](../../backend/app/api/foods.py)）与 AI（[ai_operations/foods.py](../../backend/app/services/ai_operations/foods.py)）全部委托给 `food_writes.py`。
  2. `set_food_favorite` 统一补齐 `enqueue_search_index_job(entity_type="food")`；统一 `scene_tags` / `flavor_tags` 合并逻辑。
  3. 修复 [recipe_food_sync.py](../../backend/app/services/recipe_food_sync.py#L61-L74)：仅在**首次创建**关联 Food 时设置默认 `category="家常菜"` / `source_name="家庭厨房"`，后续编辑菜谱**不再覆盖用户已自定义的分类和来源**，并同步更新 `scene_tags`；锁定被认领的孤儿 `selfMade` Food，修正误报 `"自动创建家常菜"` 日志。
  4. 修复 [api/recipes.py](../../backend/app/api/recipes.py#L334-L363) 与 L409-L427 的 `pending_image_job_id` 执行时序：统一先 `ensure_food_for_recipe` 再 `attach_image_generation_job_to_entity`，避免同步漏图或被空 `media_ids` 清空。
- **删除清单**：删除 `api/foods.py` 与 `ai_operations/foods.py` 中重复的 ORM 写入与校验分支。
- **验收**：REST + AI 食物创建/更新/收藏/同步契约测试全过，覆盖 AI 尝试创建 `selfMade` 或覆盖菜谱图被拒。

### M1-02｜收口 `ShoppingListItem` 写入内核与去重规则（解决 `OPEN-002`）
- **新建**：`backend/app/services/shopping_writes.py`（提供 `create_or_merge_shopping_item`、`update_shopping_item`、`set_shopping_item_done`、`delete_shopping_item`）。
- **核心修正**：
  1. 在写入入口统一校验：`quantity > 0`；成品 `Food` 强制 `validate_food_stock_quantity_precision`（不再允许 AI 写 2 位小数或把 `0` 静默变 `1`）；绑定食材/成品时立刻校验 `unit` 合法性（不再拖到结账才失败）。
  2. **彻底解决 `OPEN-002`**：在同家庭下，新增未完成待买项若已存在相同 `(ingredient_id / food_id)` 且同 `unit` 且 `done=False` 的项，默认**合并累加数量并拼接来源说明**（支持显式 `merge_strategy="merge" | "separate"`，默认 `merge`），并同时支持批量入库时按合并后的唯一目标处理，消除 `duplicate_request_item` 报错。
  3. 放开 AI 购物清单支持自由文本待买项（与 REST 一致），不再因为用户说“买卷保鲜膜”或“买瓶生抽”强迫走建档审批。
  4. 统一补齐 `ActivityHighlight`（解决前端待买变更后首页动态不同步）。
- **删除清单**：删除 `api/shopping_list.py` 与 `ai_operations/shopping.py` 中的重复 ORM 写入和 `_canonical_shopping_quantity` 静默容错。
- **验收**：补齐重复添加合并、成品小数校验、非法单位拦截、自由文本待买项单测。

### M1-03｜收口 `FoodPlanItem`（餐食计划）写入内核（解决 `OPEN-001`）
- **新建**：`backend/app/services/food_plan_writes.py`（提供 `create_plan_items`、`update_plan_item`、`delete_plan_item`、`mark_plan_items_cooked`）。
- **核心修正**：
  1. **解决 `OPEN-001`**：同家庭、同 `plan_date`、同 `meal_type`、同 `food_id` 且状态为 `planned` 时，拒绝重复插入或按幂等返回既有项（返回明确提示），杜绝搜索页出现两条无法区分的同名计划。
  2. REST `PATCH/DELETE /api/food-plan/{id}` 全面接入 `expected_row_version` OCC（废弃 `base_updated_at=None` 裸改）。
  3. 禁止 `PATCH` 将已 `cooked` 且关联 `meal_log_id` 的计划直接改回 `planned/skipped` 并清空 `meal_log_id`；`DELETE` 禁止直接硬删已关联餐食记录的计划（需通过撤销餐食或显式解绑完成）。
  4. **补齐全部搜索索引钩子**：`mark_plan_items_cooked`、餐食撤销还原计划状态、[recipe_cook_completion.py](../../backend/app/services/recipe_cook_completion.py#L682-L763) 自动创建 Food 与完成计划均入队 `SearchIndexJob`；在 `food_writes.py` / `recipe_writes.py` 改名时，级联为关联 `FoodPlanItem` 入队搜索刷新。
  5. 同步修正 [draft_specs/planning.py](../../backend/app/services/ai_operations/draft_specs/planning.py#L77) 过期审批提示文案。
- **删除清单**：删除 `api/recipe_meta.py` 与 `ai_operations/meal_plans.py` 中重复计划写逻辑。

### M1-04｜收口 `MealLog` 写入内核与评分/参与人语义统一
- **重构/扩展**：统一收口到 `backend/app/services/meal_log_writes.py`（覆盖新建、追加、更新详情、更新评分）。
- **核心修正**：
  1. `append_meal_log_entries` 统一强制校验同餐次不重复 `food_id`（覆盖 `food_plan_completion` 与 `recipe_cook_completion`）。
  2. AI `meal_logs.py` 复用统一写内核，修复关联 `planItemId` 只核对 `food_entries[0]` 导致多菜餐食报错的 Bug；修复仅改备注/心情/照片时错误校验历史退场参与人的 Bug；关联完成计划时走 `food_plan_writes.mark_plan_items_cooked` 补齐活动日志与搜索索引。
  3. **统一评分语义**：将 `MealLogFood.rating`（0.5–5.0）定为单次用餐体验事实来源；[recipe_cook_completion.py](../../backend/app/services/recipe_cook_completion.py#L720) 落库时将做菜评分同步写入 `MealLogFood.rating`；推荐引擎统一聚合餐食与做菜评分，不再各自孤立。
  4. 为 `POST /api/meal-logs/record` 与 `POST /api/food-plan/{id}/complete` 增加可选 `participant_user_ids` 参数（默认当前操作人，不再硬编码无法修改）。
  5. **删除坏掉的遗留 `InventoryDeductionSuggestion`**：该功能不仅未除以 `recipe.servings` 算错倍数、前端无消费入口，还误阻塞 AI 撤销——在本项中彻底停写并移除阻塞判断（后续 M2 通过统一库存直接扣减）。
- **删除清单**：删除 `api/meal_logs.py`、`ai_operations/meal_logs.py` 重复写分支及 `_build_deduction_suggestions` 死逻辑。

### M1-05｜收口 `Recipe` 与 `Ingredient` 写入内核
- **新建**：`backend/app/services/recipe_writes.py` 与 `backend/app/services/ingredient_writes.py`。
- **核心修正**：
  1. 消除 `ai_operations/recipes.py` ~150 行从 `api/recipes.py` 复制的建/改菜谱代码；AI 更新菜谱/食材同步补齐 `pending_image_job_id` 支持；AI 更新食材统一复用 `lock_inventory_targets`。
  2. 在 `transition_ingredient_tracking_mode`（[ingredient_inventory_state.py](../../backend/app/services/ingredient_inventory_state.py#L582-L676)）中，同步更新该食材尚未完成的 `ShoppingListItem.quantity_mode`（及默认展示标签），消除模式切换后的残留脏状态。
  3. 在 `AICacheScope`（[ai_revert/coordinator.py](../../backend/app/services/ai_revert/coordinator.py#L50-L52) 与前端契约）补齐 `"recipe"`；在 [inventory_operation_ref.py](../../backend/app/services/ai_revert/adapters/inventory_operation_ref.py#L242) 补齐 `"food"` 缓存失效域。
- **删除清单**：删除 `ai_operations/recipes.py` 与 `ai_operations/ingredients.py` 中直接操作 ORM 的重复实现。

### M1-06｜全链路 OCC 统一到整数 `row_version`，淘汰 AI `baseUpdatedAt`
- **整改方案**：
  1. 全面将 AI 草稿、审批恢复、重试校验与 `DraftCommitCoordinator` 对 `Food`、`Ingredient`、`ShoppingListItem`、`MealLog`、`FoodPlanItem` 的并发版本校验切换为整数 `expected_row_version`（与 REST 一致）。
  2. 同步更新 [commit_coordinator.py](../../backend/app/services/ai_operations/commit_coordinator.py#L1090-L1135) 的重试逻辑：按动作语义区分全量更新与显式 patch，并在锁定目标后再读取最新状态。
- **删除清单**：删除 `assert_updated_at_matches` 等时间戳比对辅助函数及旧冲突文案分支。
- **验收**：运行全量 `npm run backend:test:service`、`npm run backend:test:ai` 与 `aiWorkspaceContracts.test.ts`。

---

## 五、Milestone 2（M2）：核心领域模型重构——统一库存批次 + 统一撤销 + 生命周期 + 分页

> **目标**：根治“三套库存本体分裂”“无归档/无成员退场”“全表无分页”三大长期瓶颈。严格按 **Expand → Backfill → Switch → Contract** 四步推进，共拆解为 **10 个可控小 PR（`PR-M2-01` ～ `PR-M2-06`）**、**4 个 Alembic 迁移**。

### M2 小 PR 执行进度表（10 个小 PR）

| 编号 | 对应任务 | 核心主题 | 迁移 | 依赖 | 状态 |
| --- | --- | --- | :---: | --- | --- |
| **PR-M2-01** | M2-01 | `inventory_items` + `foods`（含 `default_unit`/`default_storage`）+ `meal_log_record_operations` 扩展、幂等 Backfill 与 `ingredient_id` NULL 隔离守卫 | Mig 1 (`j3e4f5a6b7c8`) | M1 (#170) | `[x] 本 PR 落地` |
| **PR-M2-02A** | M2-02 | 统一库存批次核心读写同源 Switch（库存/入库/盘点后端/概览/序列化/搜索/AI 读） | 无 | PR-M2-01 | `[ ] 待开始` |
| **PR-M2-02B** | M2-02 | 餐食/计划完成扣成品库存（含 `linked_ingredient_id` 与撤销联动）+ AI `inventory_operation` 成品化 + 盘点多批次前端 | 无 | PR-M2-02A | `[ ] 待开始` |
| **PR-M2-02C** | M2-02 | 首页临期提醒纳入成品食物 + 3 个临期操作接口泛化支持 `food_id` + 食材页计数隔离 | 无 | PR-M2-02A | `[ ] 待开始` |
| **PR-M2-03** | M2-03 | Contract 纯减法：删除 `foods` 7 个旧库存列与 `food_stock.py` + AI Skill/契约与前端档案去库存旁路 | Mig 2 | PR-M2-02B, 02C | `[ ] 待开始` |
| **PR-M2-04A** | M2-04 | 直接 REST 写口补 `InventoryOperation` 台账 + 统一 1h 撤销窗 + REST 快记纯净守卫 + `AIRevertCoordinator` 锁序/权限/扫描修复 | 无 | PR-M2-03 | `[ ] 待开始` |
| **PR-M2-04B** | M2-04 | 新增 `RecipeCookLog` 整单撤销（批次+餐食+计划全回滚 + 下游过滤 `reverted` + 前端撤销 UI） | Mig 3 | PR-M2-04A | `[ ] 待开始` |
| **PR-M2-05A** | M2-05 | DB 强约束 + `foods/ingredients/recipes` 软归档闭环 + `ActivityAction.DELETE/ARCHIVE` 与消除 4 处重复动态 | Mig 4 | PR-M2-04B | `[ ] 待开始` |
| **PR-M2-05B** | M2-05 | 成员停用/移除/转交 Owner/重置密码 + CLI + Refresh Token 复用吊销 + 家庭/成员忌口接入推荐引擎 | 无 | PR-M2-05A | `[ ] 待开始` |
| **PR-M2-06** | M2-06 | `inventory`/`shopping-list`/`meal-logs` 分页与默认窗口 + 推荐/发现/洞察 SQL 下推 + 活跃撤销索引化 + 搜索 `total` 修正 | 无 | PR-M2-05B | `[ ] 待开始` |

### M2-01｜统一库存批次模型：Expand + Backfill（按决策 D1）
- **Schema 设计（Alembic Migration 1）**：
  1. 扩展 `inventory_items` 表：
     - 新增 `target_type`（`'ingredient' | 'food'`，默认 `'ingredient'`）；
     - 新增 `food_id`（FK `foods.id ON DELETE CASCADE`，可空，建索引 `(family_id, food_id)` 与 `(family_id, target_type)`）；
     - 将 `ingredient_id` 改为可空；
     - 增加数据库 `CheckConstraint`：`(target_type = 'ingredient' AND ingredient_id IS NOT NULL AND food_id IS NULL) OR (target_type = 'food' AND food_id IS NOT NULL AND ingredient_id IS NULL)`；
     - 增加数量防负约束：`quantity >= 0 AND consumed_quantity >= 0 AND disposed_quantity >= 0 AND consumed_quantity + disposed_quantity <= quantity`。
  2. 扩展 `foods` 表：
     - 新增 `default_unit`（由 `TRIM(stock_unit)` 回填）与 `default_storage`（由 `TRIM(storage_location)` 回填），使成品档案与 `Ingredient` 完全对称并支撑 `unit_conversions` 及 0 库存默认配置；
     - 新增可选 `linked_ingredient_id`（FK `ingredients.id ON DELETE SET NULL`），解决牛奶/鸡蛋/豆腐等双角色项联动；
     - 新增可选 `default_low_stock_threshold`（`Numeric(10, 2)`，非负约束）与 `unit_conversions`（`JSON`，默认空数组），让成品食物支持低库存提醒和单位换算（如箱↔盒）。
  3. 扩展 `meal_log_record_operations` 表：新增可选 `inventory_operation_id`（FK `inventory_operations.id ON DELETE SET NULL`），为 `PR-M2-02B` 记餐扣库撤销联动预留外键。
  4. 编写幂等 Backfill 迁移脚本：将所有现有 `foods.stock_quantity > 0` 的成品/速食/包装记录迁移为对应的 `inventory_items(target_type='food', food_id=food.id)` 初始批次，保留 `expiry_date`、`storage_location`、`inventory_last_confirmed_*` 事实，并输出前后总量与过期日守恒断言。
- **验收**：在 SQLite 与真实 MySQL 8.4 执行 `alembic upgrade head` 与对账脚本，确认历史库存数量/过期日 100% 守恒，且既有只认 `ingredient_id` 的查询不会因回填成品批次报错或串行。

### M2-02｜统一库存读写与业务闭环：Switch
- **整改方案**：
  1. **读路径切换**：[inventory_overview.py](../../backend/app/services/inventory_overview.py)、盘点读取 [inventory_reconciliation.py](../../backend/app/services/inventory_reconciliation.py)、AI 库存读取工具（[ai/tools/catalog/inventory.py](../../backend/app/ai/tools/catalog/inventory.py)）全部统一从 `InventoryItem`（`ingredient` + `food`）与 `IngredientInventoryState` 读取。
  2. **写路径切换**：采购入库（`inventory_intake.py`）、盘点提交、直接入库/消耗/销毁接口（`POST /api/foods/{id}/stock/*` 与 `POST /api/inventory/*`）、临期延后/复核/批量销毁（`inventory_expiry_actions.py`）全部统一操作 `InventoryItem`（按 FEFO 扣减，自动记录 `consumed_quantity`/`disposed_quantity`）。
  3. **打通餐食记录扣成品库存**：在 REST `POST /api/meal-logs/record`、`POST /api/food-plan/{id}/complete` 与 AI 记餐中统一支持可选 `deduct_food_stock=True`（按 FEFO 扣减 `InventoryItem(target_type='food')` 并写入同一事务 `InventoryOperation` 台账）；若 `Food.linked_ingredient_id` 已配置，可选联动扣减对应食材批次。
  4. **首页临期提醒纳入成品食物**：升级前端 [inventoryActionModel.ts](../../frontend/src/features/inventory/inventoryActionModel.ts) 与后端接口，让临期牛奶、酸奶、速食直接进入首页“今天需要处理”并支持延后/复核/销毁。
- **验收**：成品食物多批次买进（不同过期日）、喝完旧批后自动显露新过期日、首页临期卡片处理、低库存提醒全部跑通。

### M2-03｜清理旧成品内联库存：Contract
- **删除清单（Alembic Migration 2）**：
  1. 确认 M2-02 全量回归稳定后，新增 migration 删除 `foods` 表的 7 个旧库存冗余列：`stock_quantity`、`stock_unit`、`expiry_date`、`storage_location`、`inventory_last_confirmed_at`、`inventory_last_confirmed_by`、`inventory_confirmation_source`。
  2. **彻底删除 [services/food_stock.py](../../backend/app/services/food_stock.py)** 及其平行逻辑；序列化层中如前端仍需汇总展示字段（如 `current_stock_summary`），统一由批次实时聚合计算输出只读派生字段。
  3. 更新 AI `food-profile` Skill：移除通过编辑食物档案改库存的旁路规则，成品食物库存增减销毁全部归口 `inventory_analysis`。
- **验收**：搜索全仓无 `food.stock_quantity` 写入残留；`npm run backend:quality` & `npm run frontend:quality` 全通过。

### M2-04｜统一撤销（Undo/Revert）体系与补齐 `RecipeCookLog` 撤销
- **整改方案**：
  1. **补齐旁路台账**：让直接 REST 库存写接口（`POST /api/inventory/{consume,dispose}`、`POST /api/foods/{id}/stock/{restock,consume,dispose}`）统一通过 `apply_inventory_quantity_operations` 写入 `InventoryOperation` 台账，消除“直接扣库存不能撤销、无操作历史”的断层。
  2. **统一时间窗（按决策 D2）**：抽取统一常量 `DOMAIN_REVERT_WINDOW_SECONDS = 3600`（1 小时），REST 与 AI 共享同一规则。
  3. **加固 REST 快速记餐撤销**：将 [api/meal_log_recording.py](../../backend/app/api/meal_log_recording.py#L122) 切换为 `require_pristine_target=True`（检测到后来新增了照片、评分或额外菜品时返回结构化冲突并提示手动编辑，绝不静默抹掉他人数据）。
  4. **新增 `RecipeCookLog` 撤销**：提供 `POST /api/recipes/cook-logs/{id}/revert`（1 小时内原执行人或 Owner 可撤销）：在单事务内按锁序回补关联 `InventoryOperation` 扣减的批次、回滚新建/追加的 `MealLog` 项、将关联 `FoodPlanItem` 还原为 `planned`，并写审计日志与搜索刷新。
  5. **修复 `AIRevertCoordinator` 并发与语义缺陷**：
     - 统一锁序为 `AITaskDraft → AIOperation → Membership → Domain`（与 `DraftCommitCoordinator` 一致，消除死锁风险）；
     - 将 [inventory_operation_ref.py](../../backend/app/services/ai_revert/adapters/inventory_operation_ref.py#L203-L204) 与 `simple_meal.py:48-49` 中的权限错误改为返回 403 `revert_forbidden`，不再误判为 409 永久阻塞；
     - 优化 `_later_inventory_operation_is_dependency`（L151-166）在 SQL 层增加 `entity_id.in_(...)` 过滤，消除全家庭表扫描；给 `SimplePlanRevertAdapter` 补 `selectinload(FoodPlanItem.food)`。
- **验收**：覆盖直接扣库存撤销、做菜完成整单撤销（批次+餐食+计划全还原）、多人并发编辑后撤销冲突保护、跨角色权限拦截测试。

### M2-05｜数据库强约束、软归档、成员完整生命周期与忌口落地
- **Alembic Migration 3**：
  1. 清理潜在历史脏重复后，添加 `UniqueConstraint("family_id", "user_id")` on `memberships`、`UniqueConstraint("meal_log_id", "food_id")` on `meal_log_foods`、`CheckConstraint` on `shopping_list_items`（`NOT (ingredient_id IS NOT NULL AND food_id IS NOT NULL)` 且 `quantity > 0`）与 `meal_log_foods`（`servings > 0`）。
  2. 给 `foods`、`ingredients`、`recipes` 增加 `archived_at`（可空 `DateTime`，带 `(family_id, archived_at)` 索引）。
  3. 给 `memberships`（或 `users`）增加可选成员级 `food_avoidances` / `food_preferences` JSON 字段（默认空数组）。
  4. `ActivityAction` 补充 `DELETE`（及 `ARCHIVE`），消除删除动作全记成 `UPDATE` 的错账；统一单次复合业务动作只发射 1 条主 `ActivityHighlight`（避免完成一次计划刷出 2 条重复首页动态）。
- **业务逻辑补齐**：
  1. **软归档/恢复**：提供 `POST /api/{foods,ingredients,recipes}/{id}/archive` 与 `/restore`，默认列表/推荐/搜索过滤已归档项，历史 `MealLog` / `RecipeCookLog` 仍正常显示原名称与图片。
  2. **成员生命周期 API**：在 [api/family.py](../../backend/app/api/family.py) 补齐：Owner 停用/移除成员（同步吊销该成员全部 `AuthSession`）、Owner 权限转让、Owner 为成员重置临时密码（强制下次登录改密）及 CLI 重置 Owner 密码脚本；修复 [api/activity_logs.py](../../backend/app/api/activity_logs.py#L52-L53) 与 `activity_highlights.py` 通过 `User` 表映射历史操作人姓名（加 `selectinload` 消除 N+1）；在 [auth_sessions.py](../../backend/app/services/auth_sessions.py#L147-L158) 补齐超宽限期旧 Refresh Token 复用检测→吊销整条 `AuthSession` + 清除 Cookie。
  3. **让忌口真正生效**：将 `Family.food_avoidances`（及合并后的成员过敏/忌口）接入 [api/foods.py](../../backend/app/api/foods.py#L361-L452)（`GET /api/foods/recommendations`）与 [recipe_recommendations.py](../../backend/app/services/recipe_recommendations.py#L164-L274)，过滤或强降权命中忌口的食物与菜谱。
- **验收**：覆盖成员移除后会话立即失效且历史日志姓名不丢、归档后不影响旧餐食、设置家庭忌口后推荐页不再出现对应食材菜谱。

### M2-06｜全核心接口分页与默认活跃窗口（根治长期使用变慢）
- **整改方案**：
  1. `GET /api/inventory`：新增 `include_exhausted: bool = False`（默认只返有余量批次）与 `limit` / `offset`。
  2. `GET /api/shopping-list`：新增 `status: Literal["open", "done", "all"] = "all"`、`done_limit: int = 50`（未完成全量返回，已完成默认只返最近 50 条并支持分页加载）。
  3. `GET /api/meal-logs`：新增 `date_from`、`date_to`、`limit: int = 50`、`offset: int = 0`（返回 `total` 与 `has_more`）。
  4. `GET /api/foods/recommendations`、`GET /api/recipes/discovery`、`GET /api/meal-logs/insights`：在 SQL 层下推时间窗口（如近 90 天餐食记录、仅查有余量批次与未归档实体），禁止把家庭终生全表拉进 Python 内存。
  5. 优化 [repos/meal_log_record_operations.py](../../backend/app/repos/meal_log_record_operations.py#L163-L186)：在 SQL `WHERE` 中直接过滤 `revertible_until >= current`，真正用上已建的复合索引。
  6. `GET /api/search`（[api/search.py](../../backend/app/api/search.py#L76-L109)）：同步扣减被已删实体过滤掉的条数，修正返回 `total` 失真。
- **验收**：构造 1,000+ 历史餐食/已用完库存/已完成采购的压测 fixture，确认首页与各核心列表响应体与查询行数保持常数级。

---

## 六、Milestone 3（M3）：AI 架构瘦身与交互提效

> **目标**：保留“模型无写工具 + 服务端门禁 + 1 小时撤销 + Fencing”的优秀护栏，砍掉高维护税低收益的复杂性，显著改善真实用户交互效率。

### M3-01｜重构免确认策略门禁（按决策 D3）
- **问题根因**：[intent_evidence.py](../../backend/app/services/ai_auto_execution/intent_evidence.py)（1,245 行）用字面正则和精确 DB 名邻接去校验自然中文，漏拒高、维护税极重，且在 5 个 policy 和 4 个 executor 里复制了严格 `set(payload)` 键集。
- **整改方案**：
  1. 保留现有的硬性服务端安全门禁：
     - 仅限白名单内 5 个可逆低风险动作（`food.set_favorite`、`meal_log.rate_food`、`shopping_list.safe_write`、`meal_log.simple_create`、`meal_plan.simple_create`）；
     - 严格数量与范围硬限（如 ≤5 项、仅既有实体、不扣库存/不删数据/无外部副作用）；
     - 单条用户消息最多自动执行 1 次（`auto_execution_attempted` 锁门禁）；
     - 必须绑定有效已注册 1 小时 Revert Adapter，提交后卡片醒目展示「一键撤销」。
  2. 用**轻量结构化明确性校验**替代正则逐词核对：要求草稿由对应 draft tool 严格 Pydantic 校验通过、模型声明 `explicit_complete | explicit_context_resolved` 且无 `ambiguityCodes` / `defaultedFields`、所有目标 ID 均经本轮真实读工具或当前 UI 上下文溯源属于当前家庭。
  3. 将重复的 `set(payload)` 允许字段清单统一收口到各动作的 Pydantic Schema 定义，不再跨 9 个文件手写同步。
  4. 当 `policy_auto` 提交遇到版本冲突或领域校验失败时，改为优雅降级为**可编辑人工确认审批单**（携带 `currentValue` 和 `recoveryHint`），不再直接把草稿标死失败。
- **删除清单**：删除 [intent_evidence.py](../../backend/app/services/ai_auto_execution/intent_evidence.py) 中约 1,000 行中文正则解析器、同义词/量词硬编码表与 [draft_capture.py](../../backend/app/ai/workflows/orchestrator/draft_capture.py#L35-L103) 的 70 行位置修补垫片。
- **验收**：更新 `backend/tests/ai_evals/cases/core.jsonl`，验证“今天午饭吃了番茄炒蛋帮我记一下”“冰箱牛奶没了买2盒牛奶”等自然中文能稳定命中免确认且可一键撤销；模糊意图/超限操作仍稳定降级人工确认。

### M3-02｜消灭“5 轮连续审批”——开放批量建档与理顺 Skill 边界
- **整改方案**：
  1. **放开批量建档审批**：后端 `execute_ingredient_profile_draft` 已支持批量 `operations`，同步为 `food_profile` 补齐轻量批量创建支持；更新 `recipe-draft/SKILL.md`、`ingredient-profile/SKILL.md`、`inventory-analysis/SKILL.md`、`shopping-list/SKILL.md`，当缺少多种食材/食物时，允许**单次草稿批量建齐**（1 次确认 → 恢复主流程 → 1 次主草稿确认），将 5+ 轮审批压到最多 2 轮。
  2. **修补 Skill 契约裂痕**：
     - 给 `meal-record/skill.yaml` 补齐 `meal_plan.read_existing` 与 `meal_plan.read_by_id`；
     - 清理 `food-profile/skill.yaml` 与 `meal-planning/skill.yaml` 在“安排外卖晚餐”上的路由冲突，将计划编排统一归口 `meal_plan`；
     - 基于 M2 统一库存，把成品食物入库/消耗/销毁全部归口 `inventory_analysis`，同步更新 [docs/ai-assistant-standards.md](../../docs/ai-assistant-standards.md#L194) 与各 `skill.yaml`；
     - 评估在 `cooking_assistant` 放开只读 `ui.propose_actions` 快捷动作「将缺料加入待买清单 / 跳转完成做菜」，打通做菜页断崖。
- **验收**：`CULINA_AI_EVAL_REPORT_PATH=.artifacts/ai-skill-eval-report.json npm run backend:test:ai-evals` 与 `npm run backend:check:ai-evals` 全通过。

### M3-03｜解除 `ai/` ↔ `services/ai_operations/` 双向循环与拆分 `WorkspaceGraphRunner`
- **整改方案**：
  1. 确立单向分层：`api` → `ai/workflows` → `services/ai_operations` → `services/<domain>_writes` → `repos/models`。将 `ai_operations` 反向引用的纯工具/Schema 公共定义下沉到 `services/ai_contracts/`（或 `schemas/`），彻底消除 38 条反向 import 和 32 处函数内延迟 import（加一个轻量 pytest AST 分层守卫防止回退）。
  2. 将 2,098 行的 [runner.py](../../backend/app/ai/workflows/runner.py) 按单一职责拆成 3 个清晰协作组件：`GraphOrchestrationEngine`（图构建与节点执行）、`RunStreamDispatcher`（SSE 队列与心跳/取消生命周期）、`ApprovalResumeCoordinator`（审批与补充输入恢复）。
  3. 把 [workspace_service.py](../../backend/app/ai/workspace_service.py#L187-L365) 内联的 180 行 `generate_recipe_draft` 迁出到独立执行模块，让 `workspace_service.py` 回归纯门面。
- **删除清单**：删除 32 处循环规避延迟导入与 `runner.py` 冗余转发包装。

### M3-04｜AI 运行时稳定性、资源边界与 Trace 自动清理
- **整改方案**：
  1. **有界 SSE 线程池 + 优雅停机**：用固定上限 `ThreadPoolExecutor`（如 `max_workers=16`）替代 [runner.py](../../backend/app/ai/workflows/runner.py#L1662-L1735) 的无上限裸线程，并在 [main.py](../../backend/app/main.py#L162-L173) `lifespan` 关闭时通知取消并等待排空。
  2. **Trace 自动清理与写放大优化**：把 `prune_ai_trace_records()` 接入后台低频维护任务（默认保留 14 天）；让 [tracer.py](../../backend/app/ai/observability/tracer.py#L234-L267) 与 [llm_exchange.py](../../backend/app/ai/observability/llm_exchange.py#L502-L535) 继承 `ExecutionFence` 并批量缓冲非关键 span 写入，降低每轮对话 DB 提交次数。
  3. 优化 [checkpoint.py](../../backend/app/ai/workflows/checkpoint.py#L121-L205)：`put_writes()` 改为单次批量 upsert，`list()` 消除 N+1 `get_tuple()`。
  4. 修复 [api/ai.py](../../backend/app/api/ai.py#L627-L654) `stream_ai_timeline_events` 鉴权顺序（先 `require_ai_conversation_access`，再查 `AIConversationEvent`）。

---

## 七、Milestone 4（M4）：基础设施、计费与媒体减重（回归“家庭自托管”定位）

> **目标**：让普通家庭在单台 NAS / 2C4G VPS 上低门槛部署、长期运行不爆盘、图片加载快、重启不杀任务。

### M4-01｜模型用量计费分级瘦身（按决策 D4）
- **整改方案**：
  1. 引入清晰配置 `MODEL_USAGE_MODE=off | simple | strict`（默认自托管为 `simple`）：
     - `simple`：每次模型调用后异步/轻事务记录一条简洁用量日志（家庭、成员、能力、模型、token/耗时、按可选单价估算费用）供月度统计展示；**跳过预留槽位、HMAC 回执签名、`retireAfter` 密钥悬崖与复杂对账机**。
     - `off`：完全关闭计费统计，零额外表写入。
  2. 删除死代码 `ProviderUsageReceiptQueue`（[receipts.py](../../backend/app/services/model_usage/receipts.py#L449-L502)）及未使用的 `MODEL_USAGE_RECEIPT_QUEUE_SIZE` 环境变量。
  3. 同步简化前端 `features/model-usage` 在 `simple` 模式下的展示（只保留月度消耗总览、按能力/成员分布与请求记录，隐藏企业级“异常对账/回执故障/计费恢复”运营界面）。
  4. *后续跟进（按 D4 确认）*：运行稳定后如无需 `strict` 模式，单开一个纯删除 PR 裁撤重计费子系统（预计净删 Backend ~1.5 万行、Frontend ~8 千行）。

### M4-02｜媒体性能、浏览器缓存与孤儿对象垃圾回收
- **整改方案**：
  1. **消除读取与上传放大**：
     - [services/media.py](../../backend/app/services/media.py#L60-L79) 将 `Minio` 客户端改为进程级单例；`ensure_media_bucket()` 仅在启动初始化执行（不再在 `_put_media_object` 里每传 1 张图调 8 次 MinIO 管理接口）。
     - `read_media_asset_content()`（L279-299）与 [api/media.py](../../backend/app/api/media.py#L267-L304) 改为分块 `StreamingResponse`（不再把 30MB 原图整块读进 Python 内存），减少一次冗余 `stat_object`。
     - `_read_validated_upload()` 增加 Pillow `Image.MAX_IMAGE_PIXELS` 防像素炸弹限制与真实解码校验（不再把损坏文件放行落库）。
  2. **恢复浏览器图片缓存**：图片内容本身不可变（每次上传新 ID），将媒体访问改为**按小时窗口稳定的签发 URL（或稳定路径 + 校验短期媒体访问 Cookie）**，并响应 `ETag` + `Cache-Control: private, max-age=86400, immutable`，彻底告别每次翻页重复下载家庭照片。
  3. **解决共用 `file_path` 问题并落地孤儿回收 + 家庭配额**：
     - [recipe_food_sync.py](../../backend/app/services/recipe_food_sync.py#L75-L98) 同步菜谱图片到食物时，不再复制指向同一 `file_path` 的两行 `MediaAsset`（改为引用计数校验或由食物序列化时回落读取关联菜谱媒体）。
     - 新增后台低频 `MediaGarbageCollector` 任务：清理 `entity_type IS NULL` 超过 24 小时且无其他 `MediaAsset` 引用同一 `file_path` 的 MinIO 原图/变体与 DB 行；增加可配置单家庭存储空间上限（如默认 2GB）。

### M4-03｜修复启动竞态、容器构建与运维约束
- **整改方案**：
  1. **消灭多 worker / 滚动发布杀任务 Bug**：将 [ai/images/jobs.py](../../backend/app/ai/images/jobs.py#L1377-L1384) 与 [search/jobs.py](../../backend/app/services/search/jobs.py#L2639-L2646) 的启动恢复改为严格按 `locked_at < stale_cutoff` 回收，**彻底移除 `include_all_running=True`**。
  2. **解耦容器启动竞态**：[backend/Dockerfile](../../backend/Dockerfile#L17) 明确 `migrate` 与 `serve` 职责（或在 `initialize_configured_admin` / `ensure_media_bucket` 加 MySQL 咨询锁/幂等冲突忽略）；默认连接池从 `20+30` 下调至 `8+12`（更契合自托管场景并避免多进程打爆 MySQL 151 上限）。
  3. **轻量化依赖部署**：淘汰从 Go 1.21 源码编译 2023 版 MinIO 的 [deploy/minio/Dockerfile](../../deploy/minio/Dockerfile)，改用受维护对象存储镜像，同时为极简自托管提供 `MEDIA_STORAGE_BACKEND=local`（本地卷直存，零 MinIO 依赖）与 `SEARCH_VECTOR_BACKEND=disabled`（零 Qdrant 依赖）的官方一键轻量 `docker-compose.lite.yml`。

---

## 八、Milestone 5（M5）：前端结构性减负与真·移动优先 PWA

> **目标**：让前端真正做到“手机随手记、超市断网能看、家人协同不打架、维护不靠堆 CSS”。

### M5-01｜逐工作台消灭“桌面 + 移动 DOM 双树同时挂载”
- **实施策略**：按工作台分 6 个小 PR（顺序：`Ingredient`（M0 已修详情页，补齐 Hub）→ `Food` → `Home` → `AI` → `MealLog` → `Family`），统一采用 `isPhoneViewport` JS 条件渲染（复用 `ModelUsageWorkspace` 已有模式）。
- **同步补齐跨端体验对齐**：
  1. 手机端 `吃什么`（[FoodMobileView.tsx](../../frontend/src/components/foods/FoodMobileView.tsx#L70-L313)）补齐周计划切换入口，并真正接入一直传了却未绑定的 `onOpenPlanDialog`。
  2. 对齐 [AiMobilePage.tsx](../../frontend/src/components/ai/AiMobilePage.tsx#L244-L352) 与桌面端行为：补齐 `isAiUnavailable` 发送禁用、`isVisionUnavailableForAttachments` 视觉提示、清理键盘动画 `setTimeout` 泄漏，统一 `runEvents`/`isThinking` 判定函数。
- **删除清单**：每迁完 1 个工作台，顺手删除该工作台用于隐藏双树的 `.desktop-only` / `.mobile-only` 冲突 CSS，持续压低 7.6 万行 CSS 体量。

### M5-02｜拆解首屏全表瀑布、消除空转轮询与补齐家庭轻量协同
- **整改方案**：
  1. **首页分层加载**：移除 [App.tsx](../../frontend/src/App.tsx#L788-L796) 阻塞全站的 splash，先展示骨架屏/壳体；首页首屏仅优先请求 `family`、`members`、`foodRecommendations`、`foodPlan(本周)`、活跃临期摘要与 `activityHighlights(5)`，不再首屏全量拉取 `mealLogs`、`recipes` 全表；配合 M2-06 分页接口改造列表页为服务端分页/加载更多。
  2. **停掉空闲空转轮询**：修改 [useAiImageJobMonitor.ts](../../frontend/src/hooks/useAiImageJobMonitor.ts#L193-L204) ——仅在登录首检发现存在 `queued/running` 任务，或用户主动发起生图/搜索重建后启动 3s 轮询，任务清零后立刻停表。
  3. **隔离缓存键与补全失效范围**：将 [queryKeys.ts](../../frontend/src/api/queryKeys.ts#L11-L85) 剩余全部核心业务 key 加上 `familyId`；在 [cacheInvalidation.ts](../../frontend/src/api/cacheInvalidation.ts) 补齐 `Ingredient` / `Shopping` / `Recipe` / `Food` 遗漏的关联失效（`inventoryOverviewRoot`、`foodPlanRoot`、`searchRoot`、`mealLogs`、`activityHighlights`）。
  4. **多人家庭轻量协同**：为高频并发协同面（**待买购物清单**、**本周餐食计划**）在页面处于前台激活时开启 15s 轻量轮询（配合 ETag / `refetchIntervalInBackground: false`）与窗口聚焦刷新，让夫妻/家人逛超市勾选清单时彼此秒级可见。

### M5-03｜收口重复业务计算、`context: any` 与浏览器返回栈
- **整改方案**：
  1. **消除前端重复业务引擎**：菜谱可做性直接消费后端返回的 `availability` 摘要，逐步删除 `components/recipes/workspaceModel.ts` 与 `lib/ingredientUnits.ts` 中与 Python `Decimal` 存在精度/时区漂移的重复计算逻辑。
  2. **合并 `FoodWorkspace` 与 `EatWorkspace` 重复弹层**：食物详情抽屉、快速记餐弹窗（目前 4 处重复）收口到统一组件与单一任务入口，消除桌面/首页/搜索跳进两套不同抽屉的割裂感。
  3. **消灭 `context: any`**：将 [App.tsx](../../frontend/src/App.tsx#L798-L799) 与 [AppWorkspaceRouteComposition.tsx](../../frontend/src/app/AppWorkspaceRouteComposition.tsx#L15-L56) 的 150 字段无类型对象拆成按路由惰性挂载的强类型组件（不激活的 tab 不再每帧预构造 JSX）。
  4. **补齐浏览器 History 集成**：将主 Tab 与关键 `EatTask` 映射到轻量 URL 路径/query（如 `/eat?task=cook&id=...`），按手机返回键先关闭抽屉/任务页再回退标签页，不再一按返回直接退出 PWA；安全包裹 [useAppNavigationState.ts](../../frontend/src/app/useAppNavigationState.ts#L26) 的 `localStorage` 访问。

### M5-04｜落地真正可用的厨房离线 PWA（`sw.js`）
- **整改方案**：
  1. 重写 [frontend/public/sw.js](../../frontend/public/sw.js#L1-L22)（或接入 `vite-plugin-pwa` / Workbox）：
     - 静态构建产物（JS/CSS/图标/字体）使用版本化 Cache Storage 预缓存与旧缓存清理；
     - 为只读高频厨房接口（`/api/shopping-list`、`/api/recipes`、`/api/inventory/overview`、`/api/food-plan`）采用 `NetworkFirst` 缓存（仅缓存 200 JSON，切家庭/登出时主动清空 API Cache，严防串户泄漏）；
     - 断网时顶部展示克制的「离线查看模式」提示条，允许超市里顺畅查看购物清单、厨房里翻看当前菜谱；写操作明确提示“联网后提交”。
- **验收**：Chrome DevTools 切 Offline 后，刷新页面可正常打开应用壳并查看最近同步的购物清单与菜谱；退出登录后确认 API Cache 已被清空；运行全量 `npm run frontend:quality && npm run frontend:build && npm run frontend:e2e:p0`。

---

## 九、建议的执行纪律与验证矩阵

每完成一个编号任务（如 `M0-01`），按以下最小闭环收口再进入下一项：

| 改动类型 | 必跑验收命令 | 额外人工/集成检查 |
| --- | --- | --- |
| 后端核心逻辑/路由/安全 | 定向 `pytest` + `npm run backend:test:service` + `git diff --check` | 核对 REST 与 AI 行为一致、无漏 `family_id` 隔离 |
| 数据库 Alembic 迁移（M0-06, M2） | `cd backend && .venv/bin/alembic heads` + `npm run backend:migrate` + `backend/scripts/check_alembic_migrations.py` | 真实 MySQL 执行升级 + 历史数据回填对账 |
| AI 契约 / Skill / Runtime（M0-04, M1, M3） | `npm run backend:test:ai` + `npm run backend:test:ai-evals` + `npm run backend:check:ai-evals` + `aiWorkspaceContracts.test.ts` | 验证至少 1 组自然中文免确认与批量建档流程 |
| 混合检索（M0-04, M1, M2-06） | `npm run backend:test:search` | 模拟 Qdrant 不可用验证 MySQL 关键词索引不被饿死 |
| 前端组件/状态/样式（M0-05, M5） | 定向 Vitest + `npm run frontend:typecheck` + `check:style-tokens`（改 CSS 时）+ `npm run frontend:build` | 390×844（手机）与 1440×900（桌面）真实路径检查 + `npm run frontend:e2e:p0` |

---

### 后续推进节奏

`M0`（#153）、`M1`（`PR-M1-01` ~ `PR-M1-06C` + 后置审计修复 #170）与 `M4`（#155/#156/#159/#162）已全部合入 `main`。当前已正式启动 **`M2`**（10 个小 PR），自 `PR-M2-01` 起按依赖顺序持续推进。
