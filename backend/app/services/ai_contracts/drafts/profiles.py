"""Pydantic v2 Draft SSOT models for profile domains (`ingredient_profile`, `food_profile`).

AST boundary: MUST NEVER import `app.ai.*`.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field

from app.services.ai_contracts.drafts.base import DraftContractModel
from app.services.ai_contracts.drafts.planning import (
    FoodTypeLiteral,
    MealTypeLiteral,
    QuantityTrackingModeLiteral,
)

FoodTagStr = Annotated[str, Field(max_length=40)]


class IngredientUnitConversionDraftModel(DraftContractModel):
    unit: str = Field(min_length=1, max_length=32)
    ratio_to_default: float = Field(gt=0)


class FoodUnitConversionDraftModel(DraftContractModel):
    unit: str = Field(min_length=1, max_length=20)
    ratio_to_default: float = Field(gt=0)


class IngredientProfileCreatePayloadDraftModel(DraftContractModel):
    name: str = Field(min_length=1, max_length=120)
    category: str = Field(min_length=1, max_length=120)
    default_unit: str = Field(min_length=1, max_length=32)
    quantity_tracking_mode: QuantityTrackingModeLiteral = "track_quantity"
    unit_conversions: list[IngredientUnitConversionDraftModel] = Field(default_factory=list, max_length=20)
    default_storage: str = Field(min_length=1, max_length=120)
    default_expiry_mode: Literal["days", "manual_date", "none"]
    default_expiry_days: int | None = Field(default=None, ge=1, le=3650)
    default_low_stock_threshold: float | None = Field(default=None, gt=0)
    notes: str = Field(default="", max_length=5000)
    media_ids: list[str] = Field(default_factory=list, max_length=20)


class IngredientProfilePayloadDraftModel(DraftContractModel):
    name: str = Field(default="", min_length=1, max_length=120)
    category: str = Field(default="", min_length=1, max_length=120)
    default_unit: str = Field(default="", min_length=1, max_length=32)
    quantity_tracking_mode: QuantityTrackingModeLiteral = "track_quantity"
    unit_conversions: list[IngredientUnitConversionDraftModel] = Field(default_factory=list, max_length=20)
    default_storage: str = Field(default="", min_length=1, max_length=120)
    default_expiry_mode: Literal["days", "manual_date", "none"] = "none"
    default_expiry_days: int | None = Field(default=None, ge=1, le=3650)
    default_low_stock_threshold: float | None = Field(default=None, gt=0)
    notes: str = Field(default="", max_length=5000)
    media_ids: list[str] = Field(default_factory=list, max_length=20)
    target_mode: QuantityTrackingModeLiteral = "track_quantity"
    presence_resolution: dict[str, Any] | None = None
    exact_resolution: dict[str, Any] | None = None
    expected_ingredient_row_version: int = Field(default=1, ge=1)
    expected_state_row_version: int | None = Field(default=None, ge=1)
    observed_batches: list[dict[str, Any]] = Field(default_factory=list)


class IngredientProfileBatchOperationDraftModel(DraftContractModel):
    operationId: str | None = Field(default=None, min_length=1, max_length=64)
    operation_id: str | None = Field(default=None, min_length=1, max_length=64)
    action: Literal["create"]
    payload: IngredientProfileCreatePayloadDraftModel = Field(
        description="同顶层 payload 的 create 字段（name/category/default_unit/default_storage/default_expiry_mode 必填）。"
    )


class IngredientProfileDraftModel(DraftContractModel):
    draftType: Literal["ingredient_profile"]
    schemaVersion: Literal["ingredient_profile.v1", "ingredient_profile_operation.v1"]
    action: Literal["create", "update", "transition_tracking_mode"] = "create"
    targetId: str | None = None
    expectedRowVersion: int | None = Field(default=None, ge=1)
    before: dict[str, Any] | None = None
    payload: IngredientProfilePayloadDraftModel = Field(
        default_factory=IngredientProfilePayloadDraftModel,
        description="create/update 必填 name/category/default_unit/default_storage/default_expiry_mode；transition_tracking_mode 填 target_mode 及 resolution。",
    )
    operations: list[IngredientProfileBatchOperationDraftModel] = Field(default_factory=list, min_length=1, max_length=5)


class FoodProfileFieldsDraftModel(DraftContractModel):
    name: str = Field(default="", min_length=1, max_length=80)
    type: FoodTypeLiteral = Field(
        default="selfMade",
        description="selfMade/takeout/diningOut/readyMade/instant/packaged。",
    )
    category: str = Field(default="", min_length=1, max_length=80)
    flavor_tags: list[FoodTagStr] = Field(default_factory=list, max_length=20)
    scene_tags: list[FoodTagStr] = Field(default_factory=list, max_length=20)
    suitable_meal_types: list[MealTypeLiteral] = Field(default_factory=list, max_length=4)
    source_name: str = Field(default="", max_length=80)
    purchase_source: str = Field(default="", max_length=80)
    scene: str = Field(default="", max_length=255)
    notes: str = Field(default="", max_length=1000)
    routine_note: str = Field(default="", max_length=1000)
    price: float | None = Field(default=None, ge=0)
    rating: int | None = Field(default=None, ge=1, le=5)
    repurchase: bool | None = None
    default_unit: str = Field(default="", max_length=20)
    default_storage: Literal["冷藏", "冷冻", "常温", ""] = ""
    linked_ingredient_id: str | None = None
    default_low_stock_threshold: float | None = Field(default=None, gt=0)
    unit_conversions: list[FoodUnitConversionDraftModel] = Field(default_factory=list, max_length=20)
    favorite: bool = False
    recipe_id: str | None = None
    media_ids: list[str] = Field(default_factory=list, max_length=20)


class FoodProfileDraftModel(FoodProfileFieldsDraftModel):
    draftType: Literal["food_profile"]
    schemaVersion: Literal["food_profile.v1", "food_profile_operation.v1"]
    action: Literal["create", "update", "set_favorite"] = "create"
    targetId: str | None = None
    expectedRowVersion: int | None = Field(default=None, ge=1)
    before: dict[str, Any] | None = None
    payload: FoodProfileFieldsDraftModel = Field(
        default_factory=FoodProfileFieldsDraftModel,
        description="create/update 同顶层食物字段（name/type/category 必填）；set_favorite 只填 favorite(boolean)。",
    )
