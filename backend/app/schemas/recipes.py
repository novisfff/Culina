from __future__ import annotations

from datetime import date as date_type, datetime
from decimal import Decimal
from typing import Literal, Self

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.enums import Difficulty, MealType
from app.schemas.media import MediaAssetOut


class RecipeIngredientIn(BaseModel):
    ingredient_id: str | None = None
    ingredient_name: str = Field(min_length=1)
    quantity: float | None = Field(default=None, gt=0)
    unit: str = ""
    note: str = ""

    @field_validator("unit", mode="before")
    @classmethod
    def _coerce_null_unit(cls, value: object) -> object:
        return "" if value is None else value


class RecipeIngredientOut(RecipeIngredientIn):
    id: str
    quantity: float = Field(gt=0)
    unit: str = Field(min_length=1)


class RecipeStepIngredientIn(BaseModel):
    ingredient_name: str = Field(min_length=1, max_length=120)
    quantity: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    unit: str = Field(default="", max_length=32)
    note: str = Field(default="", max_length=120)

    @field_validator("ingredient_name", mode="before")
    @classmethod
    def _strip_ingredient_name(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("quantity", mode="before")
    @classmethod
    def _reject_bool_quantity(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("quantity must be a positive number")
        return value

    @field_validator("unit", "note", mode="before")
    @classmethod
    def _coerce_null_optional_text(cls, value: object) -> object:
        if value is None:
            return ""
        return value.strip() if isinstance(value, str) else value


class RecipeStepIngredientOut(BaseModel):
    ingredient_name: str
    quantity: float | None = None
    unit: str = ""
    note: str = ""


class RecipeStepImageIn(BaseModel):
    media_id: str = Field(min_length=1, max_length=64)
    caption: str = Field(default="", max_length=80)

    @field_validator("media_id", mode="before")
    @classmethod
    def _strip_media_id(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("caption", mode="before")
    @classmethod
    def _coerce_caption(cls, value: object) -> object:
        if value is None:
            return ""
        if isinstance(value, str):
            return value.strip()
        return value


class RecipeStepImageOut(BaseModel):
    media_id: str
    caption: str = ""
    image: MediaAssetOut


class RecipeStepIn(BaseModel):
    title: str = ""
    text: str
    icon: str = "pan"
    summary: str = ""
    estimated_minutes: int | None = None
    tip: str = ""
    key_points: list[str] = Field(default_factory=list)
    step_ingredients: list[RecipeStepIngredientIn] = Field(default_factory=list, max_length=24)
    step_images: list[RecipeStepImageIn] = Field(default_factory=list, max_length=3)

    @field_validator("step_ingredients", "step_images", mode="before")
    @classmethod
    def _coerce_null_step_lists(cls, value: object) -> object:
        return [] if value is None else value


class RecipeStepOut(BaseModel):
    id: str
    title: str = ""
    text: str
    icon: str = "pan"
    summary: str = ""
    estimated_minutes: int | None = None
    tip: str = ""
    key_points: list[str] = Field(default_factory=list)
    step_ingredients: list[RecipeStepIngredientOut] = Field(default_factory=list)
    step_images: list[RecipeStepImageOut] = Field(default_factory=list)


class RecipeCookLogOut(BaseModel):
    id: str
    family_id: str
    recipe_id: str
    meal_log_id: str | None = None
    cook_date: date_type
    meal_type: MealType
    servings: float
    result_note: str
    adjustments: str
    rating: int | None = None
    status: str = "applied"
    inventory_operation_id: str | None = None
    food_plan_item_id: str | None = None
    revertible_until: datetime | None = None
    reverted_at: datetime | None = None
    can_revert: bool = False
    created_at: datetime
    updated_at: datetime
    created_by: str | None = None
    updated_by: str | None = None


class CookRecipeShortageOut(BaseModel):
    recipe_ingredient_id: str | None = None
    ingredient_id: str | None = None
    ingredient_name: str
    required_quantity: float
    available_quantity: float
    missing_quantity: float
    unit: str
    shortage_type: str = "quantity"


class RecipeAvailabilityOut(BaseModel):
    recipe_id: str
    availability: Literal["ready", "partial", "missing"]
    availability_score: float
    ready_count: int
    total_count: int
    shortages: list[CookRecipeShortageOut] = Field(default_factory=list)


class RecipeOut(BaseModel):
    id: str
    family_id: str
    title: str
    servings: int
    prep_minutes: int
    difficulty: Difficulty
    ingredient_items: list[RecipeIngredientOut]
    steps: list[RecipeStepOut]
    tips: str
    scene_tags: list[str] = Field(default_factory=list)
    images: list[MediaAssetOut]
    cook_logs: list[RecipeCookLogOut] = Field(default_factory=list)
    availability: RecipeAvailabilityOut | None = None
    archived_at: datetime | None = None
    row_version: int = 1
    created_at: datetime
    updated_at: datetime
    created_by: str | None = None
    updated_by: str | None = None


class RecipeArchiveRequest(BaseModel):
    expected_row_version: int = Field(ge=1)

    @field_validator("expected_row_version", mode="before")
    @classmethod
    def _reject_bool_row_version(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("版本号必须是大于等于 1 的整数")
        return value


class FoodSceneOut(BaseModel):
    id: str
    family_id: str
    name: str
    description: str
    image_prompt: str
    image: MediaAssetOut | None = None
    hidden: bool
    custom: bool
    sort_order: int
    created_at: datetime
    updated_at: datetime
    created_by: str | None = None
    updated_by: str | None = None


class CreateFoodSceneRequest(BaseModel):
    name: str
    description: str = ""
    image_prompt: str = ""
    image_asset_id: str | None = None
    pending_image_job_id: str | None = None
    hidden: bool = False
    custom: bool = True
    sort_order: int = 0


class UpdateFoodSceneRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    image_prompt: str | None = None
    image_asset_id: str | None = None
    pending_image_job_id: str | None = None
    hidden: bool | None = None
    custom: bool | None = None
    sort_order: int | None = None


class CreateRecipeRequest(BaseModel):
    title: str = Field(min_length=1)
    servings: int = Field(gt=0)
    prep_minutes: int = Field(ge=0)
    difficulty: Difficulty
    ingredient_items: list[RecipeIngredientIn] = Field(min_length=1)
    steps: list[RecipeStepIn]
    tips: str = ""
    scene_tags: list[str] = Field(default_factory=list)
    media_ids: list[str] = Field(default_factory=list)
    pending_image_job_id: str | None = None


class UpdateRecipeRequest(CreateRecipeRequest):
    expected_row_version: int = Field(ge=1)


class CookRecipePreviewRequest(BaseModel):
    """Preview-only shape: does not claim a completion identity."""

    servings: float = Field(gt=0)
    allow_partial_inventory_deduction: bool = False


class CookRecipeDraftFields(BaseModel):
    """Shared cook fields for AI draft normalization (no completion claim)."""

    servings: float = Field(gt=0)
    date: date_type | None = None
    meal_type: MealType | None = None
    participant_user_ids: list[str] = Field(default_factory=list)
    notes: str = ""
    result_note: str = ""
    adjustments: str = ""
    rating: int | None = Field(default=None, ge=1, le=5)
    allow_partial_inventory_deduction: bool = False


class CookRecipeRequest(CookRecipeDraftFields):
    completion_request_id: str = Field(min_length=1, max_length=120)
    food_plan_item_id: str | None = None
    expected_food_plan_item_row_version: int | None = Field(default=None, ge=1)
    target_meal_log_id: str | None = None
    expected_meal_log_row_version: int | None = Field(default=None, ge=1)

    @field_validator("food_plan_item_id", "target_meal_log_id", mode="before")
    @classmethod
    def normalize_optional_target_ids(cls, value: object) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None

    @model_validator(mode="after")
    def require_occ_version_pairs(self) -> Self:
        if self.food_plan_item_id and self.expected_food_plan_item_row_version is None:
            raise ValueError("计划来源完成请求必须提供 expected_food_plan_item_row_version")
        if self.expected_food_plan_item_row_version is not None and not self.food_plan_item_id:
            raise ValueError("expected_food_plan_item_row_version 不能脱离 food_plan_item_id 使用")
        if self.target_meal_log_id and self.expected_meal_log_row_version is None:
            raise ValueError("加入已有餐时必须提供 expected_meal_log_row_version")
        if self.expected_meal_log_row_version is not None and not self.target_meal_log_id:
            raise ValueError("expected_meal_log_row_version 不能脱离 target_meal_log_id 使用")
        return self


class CookRecipeConsumedItemOut(BaseModel):
    ingredient_id: str
    ingredient_name: str
    requested_quantity: float
    unit: str
    quantity_tracking_mode: str = "track_quantity"
    deduction_note: str | None = None
    affected_item_ids: list[str] = Field(default_factory=list)


class CookRecipePreviewBatchOut(BaseModel):
    inventory_item_id: str
    quantity: float
    unit: str
    purchase_date: date_type
    expiry_date: date_type | None = None
    storage_location: str


class CookRecipePreviewItemOut(BaseModel):
    ingredient_id: str
    ingredient_name: str
    requested_quantity: float
    unit: str
    quantity_tracking_mode: str = "track_quantity"
    deduction_note: str | None = None
    batches: list[CookRecipePreviewBatchOut] = Field(default_factory=list)


class CookRecipeResponse(BaseModel):
    recipe_id: str
    consumed_items: list[CookRecipeConsumedItemOut] = Field(default_factory=list)
    shortages: list[CookRecipeShortageOut] = Field(default_factory=list)
    meal_log_id: str | None = None
    cook_log_id: str | None = None
    inventory_operation_id: str | None = None
    revertible_until: datetime | None = None
    can_revert: bool = False
    replayed: bool = False


class RevertRecipeCookLogResponse(BaseModel):
    cook_log_id: str
    recipe_id: str
    status: str = "reverted"
    reverted_at: datetime
    reverted_inventory_operation_id: str | None = None
    deleted_meal_log_id: str | None = None
    updated_meal_log_id: str | None = None
    restored_food_plan_item_id: str | None = None
    replayed: bool = False


class CookRecipePreviewResponse(BaseModel):
    recipe_id: str
    preview_items: list[CookRecipePreviewItemOut] = Field(default_factory=list)
    shortages: list[CookRecipeShortageOut] = Field(default_factory=list)


class RecipeDiscoverySectionOut(BaseModel):
    recipe_ids: list[str] = Field(default_factory=list)
    recipes: list[RecipeOut] = Field(default_factory=list)


class RecipeDiscoveryOut(BaseModel):
    recommended: RecipeDiscoverySectionOut
    ready: RecipeDiscoverySectionOut
    quick: RecipeDiscoverySectionOut
    missing: RecipeDiscoverySectionOut


class RecipeStatsItemOut(BaseModel):
    recipe_id: str
    recipe_title: str
    count: int
    last_used_at: date_type | None = None


class RecipeStatsOut(BaseModel):
    total_cooks: int
    recently_cooked: list[RecipeStatsItemOut] = Field(default_factory=list)
    frequent: list[RecipeStatsItemOut] = Field(default_factory=list)


class FoodPlanItemOut(BaseModel):
    id: str
    family_id: str
    user_id: str | None = Field(default=None, description="兼容的创建者引用，不用于菜单访问控制")
    food_id: str
    food_name: str
    food_type: str
    recipe_id: str | None = None
    recipe_title: str = ""
    plan_date: date_type
    meal_type: MealType
    note: str
    status: str
    completed_at: datetime | None = None
    meal_log_id: str | None = None
    created_at: datetime
    updated_at: datetime
    created_by: str | None = None
    updated_by: str | None = None
    row_version: int = 1


class CreateFoodPlanItemRequest(BaseModel):
    food_id: str
    plan_date: date_type
    meal_type: MealType
    note: str = ""


class UpdateFoodPlanItemRequest(BaseModel):
    food_id: str | None = None
    plan_date: date_type | None = None
    meal_type: MealType | None = None
    note: str | None = None
    status: str | None = Field(default=None, description="可更新为 planned 或 skipped；cooked 由做菜完成或记餐流程设置")
    expected_row_version: int = Field(ge=1)


class CompleteFoodPlanItemRequest(BaseModel):
    expected_food_plan_item_row_version: int = Field(ge=1)
    target_meal_log_id: str | None = None
    expected_meal_log_row_version: int | None = Field(default=None, ge=1)
    participant_user_ids: list[str] | None = None
    deduct_food_stock: bool = False
    deduct_quantity: Decimal | None = Field(default=None, gt=0)
    deduct_unit: str | None = Field(default=None, max_length=32)
    deduct_linked_ingredient: bool = False

    @field_validator("target_meal_log_id", "deduct_unit", mode="before")
    @classmethod
    def normalize_target_meal_log_id(cls, value: object) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None

    @field_validator("participant_user_ids")
    @classmethod
    def normalize_participant_user_ids(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned_list: list[str] = []
        for item in value:
            cleaned = str(item or "").strip()
            if not cleaned:
                raise ValueError("参与成员 ID 不能为空")
            cleaned_list.append(cleaned)
        return cleaned_list

    @model_validator(mode="after")
    def require_target_version_pair(self) -> Self:
        if self.target_meal_log_id and self.expected_meal_log_row_version is None:
            raise ValueError("加入已有餐时必须提供 expected_meal_log_row_version")
        if self.expected_meal_log_row_version is not None and not self.target_meal_log_id:
            raise ValueError("expected_meal_log_row_version 不能脱离 target_meal_log_id 使用")
        if self.target_meal_log_id and self.participant_user_ids is not None:
            raise ValueError("加入已有餐时不能通过此接口修改参与人，请留空并单独更新餐食详情")
        if not self.deduct_food_stock and not self.deduct_linked_ingredient:
            if self.deduct_quantity is not None or self.deduct_unit is not None:
                raise ValueError("未启用扣减库存时不能指定 deduct_quantity 或 deduct_unit")
        return self

