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


class ShoppingListDraftModel(DraftContractModel):
    draftType: Literal["shopping_list"]
    schemaVersion: Literal["shopping_list.v1", "shopping_list_operation.v1"]
    sourceDraftId: str | None = None
    items: list[ShoppingCreateItemDraftModel] = Field(default_factory=list, min_length=1, max_length=100)
    operations: list[ShoppingOperationDraftModel] = Field(default_factory=list, min_length=1, max_length=100)


class MealPlanMissingIngredientDraftModel(DraftContractModel):
    ingredientId: str | None = None
    name: str = Field(min_length=1, max_length=80)
    quantity: float = Field(gt=0)
    unit: str = Field(min_length=1, max_length=20)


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


class MealLogFoodEntryRatingDraftModel(DraftContractModel):
    id: str = Field(min_length=1)
    rating: float | None = Field(default=None, ge=0.5, le=5)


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
