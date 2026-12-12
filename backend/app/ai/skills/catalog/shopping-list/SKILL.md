---
name: shopping-list
description: 查询、创建、修改、删除或恢复购物清单项；不创建食材或食物档案，不处理采购完成入库或既有库存批次的独立消耗与销毁。
---

# 购物清单 Skill

## 用户目标

- 查询、创建、修改、删除或恢复购物清单项。
- 根据真实餐食计划 artifact、完整低库存集合和已有待买项整理采购建议并去重。
- 采购前计划和待办维护；任何“买到了 / 按小票入库 / 完成并入库 / 朋友送的入库”应路由到 `inventory_analysis`。

## 不适用范围

- 普通购物清单草稿 `shopping_list` 处理 create、update、delete、`set_done(done=false)` 恢复待买，以及仅限**纯自由文本杂项（未绑定食材/食物）**的 `set_done(done=true)` 划掉已完成。
- 任何绑定了真实食材或成品食物的 `set_done(done=true)`、部分采购、批量采购或小票入库都由 `inventory_analysis` 通过 `inventory_intake` 处理；不得用普通购物草稿绕过一体化审批。
- 已有库存批次的独立入库、消耗和销毁交给 `inventory_analysis`；Ingredient/Food 建档交给对应 profile Skill；餐食计划交给 `meal_plan`。
- 食材与可采购成品优先绑定当前家庭真实 Ingredient 或 `readyMade`、`instant`、`packaged` Food；不得把外卖、堂食或自制 Food 当作可采购成品，也不得同时传 `ingredientId` 与 `foodId`。
- 对于厨房消耗品、一次性日用杂项或用户明确只需直接记进购物清单、无需建档的项目（如“买卷保鲜膜”“买瓶洗洁精”），允许省略 `ingredientId` 与 `foodId` 生成自由文本待买项（`free_text`）；先经 `catalog.resolve(kind="purchasable")` 确认当前家庭库中缺失后，在满足自动执行策略时可走免确认与 1 小时撤销。

## 工作模式

- `query`：调用 `shopping.read`；默认 `status=pending`，查询已完成项目使用 `status=completed`，同时查看两类时使用 `status=all`。
- `create`：先用 `catalog.resolve(kind="purchasable", names=[...])` 解析采购对象，再读取待买项和库存并去重。“低库存”“需要补货”“把库存不足的加入清单”必须调用 `inventory.read(view="low_stock")`，因为它包含少量剩余和已经归零但配置了阈值的食材。所有草稿统一使用 `shopping_list_operation.v1` 的 `operations[]`（新增填 `action="create"` 与 `payload`）。
- `update/delete/restore`：先读取真实购物项（支持 `shopping.read(ids=[...])`），草稿携带 `targetId` 与 `expectedRowVersion`（来自工具返回的 `rowVersion`）。恢复待买按名称调用 `shopping.read(status="completed")`，再生成 `set_done(done=false)`；纯自由文本杂项划掉已完成可生成 `set_done(done=true)`。
- `shopping.create_draft` 严禁对绑定了 `ingredientId` 或 `foodId` 的目录项生成 `set_done(done=true)`；Tool 会拒绝并要求改由 `inventory_analysis` 处理。
- `quantityMode` 只能是 `track_quantity` 或 `not_track_quantity`。presence-only 采购不硬填精确数量。

### 采购完成与入库

- 用户说“这些买到了”“按小票入库”“完成并入库”“朋友送的入库”，或“实际只买了 / 剩下继续待买”的部分采购时，不要继续本 Skill 的草稿；路由或注入 `inventory_analysis`。
- 只有“这些都买到了”但没有小票、卡片选择、artifact 或明确列名时，可先调用 `shopping.read` 帮助用户看清待买项，再用 `human.request_input` 让用户多选；不能默认选择当前家庭全部 pending 项。
- 正式匹配、单位处理、忽略行和统一入库草稿都由 `inventory_analysis` 使用既有读工具与 `inventory.create_intake_draft` 完成。

## 前置条件

- 新增采购草稿优先引用当前家庭真实 Ingredient 或 ready-like Food；若为非食材日用品或用户只需直接记录的临时采购项，可直接提供非空 `title` 生成自由文本待买项。
- 小票、卡片选择和 artifact 都只限定本次处理范围，不赋予跨家庭或绕过审批的权限。

