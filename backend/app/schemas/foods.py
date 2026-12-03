from __future__ import annotations

from datetime import date as date_type, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.enums import FoodType, InventoryConfirmationSource, MealType
from app.schemas.ingredients import IngredientUnitConversion
from app.schemas.media import MediaAssetOut
from app.schemas.recipes import CookRecipeShortageOut


class FoodOut(BaseModel):
    id: str
    family_id: str
    name: str
    type: FoodType
    category: str
    flavor_tags: list[str]
    scene_tags: list[str] = Field(default_factory=list)
    suitable_meal_types: list[MealType] = Field(default_factory=list)
    source_name: str
    purchase_source: str
    scene: str
    images: list[MediaAssetOut]
    notes: str
    routine_note: str
    price: float | None = None
    rating: int | None = None
    repurchase: bool | None = None
    expiry_date: date_type | None = None
    stock_quantity: float | None = None
    stock_unit: str
    storage_location: str
    default_unit: str = ""
    default_storage: str = ""
    linked_ingredient_id: str | None = None
    default_low_stock_threshold: float | None = None
    unit_conversions: list[IngredientUnitConversion] = Field(default_factory=list)
    favorite: bool
    recipe_id: str | None = None
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    created_by: str | None = None
    updated_by: str | None = None
    row_version: int = 1
    inventory_last_confirmed_at: datetime | None = None
    inventory_last_confirmed_by: str | None = None
    inventory_confirmation_source: InventoryConfirmationSource | None = None


class FoodStockChangeRequest(BaseModel):
    quantity: float = Field(gt=0)
    unit: str | None = Field(default=None, max_length=32)
    expiry_date: date_type | None = None
    purchase_source: str | None = Field(default=None, max_length=120)
    storage_location: str | None = Field(default=None, max_length=120)
    note: str = Field(default="", max_length=255)
    reason: str = Field(default="", max_length=255)
    expected_row_version: int = Field(ge=1)
    client_request_id: str | None = Field(default=None, min_length=1, max_length=120)

    @field_validator("client_request_id")
    @classmethod
    def _validate_client_request_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("client_request_id 不能为空")
        if len(cleaned) > 120:
            raise ValueError("client_request_id 不能超过 120 个字符")
        return cleaned


class FoodStockChangeOut(FoodOut):
    pass


class FoodRecommendationRecipeAvailabilityOut(BaseModel):
    recipe_id: str
    availability: Literal["ready", "partial", "missing"]
    availability_score: float
    ready_count: int
    total_count: int
    shortages: list[CookRecipeShortageOut] = Field(default_factory=list)


class FoodRecommendationItemOut(BaseModel):
    food: FoodOut
    score: float
    reasons: list[str] = Field(default_factory=list)
    primary_action: Literal["cook_recipe", "quick_add_meal", "review_food"]
    recipe_availability: FoodRecommendationRecipeAvailabilityOut | None = None


class FoodRecommendationsOut(BaseModel):
    target_meal_type: MealType
    target_date: date_type
    items: list[FoodRecommendationItemOut] = Field(default_factory=list)


class CreateFoodRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str
    type: FoodType
    category: str
    flavor_tags: list[str] = Field(default_factory=list)
    scene_tags: list[str] = Field(default_factory=list)
    suitable_meal_types: list[MealType] = Field(default_factory=list)
    source_name: str = ""
    purchase_source: str = ""
    scene: str = ""
    notes: str = ""
    routine_note: str = ""
    price: float | None = None
    rating: int | None = None
    repurchase: bool | None = None
    default_unit: str | None = Field(default=None, max_length=32)
    default_storage: str | None = Field(default=None, max_length=120)
    linked_ingredient_id: str | None = Field(default=None, max_length=64)
    default_low_stock_threshold: float | None = Field(default=None, allow_inf_nan=False)
    unit_conversions: list[IngredientUnitConversion] | None = None
    favorite: bool = False
    recipe_id: str | None = None
    media_ids: list[str] = Field(default_factory=list)
    pending_image_job_id: str | None = None

    @model_validator(mode="after")
    def validate_food_details(self) -> "CreateFoodRequest":
        if self.rating is not None and (self.rating < 1 or self.rating > 5):
            raise ValueError("评分必须在 1 到 5 之间")
        if self.price is not None and self.price < 0:
            raise ValueError("价格不能为负数")
        if self.default_low_stock_threshold is not None:
            if not math.isfinite(self.default_low_stock_threshold):
                raise ValueError("默认低库存提醒值必须是有限数字")
            try:
                quantized = Decimal(str(self.default_low_stock_threshold)).quantize(
                    Decimal("0.01"),
                    rounding=ROUND_HALF_UP,
                )
            except (InvalidOperation, ValueError) as exc:
                raise ValueError("默认低库存提醒值格式不正确") from exc
            if quantized <= Decimal("0.00"):
                raise ValueError("默认低库存提醒值必须大于 0")
            if quantized > Decimal("99999999.99"):
                raise ValueError("默认低库存提醒值超出合法范围")
        return self


class UpdateFoodRequest(CreateFoodRequest):
    # Optional for AI draft payloads (they carry expectedRowVersion on the outer operation); HTTP routes require it.
    expected_row_version: int | None = Field(default=None, ge=1)


class UpdateFoodFavoriteRequest(BaseModel):
    favorite: bool
    expected_row_version: int = Field(ge=1)


class FoodArchiveRequest(BaseModel):
    expected_row_version: int = Field(ge=1)

    @field_validator("expected_row_version", mode="before")
    @classmethod
    def _reject_bool_row_version(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("版本号必须是大于等于 1 的整数")
        return value
