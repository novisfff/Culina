---
name: meal-planning
description: 处理“今天/今晚吃什么”的即时餐食推荐，以及未来或指定日期餐食计划的创建、修改、删除和状态变更；不记录已吃餐食、不执行做菜扣库存、不生成购物清单或菜谱正文。
---

# 餐食计划 Skill

## 用户目标

- 回答“今天/今晚吃什么”的即时推荐，或创建、修改、删除和更新未来/指定日期的餐食计划。
- 推荐和正式计划参考当前库存、临期食材与最近餐食，并绑定当前家庭真实 Food 或 Recipe。

## 不适用范围

- 已经发生的用餐记录交给 `meal_log`；按菜谱实际做菜并扣库存交给 `recipe_cook`。
- 不生成购物清单、菜谱正文或自由 Food 标题。
- “安排/作为今天晚餐/放到今晚菜单/加到今天安排里”，以及未出现明确过去时词的当天即将用餐表达（如「今晚吃两份」「中午吃 X」「买了 5 份今晚吃 2 份」）一律归入餐食计划（`meal_plan`），**不得**提前扣减库存，也**不得**创建 `meal_log`；只有明确说「吃了/刚吃完/已吃/记录一餐」才涉及 `meal_log`。

## 工作模式

- `query`：无明确计划范围的“今天吃什么/推荐一餐”使用即时推荐。读取库存、临期、最近餐食并调用 `meal_plan.recommend_today` 返回 1 到 3 个真实候选，不创建审批。
- 只有本轮 `food.search` 和 `recipe.search` 都实际返回空结果时，才可基于库存中的真实 Ingredient ID 调用 `meal_plan.propose_from_inventory`；该卡片只是餐食想法，不是 Food、Recipe 或正式计划。
- `create`：有日期、天数、餐别或“安排/制定/生成”语义时进入正式计划，调用 `meal_plan.create_draft`（统一使用 `meal_plan_operation.v1` 的 `operations[]`，新增项填 `action="create"` 与 `payload`）。
- `update`：修改、删除和状态变更前读取真实目标，草稿带 `action`、`targetId`、`expectedRowVersion`（来自工具返回的 `rowVersion`）；状态变更只能是 `planned`、`skipped`。完成计划交给 `meal_log` 或 `recipe_cook`，关联餐食记录后才能成为 `cooked`。
- `mealType` 只能是 `breakfast`、`lunch`、`dinner`、`snack`。多日排期直接参考 `kitchen.read_planning_snapshot` 返回的 `upcomingCalendar` 日期星期对照表。

## 前置条件

- 推荐项必须有工具返回的真实 `foodId` 或 `recipeId`；名称、图片、分类、制作时间等由工具按真实 ID 补齐。
- 正式计划的 `foodId` 来自 `food.search` 或 `food.read_by_id`，标题与 Food 名称一致；`recipeId` 只使用该 Food 已关联的真实菜谱，否则为 `null`。
- 修改计划用 `meal_plan.read_existing(ids=[...])` 或列表查询定位；历史 artifact 只有摘要时先调用 `workspace.read_artifact` 读取完整 `operations`。
- `FoodPlanItem` 是家庭共享计划，读取和修改按当前家庭隔离，日期按家庭时区解释；家庭成员可共同维护，不访问其他家庭的计划。

## 候选处理

- `food.search` 和 `recipe.search` 只做候选召回；同日同餐多条计划、计划范围或修改目标不明确时调用 `human.request_input`。
- 正式计划需要的 Food 不存在时不得提交自由标题或虚构 ID，进入 `missing_food` handoff；不要在本 Skill 中调用或伪造 `food_profile` 草稿。
- 缺失食材提醒能匹配真实 Ingredient 时绑定真实 ID；不能匹配时可保留名称作为提醒，但不能假装已建档。
- 即时推荐优先临期库存并避免近期重复；候选理由必须能追溯到工具结果。
- 库存想法必须逐个绑定当前家庭真实 Ingredient ID，并展示当前可用性；不能生成虚假的 Food ID、Recipe ID 或餐食计划项。任一搜索仍有真实候选时必须优先处理真实库候选，不能调用库存想法 Tool。

