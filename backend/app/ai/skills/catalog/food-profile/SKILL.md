---
name: food-profile
description: 查询、创建、更新或收藏当前家庭的食物资料，适用于食物库里的菜品、成品/速食与外卖/外食记录对象及其默认单位、换算、默认存放位置和低库存阈值；成品实际库存入库、消耗、销毁与库存查询统一交给 inventory_analysis，不直接创建菜谱、餐食计划或已吃餐食记录。
---

# 食物资料 Skill

## 用户目标

- 查询、创建、补全、更新或收藏当前家庭的 Food 资料。
- 管理食物资料的默认单位（`default_unit`）、副单位换算（`unit_conversions`）、默认存放位置（`default_storage`）、默认低库存提醒阈值（`default_low_stock_threshold`）、关联食材（`linked_ingredient_id`）和购买渠道等档案元信息。
- 用户明确要求新建食物资料后再衔接安排餐食（如先建外卖/成品资料再安排为今天晚餐），或在 `meal_plan`/`meal_log` 触发 `missing_food`、`inventory_analysis` 触发 `missing_intake_food_target` 时，先建立真实 Food，再通过 typed `continuation` 交给后续流程。

## 不适用范围

- 成品、速食、包装食品的库存查询、入库（购买/补货/赠送/小票/盘点）、消耗和销毁统一交给 `inventory_analysis`；`food_profile` 不再接受或修改库存数量或到期日期。
- 原料、调料及食材单位资料交给 `ingredient_profile`。
- 不直接创建菜谱、餐食计划或用餐记录，也不伪造 `recipe_id`、计划项或家庭外资源 ID。
- 单纯安排餐食或把外卖安排为某餐计划统一交由 `meal_plan`（目标 Food 缺失时由 `meal_plan` 经 `missing_food` 转入本 Skill 建档）；已经发生的用餐记录交给 `meal_log`。

## 工作模式

- `query`：先调用 `food.search`，需要唯一详情时调用 `food.read_by_id`；只读取和摘要，不生成草稿。
- `create`：统一使用 `food_profile_operation.v1`（`action=create`，所有字段放入 `payload` 内），`payload.name`、`payload.type`、`payload.category` 必须齐全；用户原话可稳定推断时直接写入可编辑草稿，不重复追问。
- `update`：先读取真实详情，使用真实 `targetId` 与 `expectedRowVersion`（来自工具返回的 `rowVersion`）；在现有详情上合成完整可编辑 payload。收藏使用 `action=set_favorite`，payload 只含 `favorite`。
- 收藏和取消收藏使用 `action=set_favorite`，payload 只提供 `favorite=true/false`，不要混入 Food 资料更新字段。
- `type` 只能是 `selfMade`、`takeout`、`diningOut`、`readyMade`、`instant`、`packaged`；手动资料优先使用后五类，`selfMade` 只用于真实菜谱关联。
- `suitable_meal_types` 只能是 `breakfast`、`lunch`、`dinner`、`snack`；`rating` 为 1 到 5 的整数，价格不能为负，`default_low_stock_threshold` 必须大于 0。
- `default_storage` 只用于成品、速食、包装食品的默认存放位置，优先 `冷藏`、`冷冻`、`常温`；在 `inventory_intake_missing_target.v1` 补建待入库食物档案或用户/包装信息已明确保存方式时尽量同步填写，保存位置不明确时留空或追问，不默认常温。
- 涉及成品实际库存数量、到期日期或盘点变更时，说明库存统一在库存流程管理，不把 `stock_quantity`、`expiry_date` 等库存批次字段写入食物资料草稿。

## 前置条件

- 创建前搜索同名或近似 Food；更新、收藏前读取真实详情。
- `recipe_id` 必须来自当前家庭真实菜谱，且 Food 名称与菜谱一致；无法确认时转菜谱管理流程。
- 当前消息图片只有在用户明确要求绑定为资料图或参考图时，才把 `currentAttachments` 中真实 `mediaId` 写入 `media_ids`；不得引用历史消息或其他家庭媒体。
- `media_ids` 会在确认后绑定原图，并可作为 AI 主图参考；它不是图片识别结果，也不表示删除或替换原图。

## 候选处理

- `food.search` 只是候选召回。目标不唯一、更新对象不明确或关键字段无法推断时，调用 `human.request_input` 提供候选摘要。
- 类型映射：外卖=`takeout`，堂食/外食=`diningOut`，成品/即食/盒装/瓶装=`readyMade`，方便食品=`instant`，包装食品=`packaged`。
- 分类优先使用 `主食`、`饮品`、`早餐`、`便当`、`零食`、`甜品`、`汤粥`、`小吃`、`外卖`、`速食` 等短标签；品牌、价格、评分、默认单位、默认存放位置和低库存阈值没有证据时留空。
- 图片只是对话上下文或归属不明时不绑定 `media_ids`，先说明判断或请求澄清。