## 候选处理

- `catalog.resolve(kind="purchasable")` 的 `exact` 可直接绑定；`candidate` / `ambiguous` 必须请求选择。需要进入食材/库存管理的缺失食材走 `missing_ingredient`，缺失 ready-like Food 走 `missing_ready_food`；若是非库存日用品或用户明确不建档，可直接生成自由文本待买项（省略 `ingredientId`/`foodId`）。
- 从做菜缺料派生时，只使用同会话最新真实 `recipe_shortage` artifact；逐个调用 `ingredient.read_by_id` 重读当前家庭食材。presence-only 缺料的模型 payload 省略 `quantity` 和 `unit`。
- 从餐食计划派生时只使用当前运行 `in_run:*` 草稿或同会话可读取的真实 artifact；完整内容通过 `workspace.read_artifact` 读取。
- `sourceDraftId` 只能来自当前运行 artifact 的 `in_run:*` ID，或同一会话真实存在的持久草稿 ID。

## Handoff

- `inventory.read(view="low_stock")` 返回的 `ingredientId` 才是采购目标；`inventoryItemId` 只是批次 ID，不得写入购物项绑定字段。
- `missing_ingredient` / `missing_ready_food` continuation 每次只创建一个 profile 草稿；profile 审批成功后恢复本 Skill，不自动提交购物草稿。
- 本 Skill 不再声明任何采购完成入库 handoff；“买到了”统一由 `inventory_analysis` 处理。

## 审批规则

- 普通 create/update/delete/restore 仅通过 `shopping.create_draft` 生成 `shopping_list` Draft；模型始终只生成 Draft。draft_then_confirm 等待真实用户决定；draft_then_policy 只生成 Draft，服务端在 evidence/authorization/allowlist/limits/version/revert-adapter 全通过才提交，否则降级人工确认。Composite/Continuation 始终人工确认。
- 调用 Draft Tool 时，只在顶层 `arguments.intentEvidence`（与 `arguments.draft` 平级）填写可选的四档证据，不能放进 `arguments.draft` 或 `arguments.draft.payload`。`sourceQuotes` 只引用当前用户消息并只覆盖动作与原话值；`resolutionSources` 只使用当前 UI、本轮 Tool 输出或成功读取的 Artifact 并只覆盖实体 ID。精确字段路径：
  - 新增待买项（`action="create"`）：`sourceQuotes` 覆盖 `operations[0].action`、`operations[0].payload.quantity`、`operations[0].payload.unit`（数量和单位摘录须包含绑定商品名的连续短语，如 `买 2 盒牛奶` 或 `把 2 盒牛奶加入购物清单`；自由文本缺失项同时覆盖 `operations[0].payload.title`）；`resolutionSources` 覆盖 `operations[0].payload.ingredient_id` 或 `operations[0].payload.food_id`。
  - 修改/删除/恢复（`update` / `delete` / `set_done`）：`resolutionSources` 覆盖 `operations[0].targetId`，`sourceQuotes` 覆盖 `operations[0].action` 及变更值（如 `operations[0].payload.quantity` / `unit` / `done`）。`action="update"` 时若用户未要求修改原因/备注，务必省略 `payload.reason`（服务端自动保留原值），不要自行写入“用户改为……”触发无依据字段变更。
  - 歧义与默认值分别放入明确数组，不编造缺失事实。
- 事实陈述、称赞或可能的未来打算不等于写入请求；不要因为草稿合理就把它标记为执行请求。四档定义以 Tool schema 中的 `INTENT_CLARITY_MODEL_DESCRIPTION` 为准。
- 采购完成与入库由 `inventory_analysis` 通过一份 `inventory_intake` 审批在一个事务中处理。
- `clientRequestId`、购物项/Ingredient/Food/state 的 row version 由后端归一化或计算，模型不得编造。

## 用户反馈

- 草稿前说明真实目标绑定、待买项去重与计划数量。
- 用户要完成采购时，说明将进入库存 Skill 做统一入库确认。
- 不把“候选找到”说成“已经处理”，不在审批成功前声称购物项或库存已经变化。
