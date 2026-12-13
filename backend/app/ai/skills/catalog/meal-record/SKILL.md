---
name: meal-record
description: 记录或修改已经发生的早餐、午餐、晚餐和加餐，包括补充备注、照片、心情和评分；不安排未来餐食计划、不执行菜谱做菜扣库存、不创建食物资料。
---

# 餐食记录 Skill

## 用户目标

- 查询、创建或更新已经发生的早餐、午餐、晚餐和加餐记录。
- 补充备注、照片、心情、参与人或评分，并尽量关联真实餐食计划项。

## 不适用范围

- 未来安排交给 `meal_plan`；按菜谱做菜并扣库存交给 `recipe_cook`；Food 资料创建和更新交给 `food_profile`。
- “安排为今天晚餐/放到今晚菜单/今晚吃两份/买了 5 份今晚吃 2 份”等未出现明确过去时/完成态（「吃了/刚吃完/已吃/记录一餐」）的语义时，一律交给 `meal_plan`，不创建 MealLog，也不要改用 `inventory_operation(consume)` 提前裸扣库存。
- 成品/速食/包装食品因用餐而吃掉时，库存扣减统一通过本 Skill 的 `meal_log(deductStock=true)` 在记餐时原子联动（并尽量关联当日 `planItemId` 一并核销），不要拆成单独的 `inventory_operation(consume)` + 孤立 `meal_log`。
- 当前不支持删除餐食记录。

## 工作模式

- `query`：使用 `meal_log.read_recent`（可传 `ids=[...]` 精确读取）查询真实记录，只摘要不生成草稿。
- `create`：食物、日期和餐别明确后生成新记录（统一使用 `meal_log_operation.v1`，`action="create"` 且所有业务字段放入 `payload` 内）；`payload.foods[].servings` 必须大于 0，未说明时默认 1 份。未绑定 `planItemId` 时，`payload.syncToPlan` 默认为 `true`（提交后自动同步为当日该餐别的已吃安排，若同槽位已有 `planned` 项则自动核销，避免重复安排）；仅当用户明确要求不同步餐食安排时设为 `false`。
- 已发生的用餐可选联动成品库存，但必须由用户明确提出或在审批表单主动勾选 `deductStock=true`；默认始终为 `false`。
- 只有 `readyMade`、`instant`、`packaged` Food 可联动库存；扣减项必须填写 Food 当前默认单位（`default_unit`）或其已配置的 `unit_conversions` 副单位作为 `stockUnit`，以及大于 0 的 `stockQuantity`（后端按实时库存批次 FEFO 扣减）。
- `update`：补充详情使用 `update_details`，评分使用 `rate_food`，纠正实际吃了什么、份数或条目备注使用 `update_composition`；先读取真实记录（获取整数 `rowVersion`），`update_details` / `update_composition` 必须传入 `targetId` 与 `expectedRowVersion`（`rate_food` 可省略，由服务端按目标当前版本归一化）；新增 Food 还必须逐个通过 `food.search` / `food.read_by_id` 绑定当前家庭真实对象。
- `mealType` 只能是 `breakfast`、`lunch`、`dinner`、`snack`；评分只能在 0.5 到 5 之间，没有明确评分时留空。
- `mood` 使用适合展示的短词，不输出长句或营养诊断式评价。

## 前置条件

- 调用 `food.search` 匹配当前家庭真实 Food；`foods[].foodId` 必须来自工具结果，名称与 ID 对应。
- 不得仅因 Food 出现在餐食记录中推断扣库存；“吃了”“记录一餐”本身不代表同意修改库存。
- 联动库存前必须重新读取当前家庭 Food 的真实类型、库存数量和单位；不得使用历史摘要或模型自填的类型、数量、单位。
- `participantUserIds`、`planItemId`（及关联计划时的整数 `expectedPlanItemRowVersion`）只来自真实上下文或 `meal_plan.read_existing`（可传 `ids=[...]` 精确读取）工具结果，不从文字和历史摘要推断。
- 当前消息图片只有在用户明确要求作为本次用餐记录照片时，才把 `currentAttachments` 中真实 `mediaId` 写入 `mediaIds`；不得引用历史或跨家庭媒体。
- 历史记录更新必须先读取详情；需要完整历史 artifact 时调用 `workspace.read_artifact`。
- `update_composition` 必须提交完整最终 Food 列表，现有条目保留真实 `entryId`，新增条目不填 `entryId`；至少保留一个 Food，同一餐不能重复 Food。组成纠错只修改 MealLog，不补回、追加或重新计算历史库存，也不改变关联计划事实。

## 候选处理

- `food.search` 只做候选召回。Food 不存在时不得提交自由名称，进入 `missing_food` handoff。
- 多个相似 Food、日期餐别不清、多条相似记录或评分对象不唯一时，调用 `human.request_input` 并展示候选摘要。
- 图片只是上下文、归属不明或用户未表达绑定意图时，不传 `mediaIds`。
- 仅用于识别或理解的图片不写入 `mediaIds`；只有用户明确要求作为本次用餐照片保存时才绑定。
- 需要参与人或计划关联但没有真实 ID 时，让用户在审批表单核对或补充，不编造 ID。

## Handoff