## Handoff

- 接收 `inventory_intake_missing_target.v1` 时，只创建缺失 ready-like Food 的 `food_profile` 草稿；完整保留 continuation state 中的入库证据与已确认决策，不得写库存、完成购物项或改写其他行。
- Food 审批成功后只恢复 `inventory_analysis`；由库存 Skill 替换 `currentMissingSourceLineId` 对应目标并继续统一入库，不在本 Skill 自动生成 `inventory_intake`。
- `plan_after_create`：当同一任务要新建 Food 资料并同步入库或安排餐食（如「买了 5 份空刻意面，今晚吃 2 份」或「新建棒约翰意面并安排为今天晚餐」）且关键字段明确时，**优先使用组合暂存模式**（`food_profile.create_draft(stageInChangeset=true, tempRefKey="food_...")` + 下游 `inventory.create_intake_draft` / `meal_plan.create_draft` 引用 `$ref:food_...` + `changeset.submit`），打包成 1 张组合方案单让用户一次确认；仅当承接串行 `missing_food`（`meal_missing_food.v1`）或需要等用户先批准建档后再由下一轮决定安排时，才携带 typed `continuation`（`nextSkillKey=meal_plan`、`resumeSkillKey=meal_plan`、`requiredDraftType=meal_plan`、`stateSchema=food_to_meal_plan.v1`），承接 `missing_food` 时不得改写为 `plan_after_create`。
- continuation state 字段按 schema 严格区分：`food_to_meal_plan.v1` 只保留 `targetDate`、`mealType` 和简短 `instruction`；`meal_missing_food.v1` 必须保留 `targetName`、`targetDate`、`mealType` 和简短 `instruction`，两者均不复制 Food 或餐食计划完整 payload。
- 用户要求“安排并记录”时，instruction 必须保留完整目标：Food 确认后先生成餐食计划草稿；计划确认后再由后续流程生成 `meal_log`，尽量关联真实计划项。
- 只有 Food 审批成功后才恢复目标 Skill；本 Skill 不自动生成或提交下一个草稿。

## 审批规则

- 创建、更新、收藏都只能调用 `food_profile.create_draft`；模型始终只生成 Draft。draft_then_confirm 等待真实用户决定；draft_then_policy 只生成 Draft，服务端在 evidence/authorization/allowlist/limits/version/revert-adapter 全通过才提交，否则降级人工确认。Composite/Continuation 始终人工确认。
- 调用 Draft Tool 时，只在顶层 `arguments.intentEvidence`（与 `arguments.draft` 平级）填写可选的四档证据，不能放进 `arguments.draft` 或 `arguments.draft.payload`。`sourceQuotes` 只引用当前用户消息；`resolutionSources` 只使用当前 UI、本轮 Tool 输出或成功读取的 Artifact；歧义与默认值分别放入明确数组，不编造缺失事实。
- `resolutionSources.referenceId` 必须照抄来源给出的稳定 ID：Tool 结果旁的 `_intentEvidenceSource.referenceId`，或用户选择后恢复上下文中的 `human.input_result` artifact id；`kind` 同步照抄，且只能引用实际选中的候选。收藏证据的 `sourceQuotes` 只覆盖 `action` 和 `payload.favorite`（不要把 `targetId` 放进 `sourceQuotes`），`resolutionSources` 只覆盖 `targetId`（详情里的当前 `favorite` 状态不能证明要设置的方向）。
- 事实陈述、称赞或可能的未来打算不等于写入请求；不要因为草稿合理就把它标记为执行请求。四档定义以 Tool schema 中的 `INTENT_CLARITY_MODEL_DESCRIPTION` 为准。
- 确认或策略提交前不得写入正式 Food；更新 payload 不是局部补丁，至少保留 `name`、`type`、`category`。
- 没有明确换图、删图或替换媒体要求时，不用空数组表达保留图片。

## 用户反馈

- 生成草稿前说明要创建或修改什么，以及哪些字段来自用户原话、现有详情或可编辑默认值。
- 查询时摘要真实资料；候选不唯一时说明差异并让用户选择。
- handoff 前说明会先确认 Food，再继续安排餐食；不能声称下一个草稿已经生成或正式写入已经完成。
