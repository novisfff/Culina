"""Pydantic v2 Draft SSOT models for recipe domains (`recipe`, `recipe_cook`).

AST boundary: MUST NEVER import `app.ai.*`.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field

from app.services.ai_contracts.drafts.base import DraftContractModel
from app.services.ai_contracts.drafts.planning import MealTypeLiteral, QuantityTrackingModeLiteral

SceneTagStr = Annotated[str, Field(min_length=1, pattern=r"^[^,，、/；;\n]+$")]


class RecipeIngredientItemDraftModel(DraftContractModel):
    ingredient_id: str = Field(min_length=1)
    ingredient_name: str
    quantity: float | None = Field(default=None, gt=0)
    unit: str | None = None
    note: str = ""


class RecipeStepDraftModel(DraftContractModel):
    title: str
    text: str
    icon: Literal["pan", "tomato", "bowl", "timer", "tip", "plate"]
    summary: str
    estimated_minutes: int | None = Field(ge=1, le=60)
    tip: str
    key_points: list[str] = Field(max_length=3)


class RecipeBaseDraftModel(DraftContractModel):
    title: str
    servings: int = Field(ge=1, le=12)
    prep_minutes: int = Field(ge=5, le=240)
    difficulty: Literal["easy", "medium", "hard"]
    ingredient_items: list[RecipeIngredientItemDraftModel] = Field(min_length=1, max_length=12)
    steps: list[RecipeStepDraftModel] = Field(min_length=3, max_length=8)
    tips: str
    scene_tags: list[SceneTagStr] = Field(max_length=6)


class RecipeCreateDraftModel(RecipeBaseDraftModel):
    tips: str = ""
    scene_tags: list[SceneTagStr] = Field(default_factory=list, max_length=6)
    media_ids: list[str] = Field(default_factory=list, max_length=20)
    draftType: Literal["recipe"] = "recipe"
    schemaVersion: Literal["recipe.v1", "recipe_operation.v1"] = "recipe.v1"


# Unified create / operation-envelope recipe draft model.
class RecipeToolDraftModel(DraftContractModel):
    title: str = ""
    servings: int = Field(default=2, ge=1, le=12)
    prep_minutes: int = Field(default=20, ge=5, le=240)
    difficulty: Literal["easy", "medium", "hard"] = "easy"
    ingredient_items: list[RecipeIngredientItemDraftModel] = Field(default_factory=list, min_length=1, max_length=12)
    steps: list[RecipeStepDraftModel] = Field(default_factory=list, min_length=3, max_length=8)
    tips: str = ""
    scene_tags: list[SceneTagStr] = Field(default_factory=list, max_length=6)
    media_ids: list[str] = Field(default_factory=list, max_length=20)
    draftType: Literal["recipe"] = "recipe"
    schemaVersion: Literal["recipe.v1", "recipe_operation.v1"] = "recipe.v1"
    action: Literal["create", "update", "delete"] = "create"
    targetId: str | None = None
    expectedRowVersion: int | None = Field(default=None, ge=1)
    before: dict[str, Any] | None = None
    payload: dict[str, Any] = Field(
        default_factory=dict,
        description="create/update 同顶层菜谱字段；delete 可填 reason。",
    )


class RecipeCookPreviewBatchDraftModel(DraftContractModel):
    inventory_item_id: str = Field(min_length=1)
    quantity: float = Field(gt=0)
    unit: str = Field(min_length=1, max_length=32)
    purchase_date: str = Field(min_length=10, max_length=10)
    expiry_date: str | None = None
    storage_location: str = Field(min_length=1, max_length=120)


class RecipeCookPreviewItemDraftModel(DraftContractModel):
    ingredient_id: str = Field(min_length=1)
    ingredient_name: str = Field(min_length=1, max_length=120)
    requested_quantity: float = Field(gt=0)
    unit: str = Field(min_length=1, max_length=32)
    quantity_tracking_mode: QuantityTrackingModeLiteral = "track_quantity"
    deduction_note: str | None = Field(default=None, max_length=255)
    batches: list[RecipeCookPreviewBatchDraftModel] = Field(max_length=50)


class RecipeCookShortageDraftModel(DraftContractModel):
    ingredient_id: str | None = None
    ingredient_name: str = Field(min_length=1, max_length=120)
    required_quantity: float = Field(ge=0)
    available_quantity: float = Field(ge=0)
    missing_quantity: float = Field(gt=0)
    unit: str = Field(min_length=1, max_length=32)
    shortage_type: str = Field(default="", max_length=64)


class RecipeCookBoundaryBatchDraftModel(DraftContractModel):
    inventoryItemId: str = Field(min_length=1, max_length=64)
    expectedRowVersion: int = Field(ge=1)


class RecipeCookInventoryBoundaryDraftModel(DraftContractModel):
    ingredientId: str = Field(min_length=1, max_length=64)
    quantityTrackingMode: QuantityTrackingModeLiteral
    expectedIngredientRowVersion: int = Field(ge=1)
    stateId: str | None = Field(max_length=64)
    expectedStateRowVersion: int | None = Field(ge=1)
    batches: list[RecipeCookBoundaryBatchDraftModel] = Field(max_length=100)


class RecipeCookDraftModel(DraftContractModel):
    draftType: Literal["recipe_cook"]
    schemaVersion: Literal["recipe_cook_operation.v2"]
    recipeId: str = Field(min_length=1)
    title: str = Field(min_length=1, max_length=120)
    expectedRowVersion: int | None = Field(default=None, ge=1)
    before: dict[str, Any] | None = None
    servings: float = Field(gt=0)
    date: str = Field(min_length=10, max_length=10)
    mealType: MealTypeLiteral
    participantUserIds: list[str] = Field(default_factory=list, max_length=20)
    notes: str = Field(default="", max_length=1000)
    planItemId: str | None = None
    expectedPlanItemRowVersion: int | None = Field(default=None, ge=1)
    resultNote: str = Field(default="", max_length=2000)
    adjustments: str = Field(default="", max_length=2000)
    rating: int | None = Field(default=None, ge=1, le=5)
    operationId: str | None = Field(default=None, min_length=1, max_length=64)
    previewItems: list[RecipeCookPreviewItemDraftModel] = Field(max_length=50)
    shortages: list[RecipeCookShortageDraftModel] = Field(max_length=50)
    inventoryBoundaries: list[RecipeCookInventoryBoundaryDraftModel] = Field(
        max_length=50,
        description="后端根据库存预览固化的并发边界；模型不需要自行填写。",
    )