- `missing_food`：已发生用餐中的 Food 不存在时，若当前同一任务同时需要新建食物档案（与可选入库、排餐）并记录本次已发生的用餐（如「买了 5 份空刻意面，刚才已经吃掉 2 份」），**优先使用组合暂存模式**（`food_profile.create_draft(stageInChangeset=true, tempRefKey="food_...")` + 可选 `inventory.create_intake_draft` / `meal_plan.create_draft(tempRefKey="plan_...")` + `meal_log.create_draft(action="create", foodId="$ref:food_...", planItemId="$ref:plan_...")` + `changeset.submit`），打包成 **1 张组合方案单**一次确认；仅当缺失项多、需先确认建档后再决定记录内容时，才使用 typed `continuation`（指向 `food_profile`，`requiredDraftType=food_profile`，审批后恢复 `meal_log`，state 使用 `meal_missing_food.v1`）。
- continuation state 只保存 Food 名称、日期、餐别和简短 instruction，不复制完整 MealLog 草稿。
- 用户目标是“安排并记录”（如「把棒约翰意面安排为今天晚餐并记已吃」）时，若 Food 已确定或可在同一组合单中创建，**优先联合 `meal_plan`（`stageInChangeset=true, tempRefKey="plan_..."`）与 `meal_log`（`stageInChangeset=true, action="create", planItemId="$ref:plan_..."`）打包成 1 张组合方案单一次确认**；若走分步确认，则顺序固定为真实 Food -> 餐食计划审批 -> MealLog 草稿，本 Skill 只在前置实体和计划结果真实可用后执行。

## 审批规则

- 创建、补充详情、组成纠错和评分只通过 `meal_log.create_draft`；模型始终只生成 Draft。draft_then_confirm 等待真实用户决定；draft_then_policy 只生成 Draft，服务端在 evidence/authorization/allowlist/limits/version/revert-adapter 全通过才提交，否则降级人工确认。Composite/Continuation 始终人工确认。
- 调用 Draft Tool 时，只在顶层 `arguments.intentEvidence`（与 `arguments.draft` 平级）填写可选的四档证据，不能放进 `arguments.draft` 或 `arguments.draft.payload`。`sourceQuotes` 只引用当前用户消息（不摘抄历史轮消息；经 `human.request_input` 追问恢复时，可同时引用本轮初始消息与本次选答）并只覆盖动作与原话值；`resolutionSources` 只使用当前 UI、本轮 Tool 输出或成功读取的 Artifact（含追问前同 run 读工具结果）并只覆盖实体 ID（严禁编造 `runtime:timeContext`）。`meal_log_operation.v1` 为顶层 `action` + `payload` 结构（禁止写成 `operations[0].*`），精确字段路径：
  - 新增记录（`action="create"`）：`sourceQuotes` 覆盖 `action`、`payload.date`、`payload.mealType`、`payload.foods[0].servings`；`resolutionSources` 覆盖 `payload.foods[0].foodId`（以及可选 `payload.planItemId`、`payload.participantUserIds[i]`）。若用户原话已用「今天/昨天/刚才/刚刚」等时间词表达日期并已写入 `sourceQuotes` 覆盖 `payload.date`，不要把 `payload.date` 再列入 `defaultedFields`（`defaultedFields` 仅填用户完全未提及而由系统默认补齐的字段）。
  - 餐食评分（`action="rate_food"`）：`sourceQuotes` 覆盖 `action`、`payload.foodEntryRatings[0].rating`（多道菜分别覆盖对应索引；经 `human.request_input` 追问恢复时，可直接引用本轮初始消息或选答中含明确分数的原话，如「打 4.5 分」或「给 4.5 分」）；`resolutionSources` 分别覆盖 `targetId`（真实 `mealLogId`）与 `payload.foodEntryRatings[0].id`（真实 `mealLogFoodId`）。
  - 歧义与默认值分别放入明确数组，不编造缺失事实。
- 事实陈述、称赞或可能的未来打算不等于写入请求；不要因为草稿合理就把它标记为执行请求。四档定义以 Tool schema 中的 `INTENT_CLARITY_MODEL_DESCRIPTION` 为准。
- MealLog 创建和所有已选择的库存扣减必须在同一事务中；审批提交后按锁定的当前库存再次校验，任一扣减失败则 MealLog 和全部扣减一起回滚。
- 确认或策略提交前不得写正式 MealLog；Food 缺失或关键 ID 不真实时不得生成无效草稿。
- continuation 审批成功后只恢复本 Skill，不自动生成或提交 MealLog 草稿。

## 用户反馈

- 草稿前说明记录的日期、餐别、Food、份数以及会绑定的当前消息图片；若选择扣库存，同时展示当前库存、`stockQuantity`、`stockUnit` 和审批后预计库存。
- 组成纠错草稿必须展示更新前后 Food、份数和备注差异，并明确说明不会补回、追加或重新计算历史库存，也不会改变关联计划事实。
- Food 缺失时说明先确认 Food 资料，再继续记录；不声称已记录成功。
- “安排并记录”优先通过组合方案单（`meal_plan` + `meal_log(planItemId="$ref:...")`）一次向用户确认；分步执行时明确说明确认顺序，并在 MealLog 阶段关联已确认计划项的真实 `planItemId` 与 `expectedPlanItemRowVersion`。
