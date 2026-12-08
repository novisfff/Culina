# 购物清单 Workflow

## 独立创建

1. 读取待采购项和可用库存。
2. 根据用户明确需求整理采购项，并优先调用 `catalog.resolve(kind="purchasable", names=[...])` 批量解析原材料与成品、速食、包装食品。
3. `exact` 才能直接绑定；`candidate` / `ambiguous` 必须结合真实元数据确认或让用户选择。Ingredient 绑定真实 `ingredientId`，只有 `readyMade` / `instant` / `packaged` Food 可以绑定真实 `foodId`。
4. 如果存在缺失档案：需要纳入库存/菜谱管理的缺失原材料按 `missing_ingredient` typed handoff 逐项进入 `ingredient_profile`，缺失 ready-like Food 按 `missing_ready_food` handoff 逐项进入 `food_profile`（每次 profile 审批成功后只恢复 `shopping_list`，不自动生成采购草稿）；若为厨房消耗品/日用杂项或用户明确只需直接记进清单不建档，先经 `catalog.resolve(kind="purchasable")` 确认当前家庭库中缺失后，可省略 `ingredientId`/`foodId` 直接以非空 `title` 生成自由文本待买项（满足自动执行策略时可免确认并支持 1 小时撤销，否则走人工确认）。
5. 合并同名同单位项目并排除已有库存；已有待买项相似时优先生成 `update` 或追问是否合并。
6. `quantityMode` 只能是 `track_quantity` 或 `not_track_quantity`，单位优先使用食材默认单位、支持单位或前端购物常用单位；自由文本项未指定数量和单位时可省略（后端默认 `1 份`）。
7. 每个采购项完成绑定（真实 `ingredientId` / ready-like `foodId`）或确认为自由文本待买项后，使用 `operations: [{action: "create", payload: {...}}]` 调用 `shopping.create_draft`。

## 从餐食计划派生

1. 从 `current_run_artifacts` 中优先找到真实 `meal_plan` 草稿；如果没有，再使用同一会话中已持久化且可读取的 `meal_plan` 草稿。
2. 需要完整计划或购物草稿时先调用 `workspace.read_artifact`，不要根据摘要补全采购项。
3. 提取缺失食材并扣除已有库存；已有真实 `ingredientId` 时绑定，没有 ID 时按 typed handoff 逐项补食材档案，不得只作为采购名称。
4. 结合 `shopping.read` 合并重复项目并记录来源餐食，避免重复加入待采购项。
5. 每个采购项都有真实 `ingredientId` 或 ready-like 食物 `foodId` 后，使用真实 `sourceDraftId` 调用 `shopping.create_draft`。`sourceDraftId` 只能是当前运行 artifact 的 `in_run:*` ID，或同一会话中真实存在的持久草稿 ID。

## 修改购物清单

1. 优先通过 `shopping.read`（可传 `ids=[...]` 精确查询）定位真实购物项。
2. 修改、恢复待买或删除正式购物项时，在 `operations[]` 中填写对应 `action`；每项必须带真实 `targetId`、`expectedRowVersion`（来自工具返回的 `rowVersion`）和可编辑 payload；create/update payload 优先绑定真实 `ingredientId` 或 ready-like 食物 `foodId`，自由文本项可直接编辑 `title`/数量/单位/备注。
3. 普通草稿允许 `set_done.payload.done=false` 恢复待买，以及仅限**纯自由文本杂项（未绑定食材/食物）**的 `set_done.payload.done=true` 划掉已完成；任何绑定真实食材或成品食物的“买到了 / 完成并入库”请求必须进入 `inventory_analysis` 的统一入库流程。
4. 用户修改当前运行中的 `shopping_list` 草稿时，可以基于 artifact 生成新的完整草稿版本，但不能把 `in_run:*` 草稿 ID 当作正式购物项 ID。
5. 调用 `shopping.create_draft` 返回待确认草稿。

## 购物完成与一体化入库

1. 根据小票、当前卡片/artifact 或用户明确列名确定范围；裸“这些都买到了”先读取 pending 项并请求多选，不能默认全选家庭清单。
2. 正式匹配、候选状态处理、忽略行说明和 Draft 创建都交给 `inventory_analysis`，使用 `shopping.read`、`catalog.resolve(kind="purchasable")` 和 `inventory.create_intake_draft`。
3. 实际数量没有可靠证据时保持为空；不得用计划数量代替。一次性包装换算必须保留倍率、目标单位和证据。
4. 用户只确认一份 `inventory_intake` 审批；执行时复用原子 inventory intake service，同时更新购物状态、库存和操作历史。任一行失败整批回滚。
5. 本 Skill 不再生成任何采购完成入库 handoff；“买到了 / 小票 / 礼物入库”一律路由到 `inventory_analysis`。
