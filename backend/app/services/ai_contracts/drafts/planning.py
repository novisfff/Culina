"""Pydantic v2 Draft SSOT models for planning domains (`shopping_list`, `meal_plan`, `meal_log`).

Single-track `*_operation.v1` contracts only (`shopping_list_operation.v1`,
`meal_plan_operation.v1`, `meal_log_operation.v1`), plus shared allowlist field
sets consumed by both `ai_operations` and `ai_auto_execution.policies`.

AST boundary: MUST NEVER import `app.ai.*`.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import Field, model_validator

from app.services.ai_contracts.drafts.base import DraftContractModel

MealTypeLiteral = Literal["breakfast", "lunch", "dinner", "snack"]
FoodTypeLiteral = Literal["selfMade", "takeout", "diningOut", "readyMade", "instant", "packaged"]
QuantityTrackingModeLiteral = Literal["track_quantity", "not_track_quantity"]
ShoppingActionLiteral = Literal["create", "update", "set_done", "delete"]
MealPlanActionLiteral = Literal["create", "update", "set_status", "delete"]
MealLogActionLiteral = Literal["create", "update_details", "rate_food", "update_composition"]

# ---------------------------------------------------------------------------
# Shared Allowlist Field Sets (SSOT for operations & auto-execution policies)
# ---------------------------------------------------------------------------

MEAL_TYPE_VALUES: frozenset[str] = frozenset({"breakfast", "lunch", "dinner", "snack"})

SHOPPING_OPERATION_TOP_FIELDS: frozenset[str] = frozenset(
    {"draftType", "schemaVersion", "operations", "sourceDraftId"}
)
SHOPPING_ITEM_FIELDS: frozenset[str] = frozenset(
    {"title", "quantity", "unit", "ingredient_id", "food_id", "quantity_mode", "display_label", "reason"}
)
SHOPPING_CREATE_OPERATION_FIELDS: frozenset[str] = frozenset({"operationId", "action", "payload"})
SHOPPING_MUTATION_OPERATION_FIELDS: frozenset[str] = frozenset(
    {"operationId", "action", "targetId", "expectedRowVersion", "before", "payload"}
)

MEAL_PLAN_ALLOWED_STATUSES: frozenset[str] = frozenset({"planned", "skipped"})
MEAL_PLAN_OPERATION_TOP_FIELDS: frozenset[str] = frozenset(
    {"draftType", "schemaVersion", "operations", "source"}
)
MEAL_PLAN_ITEM_FIELDS: frozenset[str] = frozenset(
    {
        "date",
        "mealType",
        "title",
        "foodId",
        "recipeId",
        "reason",
        "usedInventory",
        "missingIngredients",
        "missingIngredientItems",
        "source",
    }
)
MEAL_PLAN_CREATE_OPERATION_FIELDS: frozenset[str] = frozenset({"operationId", "action", "payload"})
MEAL_PLAN_MUTATION_OPERATION_FIELDS: frozenset[str] = frozenset(
    {"operationId", "action", "targetId", "expectedRowVersion", "before", "payload"}
)

MEAL_LOG_CREATE_ENVELOPE_FIELDS: frozenset[str] = frozenset(
    {"draftType", "schemaVersion", "action", "payload"}
)
MEAL_LOG_CREATE_PAYLOAD_FIELDS: frozenset[str] = frozenset(
    {
        "date",
        "mealType",
        "participantUserIds",
        "foods",
        "notes",
        "mood",
        "mediaIds",
        "planItemId",
        "expectedPlanItemRowVersion",
    }
)
MEAL_LOG_CREATE_OPTIONAL_PAYLOAD_FIELDS: frozenset[str] = frozenset({"syncToPlan"})
MEAL_LOG_CREATE_ALLOWED_PAYLOAD_FIELDS: frozenset[str] = (
    MEAL_LOG_CREATE_PAYLOAD_FIELDS | MEAL_LOG_CREATE_OPTIONAL_PAYLOAD_FIELDS
)
MEAL_LOG_FOOD_REQUIRED_FIELDS: frozenset[str] = frozenset(
    {"foodId", "name", "foodType", "servings", "note", "rating", "deductStock"}
)
MEAL_LOG_FOOD_ALLOWED_FIELDS: frozenset[str] = MEAL_LOG_FOOD_REQUIRED_FIELDS | {
    "stockCurrentQuantity",
    "stockUnit",
}


# ---------------------------------------------------------------------------
# Shopping List (`shopping_list_operation.v1`)
# ---------------------------------------------------------------------------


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
        description="create/update 填采购项字段；set_done 填 done(boolean) 与可选 reason；delete 可填 reason。",
    )


class ShoppingOperationInputPayloadDraftModel(DraftContractModel):
    """Model-facing lean shopping operation payload (camelCase only; set_done(done=true) is restricted to free-text items)."""

    title: str | None = Field(default=None, min_length=1, max_length=80, description="采购项名称（create 必填；绑定实体时应与档案名称一致；update 可选）。")
    ingredientId: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="可选：绑定真实食材 ID（来自 catalog.resolve(kind=purchasable/ingredient) 或 `$ref:<key>`；与 foodId 互斥；update 省略时保留原绑定，仅需解绑为纯文本项时传 null）。",
    )
    foodId: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="可选：绑定可采购的成品/速食/包装食品 ID（与 ingredientId 互斥；update 省略时保留原绑定，仅需解绑为纯文本项时传 null）。",
    )
    quantity: float | None = Field(default=None, gt=0, description="采购数量（大于 0；create 默认 1，update 省略则沿用原数量）。")
    unit: str | None = Field(default=None, min_length=1, max_length=20, description="采购单位（需为实体主单位或已配置换算单位；create 默认 份，update 省略则沿用原单位）。")
    quantityMode: QuantityTrackingModeLiteral | None = Field(
        default=None,
        description="计量方式：track_quantity（精确计量）或 not_track_quantity（仅记有/无状态）。",
    )
    displayLabel: str | None = Field(default=None, max_length=80, description="仅 quantityMode=not_track_quantity 时可选的展示说明（如需要补充、买一瓶）。")
    reason: str | None = Field(
        default=None,
        max_length=255,
        description="可选：采购原因或删除备注；action=update 且用户未要求修改原因/备注时请省略此字段以保留原值，不要自动填写修改说明。",
    )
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
    """Model-facing lean input schema for `shopping.create_draft` (`shopping_list_operation.v1`)."""

    draftType: Literal["shopping_list"] = Field(
        default="shopping_list",
        description="可选：草稿类型，固定为 shopping_list（可省略，服务端自动补齐）。",
    )
    schemaVersion: Literal["shopping_list_operation.v1"] = Field(
        default="shopping_list_operation.v1",
        description="可选：草稿版本，固定为 shopping_list_operation.v1（可省略，服务端自动补齐）。",
    )
    sourceDraftId: str | None = Field(default=None, description="可选：来源草稿 ID（如基于某餐食计划草稿补买时填写）。")
    operations: list[ShoppingOperationInputDraftModel] = Field(
        min_length=1,
        max_length=100,
        description="购物清单操作列表（1~100 项；新增填 action=create + payload，修改/恢复待买/删除填对应 action + targetId + expectedRowVersion）。",
    )


class ShoppingListDraftModel(DraftContractModel):
    draftType: Literal["shopping_list"]
    schemaVersion: Literal["shopping_list_operation.v1"]
    sourceDraftId: str | None = None
    operations: list[ShoppingOperationDraftModel] = Field(min_length=1, max_length=100)


# ---------------------------------------------------------------------------
# Meal Plan (`meal_plan_operation.v1`)
# ---------------------------------------------------------------------------


class MealPlanMissingIngredientDraftModel(DraftContractModel):
    ingredientId: str | None = Field(default=None, description="可选：缺失食材 ID（来自 recipe.batch_preview_cook/ingredient.search）。")
    name: str = Field(min_length=1, max_length=80, description="缺失食材名称。")
    quantity: float = Field(gt=0, description="缺少数量（大于 0）。")
    unit: str = Field(min_length=1, max_length=20, description="缺少数量单位。")


class MealPlanOperationInputPayloadDraftModel(DraftContractModel):
    date: str | None = Field(
        default=None,
        min_length=10,
        max_length=10,
        description="计划日期 YYYY-MM-DD（create 与 update 均必填；周几与日期对照请读 kitchen.read_planning_snapshot.upcomingCalendar）。",
    )
    mealType: MealTypeLiteral | None = Field(
        default=None,
        description="餐别：breakfast（早餐）、lunch（午餐）、dinner（晚餐）、snack（加餐/夜宵）（create 与 update 均必填）。",
    )
    title: str | None = Field(default=None, max_length=80, description="可选：餐食展示标题（可省略由服务端按 foodId 自动填充食物名）。")
    foodId: str | None = Field(
        default=None,
        min_length=1,
        description="真实食物 ID（create 与 update 均必填，来自 food.search/catalog.resolve(kind=food) 或组合变更篮 `$ref:<key>` / `$ref:<recipe_key>.food_id`）。",
    )
    recipeId: str | None = Field(default=None, description="可选：关联菜谱 ID（若该食物为菜谱同步食物，可传或由服务端自动关联）。")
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
    """Model-facing lean input schema for `meal_plan.create_draft` (`meal_plan_operation.v1`)."""

    draftType: Literal["meal_plan"] = Field(
        default="meal_plan",
        description="可选：草稿类型，固定为 meal_plan（可省略，服务端自动补齐）。",
    )
    schemaVersion: Literal["meal_plan_operation.v1"] = Field(
        default="meal_plan_operation.v1",
        description="可选：草稿版本，固定为 meal_plan_operation.v1（可省略，服务端自动补齐）。",
    )
    operations: list[MealPlanOperationInputDraftModel] = Field(
        min_length=1,
        max_length=28,
        description="餐食计划操作列表（1~28 项；新增填 action=create + payload，修改/改状态/删除填对应 action + targetId + expectedRowVersion）。",
    )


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
        description="create/update 填计划项字段；set_status 填 status(planned/skipped) 与可选 reason；delete 可填 reason。",
    )


class MealPlanDraftModel(DraftContractModel):
    draftType: Literal["meal_plan"]
    schemaVersion: Literal["meal_plan_operation.v1"]
    operations: list[MealPlanOperationDraftModel] = Field(min_length=1, max_length=28)
    source: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Meal Log (`meal_log_operation.v1`)
# ---------------------------------------------------------------------------


class MealLogOpFoodItemInputDraftModel(DraftContractModel):
    """Model-facing lean meal log food item (only foodId required; strips server stock projections)."""

    entryId: str | None = Field(
        default=None,
        description="可选：update_composition 保留既有条目时填原 entryId（来自 meal_log.read_recent.foodEntries[].id）。",
    )
    foodId: str = Field(
        min_length=1,
        description="真实食物 ID（必填，来自 food.search/catalog.resolve(kind=food) 或组合变更篮 `$ref:<key>`）。",
    )
    name: str = Field(default="", max_length=80, description="可选：食物名称（可省略，服务端按 foodId 填充）。")
    servings: float = Field(default=1.0, gt=0, description="食用份数（大于 0，默认 1）。")
    note: str = Field(default="", max_length=500, description="可选：该道菜的单独备注。")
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

    @model_validator(mode="after")
    def _validate_stock_quantity_when_deducting(self) -> "MealLogOpFoodItemInputDraftModel":
        if self.deductStock and self.stockQuantity is not None:
            raw = str(self.stockQuantity).strip()
            if raw:
                try:
                    parsed = Decimal(raw)
                except (InvalidOperation, TypeError, ValueError) as exc:
                    raise ValueError("deductStock=true 时 stockQuantity 必须为大于 0 的有效数字") from exc
                if not parsed.is_finite() or parsed <= 0:
                    raise ValueError("deductStock=true 时 stockQuantity 必须大于 0")
        return self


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
    planItemId: str | None = Field(
        default=None,
        description="可选：关联的餐食计划项 ID（标记该计划已吃；组合变更篮中可传 `$ref:<plan_key>` 或 `$ref:<plan_key>.0`）。",
    )
    expectedPlanItemRowVersion: int | None = Field(
        default=None,
        ge=1,
        description="可选：关联计划项的并发版本号（来自 meal_plan.read_existing）。",
    )
    syncToPlan: bool | None = Field(
        default=None,
        description="可选：未关联已有 planItemId 时是否自动同步写入当日餐食安排并标为已吃（默认 true）。",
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
    """Model-facing lean input schema for `meal_log.create_draft` (`meal_log_operation.v1`)."""

    draftType: Literal["meal_log"] = Field(
        default="meal_log",
        description="可选：草稿类型，固定为 meal_log（可省略，服务端自动补齐）。",
    )
    schemaVersion: Literal["meal_log_operation.v1"] = Field(
        default="meal_log_operation.v1",
        description="可选：草稿版本，固定为 meal_log_operation.v1（可省略，服务端自动补齐）。",
    )
    action: MealLogActionLiteral = Field(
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
    payload: MealLogOperationInputPayloadDraftModel = Field(
        description="操作载荷：create 填 date/mealType/foods 等；update_details 填 notes/mood/participantUserIds/mediaIds；rate_food 填 foodEntryRatings；update_composition 填 foods。",
    )


class MealLogOpFoodItemDraftModel(DraftContractModel):
    entryId: str | None = None
    foodId: str = Field(min_length=1)
    name: str = Field(max_length=80)
    foodType: FoodTypeLiteral = "selfMade"
    servings: float = Field(gt=0)
    note: str = Field(max_length=500)
    rating: float | None = Field(default=None, ge=0.5, le=5)
    deductStock: bool = False
    stockQuantity: str = ""
    stockUnit: str = Field(default="", max_length=32)
    stockDefaultUnit: str = Field(default="", max_length=32)
    stockConversionRatio: str = ""
    stockCurrentQuantity: str = ""
    stockAfterQuantity: str = ""


class MealLogOperationPayloadDraftModel(DraftContractModel):
    date: str = Field(default="", min_length=10, max_length=10)
    mealType: MealTypeLiteral = "dinner"
    participantUserIds: list[str] = Field(default_factory=list, max_length=20)
    mood: str = Field(default="", max_length=255)
    mediaIds: list[str] = Field(default_factory=list, max_length=20)
    planItemId: str | None = None
    expectedPlanItemRowVersion: int | None = Field(default=None, ge=1)
    syncToPlan: bool = True
    foods: list[MealLogOpFoodItemDraftModel] = Field(default_factory=list, min_length=1, max_length=20)
    notes: str = Field(default="", max_length=1000)
    foodEntryRatings: list[MealLogFoodEntryRatingDraftModel] = Field(default_factory=list, max_length=20)
    inventoryAdjustment: Literal["none"] = "none"


class MealLogDraftModel(DraftContractModel):
    draftType: Literal["meal_log"]
    schemaVersion: Literal["meal_log_operation.v1"]
    action: MealLogActionLiteral
    targetId: str | None = None
    expectedRowVersion: int | None = Field(default=None, ge=1)
    before: dict[str, Any] | None = None
    payload: MealLogOperationPayloadDraftModel = Field(
        description="create 填 date/mealType/foods 等；update_details 填 notes/mood/participantUserIds/mediaIds；rate_food 填 foodEntryRatings[{id,rating}]；update_composition 填 foods[{entryId?,foodId,servings,note?}]。",
    )
