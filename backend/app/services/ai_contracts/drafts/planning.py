"""Pydantic v2 Draft SSOT models for planning domains (`shopping_list`, `meal_plan`, `meal_log`).

AST boundary: MUST NEVER import `app.ai.*`.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from app.services.ai_contracts.drafts.base import DraftContractModel

MealTypeLiteral = Literal["breakfast", "lunch", "dinner", "snack"]
FoodTypeLiteral = Literal["selfMade", "takeout", "diningOut", "readyMade", "instant", "packaged"]
QuantityTrackingModeLiteral = Literal["track_quantity", "not_track_quantity"]
ShoppingActionLiteral = Literal["create", "update", "set_done", "delete"]
MealPlanActionLiteral = Literal["create", "update", "set_status", "delete"]


class ShoppingItemDraftModel(DraftContractModel):
    title: str = Field(min_length=1, max_length=80)
    ingredient_id: str | None = Field(default=None, min_length=1, max_length=64)
    ingredientId: str | None = Field(default=None, min_length=1, max_length=64)
    food_id: str | None = Field(default=None, min_length=1, max_length=64)
    foodId: str | None = Field(default=None, min_length=1, max_length=64)
    quantity: float = Field(default=..., gt=0)
    unit: str = Field(default=..., min_length=1, max_length=20)
    quantity_mode: QuantityTrackingModeLiteral = Field(default=...)
    quantityMode: QuantityTrackingModeLiteral = Field(default=...)
    display_label: str | None = Field(default=None, max_length=80)
    displayLabel: str | None = Field(default=None, max_length=80)
    reason: str = Field(default=..., max_length=255)
    sourceMeals: list[str] = Field(default=..., max_length=20)
    alreadyPending: bool = Field(default=...)


# Create-mode shopping item where only `title` is required at schema level.
class ShoppingCreateItemDraftModel(DraftContractModel):
    title: str = Field(min_length=1, max_length=80)
    ingredient_id: str | None = Field(default=None, min_length=1, max_length=64)
    ingredientId: str | None = Field(default=None, min_length=1, max_length=64)
    food_id: str | None = Field(default=None, min_length=1, max_length=64)
    foodId: str | None = Field(default=None, min_length=1, max_length=64)
    quantity: float = Field(default=1.0, gt=0)
    unit: str = Field(default="份", min_length=1, max_length=20)
    quantity_mode: QuantityTrackingModeLiteral = "track_quantity"
    quantityMode: QuantityTrackingModeLiteral = "track_quantity"
    display_label: str | None = Field(default=None, max_length=80)
    displayLabel: str | None = Field(default=None, max_length=80)
    reason: str = Field(default="", max_length=255)
    sourceMeals: list[str] = Field(default_factory=list, max_length=20)
    alreadyPending: bool = False


class ShoppingOperationPayloadDraftModel(DraftContractModel):
    title: str = Field(default="", min_length=1, max_length=80)
    ingredient_id: str | None = Field(default=None, min_length=1, max_length=64)
    ingredientId: str | None = Field(default=None, min_length=1, max_length=64)
    food_id: str | None = Field(default=None, min_length=1, max_length=64)
    foodId: str | None = Field(default=None, min_length=1, max_length=64)
    quantity: float = Field(default=1.0, gt=0)
    unit: str = Field(default="份", min_length=1, max_length=20)
    quantity_mode: QuantityTrackingModeLiteral = "track_quantity"
    quantityMode: QuantityTrackingModeLiteral = "track_quantity"
    display_label: str | None = Field(default=None, max_length=80)
    displayLabel: str | None = Field(default=None, max_length=80)
    reason: str = Field(default="", max_length=255)
    sourceMeals: list[str] = Field(default_factory=list, max_length=20)
    alreadyPending: bool = False
    done: bool = False


class ShoppingOperationDraftModel(DraftContractModel):
    operationId: str | None = Field(default=None, min_length=1, max_length=64)
    action: ShoppingActionLiteral
    targetId: str | None = None
    expectedRowVersion: int | None = Field(default=None, ge=1)
    before: dict[str, Any] | None = None
    payload: ShoppingOperationPayloadDraftModel = Field(
        default_factory=ShoppingOperationPayloadDraftModel,
        description="create/update 同 items 项字段；set_done 填 done(boolean) 与可选 reason；delete 可填 reason。",
    )


class ShoppingCreateItemInputDraftModel(DraftContractModel):
    """Model-facing lean shopping create item (camelCase only, no dead fields)."""

    title: str = Field(min_length=1, max_length=80, description="采购项名称（必填；绑定实体时应与档案名称一致）。")
    ingredientId: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="可选：绑定真实食材 ID（来自 catalog.resolve(kind=purchasable/ingredient) 或 `$ref:<key>`；与 foodId 互斥）。",
    )
    foodId: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="可选：绑定可采购的成品/速食/包装食品 ID（与 ingredientId 互斥）。",
    )
    quantity: float = Field(default=1.0, gt=0, description="采购数量（track_quantity 必填大于 0，默认 1）。")
    unit: str = Field(default="份", min_length=1, max_length=20, description="采购单位（需为实体主单位或已配置换算单位，默认 份）。")
    quantityMode: QuantityTrackingModeLiteral = Field(
        default="track_quantity",
        description="计量方式：track_quantity（精确计量，默认）或 not_track_quantity（仅记有/无状态）。",
    )
    displayLabel: str | None = Field(
        default=None,
        max_length=80,
        description="仅 quantityMode=not_track_quantity 时可选的展示说明（如需要补充、买一瓶）。",
    )
    reason: str = Field(default="", max_length=255, description="可选：采购原因或用途备注。")


class ShoppingOperationInputPayloadDraftModel(DraftContractModel):
    """Model-facing lean shopping operation payload (camelCase only; set_done(done=true) is restricted to free-text items)."""

    title: str | None = Field(default=None, min_length=1, max_length=80, description="采购项名称（create 必填，update 可选）。")
    ingredientId: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="可选：绑定食材 ID（与 foodId 互斥；update 省略时保留原绑定，仅需解绑为纯文本项时传 null）。",
    )
    foodId: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="可选：绑定可采购成品食物 ID（与 ingredientId 互斥；update 省略时保留原绑定，仅需解绑为纯文本项时传 null）。",
    )
    quantity: float | None = Field(default=None, gt=0, description="采购数量（大于 0；update 省略则沿用原数量）。")
    unit: str | None = Field(default=None, min_length=1, max_length=20, description="采购单位（update 省略则沿用原单位）。")
    quantityMode: QuantityTrackingModeLiteral | None = Field(
        default=None,
        description="计量方式：track_quantity（精确计量）或 not_track_quantity（状态型）。",
    )
    displayLabel: str | None = Field(default=None, max_length=80, description="仅 not_track_quantity 时可选的展示说明。")
    reason: str | None = Field(default=None, max_length=255, description="可选：修改、恢复待买或删除的原因备注。")
    done: bool | None = Field(
        default=None,
        description="仅 action=set_done 时使用：传 false 表示恢复待买；仅纯自由文本杂项（未绑定食材/食物）允许传 true 标记已完成，目录食材/成品食物的采购完成请改用 inventory.create_intake_draft。",
    )


class ShoppingOperationInputDraftModel(DraftContractModel):
    operationId: str | None = Field(default=None, min_length=1, max_length=64, description="可选：操作项唯一标识。")
    action: ShoppingActionLiteral = Field(
        description="操作类型：create 新增待买；update 修改数量/单位/备注；set_done 恢复待买(done=false)或划掉纯自由文本杂项(done=true)；delete 删除购物项。",
    )
    targetId: str | None = Field(
        default=None,
        description="目标购物项 ID（update/set_done/delete 必填，来自 shopping.read）。",
    )
    expectedRowVersion: int | None = Field(
        default=None,
        ge=1,
        description="并发版本号（delete 必填，update/set_done 建议传 shopping.read 返回的 rowVersion）。",
    )
    payload: ShoppingOperationInputPayloadDraftModel = Field(
        default_factory=ShoppingOperationInputPayloadDraftModel,
        description="操作载荷：create/update 填采购项字段；set_done 填 done(仅纯自由文本杂项可传 true)；delete 可填 reason。",
    )


class ShoppingListInputDraftModel(DraftContractModel):
    """Model-facing lean input schema for `shopping.create_draft`."""

    draftType: Literal["shopping_list"] = Field(
        default="shopping_list",
        description="可选：草稿类型，固定为 shopping_list（可省略，服务端自动补齐）。",
    )
    schemaVersion: Literal["shopping_list.v1", "shopping_list_operation.v1"] = Field(
        default="shopping_list.v1",
        description="可选：草稿版本（纯新增 items 为 shopping_list.v1，含 operations 为 shopping_list_operation.v1；可省略由服务端推导）。",
    )
    sourceDraftId: str | None = Field(default=None, description="可选：来源草稿 ID（如基于某餐食计划草稿补买时填写）。")
    items: list[ShoppingCreateItemInputDraftModel] = Field(
        default_factory=list,
        min_length=1,
        max_length=100,
        description="新增购物项列表（纯新增模式填 items，1~100 项，与 operations 二选一）。",
    )
    operations: list[ShoppingOperationInputDraftModel] = Field(
        default_factory=list,
        min_length=1,
        max_length=100,
        description="增删改/恢复待买操作列表（操作模式填 operations，1~100 项，与 items 二选一）。",
    )


class ShoppingListDraftModel(DraftContractModel):
    draftType: Literal["shopping_list"]
    schemaVersion: Literal["shopping_list.v1", "shopping_list_operation.v1"]
    sourceDraftId: str | None = None
    items: list[ShoppingCreateItemDraftModel] = Field(default_factory=list, min_length=1, max_length=100)
    operations: list[ShoppingOperationDraftModel] = Field(default_factory=list, min_length=1, max_length=100)


class MealPlanMissingIngredientDraftModel(DraftContractModel):
    ingredientId: str | None = Field(default=None, description="可选：缺失食材 ID（来自 recipe.batch_preview_cook/ingredient.search）。")
    name: str = Field(min_length=1, max_length=80, description="缺失食材名称。")
    quantity: float = Field(gt=0, description="缺少数量（大于 0）。")
    unit: str = Field(min_length=1, max_length=20, description="缺少数量单位。")


class MealPlanCreateItemInputDraftModel(DraftContractModel):
    """Model-facing lean meal plan item (title optional, no server-only source)."""

    date: str = Field(min_length=10, max_length=10, description="计划日期（YYYY-MM-DD，必填；周几与日期对照请读 kitchen.read_planning_snapshot.upcomingCalendar）。")
    mealType: MealTypeLiteral = Field(description="餐别：breakfast（早餐）、lunch（午餐）、dinner（晚餐）、snack（加餐/夜宵）。")
    title: str = Field(default="", max_length=80, description="可选：餐食展示标题（可省略，服务端按 foodId 自动填充食物名）。")
    foodId: str = Field(
        min_length=1,
        description="真实食物 ID（必填，来自 food.search/catalog.resolve(kind=food) 或组合变更篮 `$ref:<key>` / `$ref:<recipe_key>.food_id`）。",
    )
    recipeId: str | None = Field(default=None, description="可选：关联菜谱 ID（若该食物为菜谱同步食物，可传或由服务端自动关联）。")
    reason: str = Field(default="", max_length=255, description="可选：安排理由或备注（如优先消耗临期番茄）。")
    usedInventory: list[str] = Field(default_factory=list, max_length=20, description="可选：本次安排会用到的现有库存名称列表。")
    missingIngredients: list[str] = Field(default_factory=list, max_length=20, description="可选：缺料食材名称摘要列表。")
    missingIngredientItems: list[MealPlanMissingIngredientDraftModel] = Field(
        default_factory=list,
        max_length=20,
        description="可选：结构化缺料明细（便于后续衔接购物清单）。",
    )


class MealPlanOperationInputPayloadDraftModel(DraftContractModel):
    date: str | None = Field(default=None, min_length=10, max_length=10, description="计划日期 YYYY-MM-DD（create 与 update 均必填）。")
    mealType: MealTypeLiteral | None = Field(default=None, description="餐别：breakfast/lunch/dinner/snack（create 与 update 均必填）。")
    title: str | None = Field(default=None, max_length=80, description="可选：餐食展示标题（可省略由服务端按 foodId 填充）。")
    foodId: str | None = Field(default=None, min_length=1, description="食物 ID（create 与 update 均必填）。")
    recipeId: str | None = Field(default=None, description="可选：关联菜谱 ID。")
    reason: str | None = Field(default=None, max_length=255, description="可选：安排理由、状态变更或删除说明。")
    usedInventory: list[str] | None = Field(default=None, max_length=20, description="可选：使用到的现有库存名称列表。")
    missingIngredients: list[str] | None = Field(default=None, max_length=20, description="可选：缺料名称摘要列表。")
    missingIngredientItems: list[MealPlanMissingIngredientDraftModel] | None = Field(
        default=None,
        max_length=20,
        description="可选：结构化缺料明细。",
    )
    status: Literal["planned", "skipped"] | None = Field(
        default=None,
        description="仅 action=set_status 时必填：planned（计划中）或 skipped（已跳过）。",
    )


class MealPlanOperationInputDraftModel(DraftContractModel):
    operationId: str | None = Field(default=None, min_length=1, max_length=64, description="可选：操作项唯一标识。")
    action: MealPlanActionLiteral = Field(
        description="操作类型：create 新增计划；update 改期/改餐别/换菜/改备注；set_status 设为 planned/skipped；delete 删除计划项。",
    )
    targetId: str | None = Field(
        default=None,
        description="目标计划项 ID（update/set_status/delete 必填，来自 meal_plan.read_existing）。",
    )
    expectedRowVersion: int | None = Field(
        default=None,
        ge=1,
        description="并发版本号（update/set_status/delete 必填，来自 meal_plan.read_existing 的 rowVersion）。",
    )
    payload: MealPlanOperationInputPayloadDraftModel = Field(
        default_factory=MealPlanOperationInputPayloadDraftModel,
        description="操作载荷：create/update 填计划项字段；set_status 填 status(planned/skipped)；delete 可填 reason。",
    )


class MealPlanInputDraftModel(DraftContractModel):
    """Model-facing lean input schema for `meal_plan.create_draft`."""

    draftType: Literal["meal_plan"] = Field(
        default="meal_plan",
        description="可选：草稿类型，固定为 meal_plan（可省略，服务端自动补齐）。",
    )
    schemaVersion: Literal["meal_plan.v1", "meal_plan_operation.v1"] = Field(
        default="meal_plan.v1",
        description="可选：草稿版本（纯新增 items 为 meal_plan.v1，含 operations 为 meal_plan_operation.v1；可省略由服务端推导）。",
    )
    items: list[MealPlanCreateItemInputDraftModel] = Field(
        default_factory=list,
        min_length=1,
        max_length=28,
        description="新增餐食计划列表（纯新增模式填 items，1~28 项，与 operations 二选一）。",
    )
    operations: list[MealPlanOperationInputDraftModel] = Field(
        default_factory=list,
        min_length=1,
        max_length=28,
        description="增删改/改状态操作列表（操作模式填 operations，1~28 项，与 items 二选一）。",
    )


class MealPlanCreateItemDraftModel(DraftContractModel):
    date: str = Field(min_length=10, max_length=10)
    mealType: MealTypeLiteral
    title: str = Field(min_length=1, max_length=80)
    foodId: str = Field(min_length=1)
    recipeId: str | None = None
    reason: str = Field(default="", max_length=255)
    usedInventory: list[str] = Field(default_factory=list, max_length=20)
    missingIngredients: list[str] = Field(default_factory=list, max_length=20)
    missingIngredientItems: list[MealPlanMissingIngredientDraftModel] = Field(default_factory=list, max_length=20)
    source: dict[str, Any] = Field(default_factory=dict)


class MealPlanOperationPayloadDraftModel(DraftContractModel):
    date: str = Field(default="", min_length=10, max_length=10)
    mealType: MealTypeLiteral = "dinner"
    title: str = Field(default="", min_length=1, max_length=80)
    foodId: str = Field(default="", min_length=1)
    recipeId: str | None = None
    reason: str = Field(default="", max_length=255)
    usedInventory: list[str] = Field(default_factory=list, max_length=20)
    missingIngredients: list[str] = Field(default_factory=list, max_length=20)
    missingIngredientItems: list[MealPlanMissingIngredientDraftModel] = Field(default_factory=list, max_length=20)
    source: dict[str, Any] = Field(default_factory=dict)
    status: Literal["planned", "skipped"] = "planned"


class MealPlanOperationDraftModel(DraftContractModel):
    operationId: str | None = Field(default=None, min_length=1, max_length=64)
    action: MealPlanActionLiteral
    targetId: str | None = None
    expectedRowVersion: int | None = Field(default=None, ge=1)
    before: dict[str, Any] | None = None
    payload: MealPlanOperationPayloadDraftModel = Field(
        default_factory=MealPlanOperationPayloadDraftModel,
        description="create/update 同 items 项字段；set_status 填 status(planned/skipped) 与可选 reason；delete 可填 reason。",
    )


class MealPlanDraftModel(DraftContractModel):
    draftType: Literal["meal_plan"]
    schemaVersion: Literal["meal_plan.v1", "meal_plan_operation.v1"]
    items: list[MealPlanCreateItemDraftModel] = Field(default_factory=list, min_length=1, max_length=28)
    operations: list[MealPlanOperationDraftModel] = Field(default_factory=list, min_length=1, max_length=28)
    source: dict[str, Any] = Field(default_factory=dict)


class MealLogFoodItemInputDraftModel(DraftContractModel):
    """Model-facing lean meal log food item (only foodId required; strips server stock projections)."""

    foodId: str = Field(
        min_length=1,
        description="真实食物 ID（必填，来自 food.search/catalog.resolve(kind=food) 或组合变更篮 `$ref:<key>`）。",
    )
    name: str = Field(default="", max_length=80, description="可选：食物名称（可省略，服务端按 foodId 填充）。")
    servings: float = Field(default=1.0, gt=0, description="食用份数（大于 0，默认 1）。")
    note: str = Field(default="", max_length=255, description="可选：该道菜的单独备注。")
    rating: float | None = Field(default=None, ge=0.5, le=5, description="可选：单菜评分（0.5~5，步长 0.5）。")
    deductStock: bool = Field(
        default=False,
        description="可选：仅成品/速食/包装食品可设为 true 以同步扣减成品库存（默认 false）。",
    )
    stockQuantity: str | float | None = Field(
        default=None,
        description="可选：当 deductStock=true 时填写实际扣减的成品库存数量（数字或数值字符串）。",
    )
    stockUnit: str | None = Field(
        default=None,
        min_length=1,
        max_length=32,
        description="可选：当 deductStock=true 时填写扣减单位（省略则使用食物默认单位）。",
    )


class MealLogOpFoodItemInputDraftModel(MealLogFoodItemInputDraftModel):
    entryId: str | None = Field(
        default=None,
        description="可选：update_composition 保留既有条目时填原 entryId（来自 meal_log.read_recent.foodEntries[].id）。",
    )
    note: str = Field(default="", max_length=500, description="可选：该道菜的单独备注。")


class MealLogFoodEntryRatingDraftModel(DraftContractModel):
    id: str = Field(min_length=1, description="餐食食物明细条目 ID（来自 meal_log.read_recent.foodEntries[].id，不是 foodId）。")
    rating: float | None = Field(default=None, ge=0.5, le=5, description="评分（0.5~5，传 null 表示清除评分）。")


class MealLogOperationInputPayloadDraftModel(DraftContractModel):
    date: str | None = Field(default=None, min_length=10, max_length=10, description="用餐日期 YYYY-MM-DD（action=create 必填）。")
    mealType: MealTypeLiteral | None = Field(
        default=None,
        description="餐别：breakfast/lunch/dinner/snack（action=create 必填）。",
    )
    participantUserIds: list[str] | None = Field(default=None, max_length=20, description="可选：参与用餐成员 userId 列表。")
    mood: str | None = Field(default=None, max_length=255, description="可选：用餐心情或感受。")
    mediaIds: list[str] | None = Field(
        default=None,
        max_length=20,
        description="可选：绑定当前消息照片 mediaId 列表（update_details 省略或传 null 则保留原有照片）。",
    )
    planItemId: str | None = Field(default=None, description="可选：关联的餐食计划项 ID（标记该计划已吃）。")
    expectedPlanItemRowVersion: int | None = Field(
        default=None,
        ge=1,
        description="可选：关联计划项的并发版本号（来自 meal_plan.read_existing）。",
    )
    foods: list[MealLogOpFoodItemInputDraftModel] | None = Field(
        default=None,
        min_length=1,
        max_length=20,
        description="食用食物列表（action=create 和 update_composition 必填，1~20 项）。",
    )
    notes: str | None = Field(default=None, max_length=1000, description="可选：整餐备注。")
    foodEntryRatings: list[MealLogFoodEntryRatingDraftModel] | None = Field(
        default=None,
        max_length=20,
        description="仅 action=rate_food 时必填：按食物条目 ID 设置或清除评分。",
    )
    inventoryAdjustment: Literal["none"] | None = Field(
        default=None,
        description="仅 action=update_composition 时固定为 none（更正餐食组成不会回调库存）。",
    )


class MealLogInputDraftModel(DraftContractModel):
    """Model-facing lean input schema for `meal_log.create_draft`."""

    draftType: Literal["meal_log"] = Field(
        default="meal_log",
        description="可选：草稿类型，固定为 meal_log（可省略，服务端自动补齐）。",
    )
    schemaVersion: Literal["meal_log.v1", "meal_log_operation.v1"] = Field(
        default="meal_log.v1",
        description="可选：草稿版本（新建 meal_log.v1，更新/评分/更正组成 meal_log_operation.v1；可省略由服务端推导）。",
    )
    action: Literal["create", "update_details", "rate_food", "update_composition"] = Field(
        default="create",
        description="操作类型：create 记录新的一餐；update_details 修改备注/心情/照片/成员；rate_food 评分；update_composition 更正菜品组成。",
    )
    targetId: str | None = Field(
        default=None,
        description="目标餐食记录 ID（update_details/rate_food/update_composition 必填，来自 meal_log.read_recent）。",
    )
    expectedRowVersion: int | None = Field(
        default=None,
        ge=1,
        description="并发版本号（update_details/update_composition 必填，rate_food 建议传 meal_log.read_recent 的 rowVersion）。",
    )
    date: str | None = Field(default=None, min_length=10, max_length=10, description="平铺新建快捷字段：用餐日期 YYYY-MM-DD。")
    mealType: MealTypeLiteral | None = Field(default=None, description="平铺新建快捷字段：餐别（breakfast/lunch/dinner/snack）。")
    participantUserIds: list[str] | None = Field(default=None, max_length=20, description="平铺新建快捷字段：用餐成员 userId 列表。")
    mood: str | None = Field(default=None, max_length=255, description="平铺新建快捷字段：心情。")
    mediaIds: list[str] | None = Field(default=None, max_length=20, description="平铺新建快捷字段：绑定照片 mediaId 列表。")
    planItemId: str | None = Field(default=None, description="平铺新建快捷字段：关联餐食计划项 ID。")
    expectedPlanItemRowVersion: int | None = Field(default=None, ge=1, description="平铺新建快捷字段：关联计划项并发版本号。")
    foods: list[MealLogFoodItemInputDraftModel] | None = Field(
        default=None,
        min_length=1,
        max_length=20,
        description="平铺新建快捷字段：食用食物列表（1~20 项，每项仅 foodId 必填）。",
    )
    notes: str | None = Field(default=None, max_length=1000, description="平铺新建快捷字段：整餐备注。")
    payload: MealLogOperationInputPayloadDraftModel | None = Field(
        default=None,
        description="操作载荷：create 可放 payload 或平铺顶层；update_details/rate_food/update_composition 必须放 payload 内。",
    )


class MealLogFoodItemDraftModel(DraftContractModel):
    foodId: str = Field(min_length=1)
    name: str = Field(max_length=80)
    foodType: FoodTypeLiteral = "selfMade"
    servings: float = Field(gt=0)
    note: str = Field(max_length=255)
    rating: float | None = Field(default=None, ge=0.5, le=5)
    deductStock: bool = False
    stockQuantity: str = ""
    stockUnit: str = Field(default="", min_length=1, max_length=32)
    stockDefaultUnit: str = Field(default="", min_length=1, max_length=32)
    stockConversionRatio: str = ""
    stockCurrentQuantity: str = ""
    stockAfterQuantity: str = ""


class MealLogOpFoodItemDraftModel(MealLogFoodItemDraftModel):
    entryId: str | None = None
    note: str = Field(max_length=500)


class MealLogOperationPayloadDraftModel(DraftContractModel):
    date: str = Field(default="", min_length=10, max_length=10)
    mealType: MealTypeLiteral = "dinner"
    participantUserIds: list[str] = Field(default_factory=list, max_length=20)
    mood: str = Field(default="", max_length=255)
    mediaIds: list[str] = Field(default_factory=list, max_length=20)
    planItemId: str | None = None
    expectedPlanItemRowVersion: int | None = Field(default=None, ge=1)
    foods: list[MealLogOpFoodItemDraftModel] = Field(default_factory=list, min_length=1, max_length=20)
    notes: str = Field(default="", max_length=1000)
    foodEntryRatings: list[MealLogFoodEntryRatingDraftModel] = Field(default_factory=list, max_length=20)
    inventoryAdjustment: Literal["none"] = "none"


class MealLogDraftModel(DraftContractModel):
    draftType: Literal["meal_log"]
    schemaVersion: Literal["meal_log.v1", "meal_log_operation.v1"]
    action: Literal["create", "update_details", "rate_food", "update_composition"] = "create"
    targetId: str | None = None
    expectedRowVersion: int | None = Field(default=None, ge=1)
    before: dict[str, Any] | None = None
    date: str = Field(default="", min_length=10, max_length=10)
    mealType: MealTypeLiteral = "dinner"
    participantUserIds: list[str] = Field(default_factory=list, max_length=20)
    mood: str = Field(default="", max_length=255)
    mediaIds: list[str] = Field(default_factory=list, max_length=20)
    planItemId: str | None = None
    expectedPlanItemRowVersion: int | None = Field(default=None, ge=1)
    foods: list[MealLogFoodItemDraftModel] = Field(default_factory=list, min_length=1, max_length=20)
    notes: str = Field(default="", max_length=1000)
    payload: MealLogOperationPayloadDraftModel = Field(
        default_factory=MealLogOperationPayloadDraftModel,
        description="create 同顶层字段；update_details 填 notes/mood/participantUserIds/mediaIds；rate_food 填 foodEntryRatings[{id,rating}]；update_composition 填 foods[{entryId?,foodId,servings,note?}]。",
    )