## Handoff

- `missing_food`：正式计划所需 Food 不存在时，若当前同一任务同时需要建档（与可选入库）并排餐且关键字段明确（或可在单次 `human.request_input` 问清），**优先联合 `food_profile` 使用组合暂存模式**（`stageInChangeset=true` + `tempRefKey` + `dependsOnRefs` + `$ref:<key>` + `changeset.submit`），打包成 1 张组合方案单让用户一次确认；仅当缺失项多且需先分步确认再决定后续安排时，再走 typed `continuation`（`requiredDraftType=food_profile`，审批后恢复 `meal_plan`，state 使用 `meal_missing_food.v1`）。
- continuation state 只保存目标名称、日期、餐别和简短 instruction；Food 审批成功后恢复本 Skill，再由模型基于真实 Food 生成餐食计划草稿。
- 用户目标是“安排并记录”（如「把棒约翰意面安排为今天晚餐并记录已吃」）且关键信息明确时，优先与 `meal_log` 联合采用组合暂存模式（本 Skill 暂存 `meal_plan.create_draft(stageInChangeset=true, tempRefKey="plan_...")`，`meal_log` 暂存 `action="create"` 且 `planItemId="$ref:plan_..."`，再 `changeset.submit` 打包为 1 张组合方案单一次确认）；若分步执行则保留原始完整目标，计划审批完成后由 Orchestrator 基于审批 artifact 和原始目标决定是否注入 `meal_log`，不能在本草稿中藏自由格式后续指令，也不能自动生成下一草稿。
- 用户接受 `meal_idea_proposal` 时开启新的 `recipe_draft` 用户轮次；提案本身不走 approval continuation，也不能直接创建 MealPlan。

## 审批规则

- 即时推荐是只读终态，不生成草稿。
- `meal_idea_proposal` 同样是只读终态；必须先经用户动作进入菜谱整理并完成菜谱审批，之后正式计划才能引用真实实体。
- 正式计划仅通过 `meal_plan.create_draft`；模型始终只生成 Draft。draft_then_confirm 等待真实用户决定；draft_then_policy 只生成 Draft，服务端在 evidence/authorization/allowlist/limits/version/revert-adapter 全通过才提交，否则降级人工确认。Composite/Continuation 始终人工确认；确认或策略提交前不写正式 `FoodPlanItem`。
- 调用 Draft Tool 时，只在顶层 `arguments.intentEvidence`（与 `arguments.draft` 平级）填写可选的四档证据，不能放进 `arguments.draft` 或 `arguments.draft.payload`。`sourceQuotes` 只引用当前用户消息（仅最后一条，不摘抄历史轮消息）并只覆盖动作与原话值（新增计划：`operations[0].action`、`operations[0].payload.date`、`operations[0].payload.mealType`）；`resolutionSources` 只使用当前 UI、本轮 Tool 输出或成功读取的 Artifact 并只覆盖实体 ID（如 `operations[0].payload.foodId`、修改/删除时的 `operations[0].targetId`，严禁编造 `runtime:timeContext`）；已通过「今天/明天/后天/周几」等原话时间词写入 `sourceQuotes` 的日期字段不要再列入 `defaultedFields`；歧义与默认值分别放入明确数组，不编造缺失事实。
- 事实陈述、称赞或可能的未来打算不等于写入请求；不要因为草稿合理就把它标记为执行请求。四档定义以 Tool schema 中的 `INTENT_CLARITY_MODEL_DESCRIPTION` 为准。
- continuation 只负责恢复能力；运行时不得在审批成功后自动生成或提交下一个草稿。

## 用户反馈

- 即时推荐说明库存、临期和避重依据；正式计划草稿前说明日期范围、餐别和候选来源。
- Food 缺失时说明先补真实 Food，再恢复当前计划，不声称已经安排成功。
- “安排并记录”优先合并为 1 张组合方案单向用户说明将先创建餐食安排再关联记录已吃；分步执行时先确认计划，之后再处理用餐记录并关联真实 `planItemId`。
- 库存想法要明确说明“尚未创建菜谱或计划”，用户接受后下一步只是整理菜谱草稿。
