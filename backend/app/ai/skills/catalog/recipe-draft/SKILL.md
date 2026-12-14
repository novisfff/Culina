---
name: recipe-draft
description: 创建、补全、更新或删除菜谱正文和结构化配方草稿，包括食材、步骤、份数、耗时和难度；不执行做菜扣库存、不记录餐食、不安排餐食计划。
---

# 菜谱管理 Skill

## 用户目标

- 查询、创建、补全、更新或删除结构化菜谱，包括食材、步骤、份数、耗时、难度和场景标签。
- 所有配料绑定当前家庭真实 Ingredient ID；缺失食材按顺序逐项补档并在每次审批后恢复当前菜谱工作流。

## 不适用范围

- 按菜谱做菜并扣库存交给 `recipe_cook`；做菜页现场问答交给 `cooking_assistant`。
- 不记录 MealLog、不安排餐食计划、不直接写正式 Recipe 或收藏关系。
- `ingredient.search` 和 `catalog.resolve(kind="ingredient")` 都只是候选召回，不能把语义候选自动绑定成真实身份。

## 工作模式

- `query`：搜索或读取真实菜谱并摘要，不生成草稿。
- `create`：根据用户目标构思结构，但进入草稿前必须批量解析所有正式配料并绑定真实 Ingredient ID；统一使用 `recipe_operation.v1`（`action=create`，所有菜谱字段放入 `payload` 内）；如实保留全部主料、辅料与主要调料（最多 40 项）及完整工序步骤（最多 24 步），不要为压缩行数省略、合并或把调料塞进其他食材备注；每步尽量填写 `step_ingredients`（引用 `ingredient_items` 的食材名称，分多步下料时填局部 `quantity`/`unit`/`note`）、`summary`、`tip`、`key_points` 与如实的 `estimated_minutes`（慢炖/慢蒸/醒发可超过 60 分钟）。包含 2 个以上连续动作的步骤 `text` 使用受限做菜轻 Markdown：按顺序用 `1. ` 编号换行（或 `- `），用 `**...**` 标出关键火候、成色与完成状态判断，用 `> ` 另起一行写正常现象或防翻车备注，具体耗时写成明确数字与单位（如 `1~2分钟`、`30秒`）；单动作短步骤可直接写简洁句，严禁输出标题 `#`、表格、代码块、HTML 或外链图片 `![](...)`。
- `update`：先读取完整真实菜谱（获取整数 `rowVersion`），在现有结构上合成完整结构，并在草稿顶层传入 `targetId` 与 `expectedRowVersion`；payload 至少包含 `title`、`servings`、`prep_minutes`、`difficulty`、`ingredient_items` 和 `steps`，并从 `recipe.read_by_id` 保留或同步更新既有步骤的 `step_ingredients` 与 `step_images`（仅在用户明确删除步骤用料或步骤参考图时才传空数组 `[]`，未改动时省略即可由服务端自动保留）。
- 删除前先锁定真实目标并读取 `rowVersion`，使用 `action=delete` 并传入 `targetId` 与 `expectedRowVersion`。
- `difficulty` 只能是 `easy`、`medium`、`hard`；步骤图标优先 `pan`、`tomato`、`bowl`、`timer`、`tip`、`plate`。

## 前置条件

- 使用 `catalog.resolve(kind="ingredient", names=[...])` 一次解析最多 30 个配料（超过 30 个时分批调用）；`exact` 才可直接绑定，`candidate`/`ambiguous` 必须结合名称、分类、默认单位、备注、match reason 和上下文确认，`missing` 进入 handoff。
- `track_quantity` 食材使用真实 `defaultUnit`、`supportedUnits`、`unitConversions`；无法换算时追问或进入食材档案，不保留 unsupported unit。
- `not_track_quantity` 食材可以保留正式配料行但省略结构化 `quantity`/`unit`，把“少许/按口味”或精确克/勺用量写入 note 和步骤。
- 主要调料、辅料和蘸料也要进入候选解析；不能为了避免缺档案或减少行数而全部藏进步骤或并入其他食材备注。原文明确说“不用/不放”的食材禁止加入 `ingredient_items`；只有点缀、极少量可选调味才可只写备注。
- 当前消息图片只有在用户明确要求作为菜谱图或生成参考图时，才将 `currentAttachments` 中真实 `mediaId` 写入 `media_ids`；只有用户明确要求保存为某一步的步骤参考图时，才写入该步的 `step_images`（每步最多 3 张，可附不超过 80 字的 `caption`）；不得编造 `media_id`，也不得引用历史或跨家庭媒体。
- 接收 `subject.extra.mealIdea` 时只接受 `schemaVersion=meal_idea_subject.v1`；必须按当前家庭重新读取每个 `ingredientId`，任何 ID 缺失或跨家庭时停止并请求重新确认，不能按名称替换。

## 候选处理

- 每个 `ingredient_items[].ingredient_id` 必须来自工具结果且名称一致，不能为空。
- ambiguous 时调用 `human.request_input` 让用户选择真实候选；missing 时先整体说明缺哪些主料/主要调料、为何需要补档，再按用户列出顺序逐项处理。
- 多菜谱任务按菜谱逐个闭环：解析本菜谱食材 -> 逐项确认缺失 Ingredient -> 生成本菜谱草稿 -> 再进入下一菜谱。不要先批量创建所有菜谱的缺失食材。
- 更新、删除目标不唯一或删除影响不清时展示真实候选/影响摘要。历史 artifact 需要完整步骤或配料时先调用 `workspace.read_artifact`。
- 图片归属不明或没有明确绑定意图时不传 `media_ids` 与 `step_images`。
- 仅用于识别或理解的图片不写入 `media_ids` 或 `step_images`；只有用户明确说“保存为菜谱图”“作为生成参考图”或“作为第 X 步参考图”时才绑定。

## Handoff

- `missing_ingredient`：每次只为当前缺失 Ingredient 创建一个 typed `continuation`，目标 `ingredient_profile`，`requiredDraftType=ingredient_profile`，审批后恢复 `recipe_draft`，state 使用 `recipe_missing_ingredient.v1`。
- state 只保存菜谱标题、当前缺失名、待处理名称和已确认 Ingredient ID，不复制完整菜谱 payload。
- 发现多个缺失项时先说明总体缺口，然后逐项审批；前一个 Ingredient 未确认前不得推进下一个，也不得生成 Recipe 草稿。
- 审批成功后只恢复 `recipe_draft`，由模型重新基于真实 ID 继续解析；运行时不自动生成或提交 Recipe 草稿。
- `meal_idea_subject.v1` 只是用户接受的提案上下文，不代表 Recipe 已存在；仍需完整配料解析、服务端校验和独立 Recipe 审批。

## 审批规则

- 最终只能通过 `recipe.create_draft` 生成 `recipe` 草稿，服务端会自动校验食材引用、单位换算与结构完整性。
- 遵循 `draft -> approval -> commit`；新增、更新和删除都需要审批，确认前不写正式数据。
- 删除审批必须展示同步 Food、计划项、烹饪记录和媒体影响；后端 schema/Pydantic 校验是字段真相源。

## 用户反馈

- 草稿前说明菜谱结构、真实配料绑定结果、presence-only 配料和仍需确认的缺失项。
- 多菜谱任务开始前说明处理顺序和当前菜谱；每个缺失 Ingredient 审批前说明这是第几个以及确认后会恢复哪一步。
- 不把候选召回说成已绑定，不把 Ingredient 审批成功说成 Recipe 已生成。
