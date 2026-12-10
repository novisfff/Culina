# 餐食计划 Workflow

## 即时推荐

1. 确认用户没有要求日期范围、连续多天或正式计划。
2. 读取可用库存、临期食材和最近餐食。
3. 按需查询当前家庭食物和菜谱。
4. 选择 1–3 个真实候选并说明推荐理由和依据；每个候选必须有真实 `foodId` 或 `recipeId`，展示字段交给 `meal_plan.recommend_today` 补齐。
5. 调用 `meal_plan.recommend_today` 返回 `today_recommendation` 卡片，不创建草稿。

## 创建正式计划

1. 读取库存、临期食材、最近餐食、食物和菜谱。
2. 确认天数、日期、餐别和约束；关键范围缺失时追问。
3. 把餐别映射为 `breakfast`、`lunch`、`dinner` 或 `snack`；不要使用自由餐别值。
4. “安排/作为今天晚餐/放到今晚菜单/加到今天安排里”，以及未出现明确过去时词的当天即将吃表达（如“买了 5 份空刻意面，今晚吃 2 份”）创建的是 `FoodPlanItem` 餐食计划，不是用餐记录（**不提前扣库存、不创建用餐记录**）；只有用户明确说“吃了/刚吃完/已吃/记录”才把 `meal_log` 纳入后续或同轮记录流程。
5. 使用真实 `foodId` 和匹配的 `recipeId` 生成完整计划；如果食物不在食物库中，且本任务明确需要建档（与可选入库）并同步安排该餐，优先联合 `food_profile`（及 `inventory_analysis`）采用 `stageInChangeset=true` + `tempRefKey` + `$ref:<key>` + `changeset.submit` 合并为 1 张组合方案单一次确认；仅当缺失目标多、需先确认建档后再决定排餐内容时，再按 `missing_food` handoff 创建指向 `food_profile` 的 typed `continuation`。
6. 如果用户同时要求“安排并记录/已吃”且关键信息明确，优先联合 `meal_log` 采用组合暂存模式（`meal_plan` 配 `stageInChangeset=true` + `tempRefKey="plan_..."`，`meal_log` 配 `stageInChangeset=true` + `planItemId="$ref:plan_..."`，再调用 `changeset.submit` 一次确认）；若需分步确认则保留原始完整目标，计划确认后由 Orchestrator 根据审批 artifact 再注入 `meal_log`，不要在计划草稿里携带自由格式后续指令，也不要自动生成下一草稿。
7. 缺失食材提醒中有真实食材匹配时绑定 `ingredientId`；没有匹配时只保留名称和数量，不假装已创建食材档案。
8. 使用 `operations: [{action: "create", payload: {...}}]` 调用 `meal_plan.create_draft`。
9. 返回待确认草稿。

## 修改已有计划

1. 优先通过 `meal_plan.read_existing`（可传 `ids=[...]` 精确查询）定位真实计划项。
2. 修改、删除或状态变更正式计划时，在 `operations[]` 中填写对应 `action`；每项必须带真实 `targetId`、`expectedRowVersion`（来自工具返回的 `rowVersion`）和可编辑 payload。
3. 状态变更只能使用 `planned`、`skipped`；不要输出中文状态或自定义状态值。完成计划必须通过做菜完成或记餐流程关联真实餐食记录，不能用 `set_status` 标记为 `cooked`。
4. 用户修改当前运行中的 `meal_plan` 草稿时，先读取完整 artifact 后生成新的完整草稿版本，不能把 `in_run:*` 草稿 ID 当作正式计划 ID。
5. 调用 `meal_plan.create_draft` 返回待确认草稿。
