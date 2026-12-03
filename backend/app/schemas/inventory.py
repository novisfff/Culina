from __future__ import annotations

from datetime import date as date_type, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.enums import (
    IngredientQuantityTrackingMode,
    InventoryConfirmationSource,
    InventoryStatus,
)


class InventoryItemOut(BaseModel):
    id: str
    family_id: str
    target_type: Literal["ingredient", "food"] = "ingredient"
    ingredient_id: str | None = None
    ingredient_name: str = ""
    food_id: str | None = None
    food_name: str | None = None
    quantity_tracking_mode: IngredientQuantityTrackingMode = IngredientQuantityTrackingMode.TRACK_QUANTITY
    quantity: float
    consumed_quantity: float
    disposed_quantity: float
    remaining_quantity: float
    unit: str
    entered_quantity: float | None = None
    entered_unit: str | None = None
    status: InventoryStatus
    purchase_date: date_type
    expiry_date: date_type | None = None
    storage_location: str
    notes: str
    low_stock_threshold: float
    created_at: datetime
    updated_at: datetime
    created_by: str | None = None
    updated_by: str | None = None
    row_version: int
    expiry_alert_snoozed_until: date_type | None = None
    expiry_reviewed_at: datetime | None = None
    expiry_reviewed_by: str | None = None
    last_confirmed_at: datetime | None = None
    last_confirmed_by: str | None = None
    last_confirmation_source: InventoryConfirmationSource | None = None


def _normalize_optional_client_request_id(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("client_request_id 不能为空")
    if len(cleaned) > 120:
        raise ValueError("client_request_id 不能超过 120 个字符")
    return cleaned


class CreateInventoryItemRequest(BaseModel):
    ingredient_id: str
    quantity: float | None = Field(default=None, gt=0)
    unit: str | None = Field(default=None, min_length=1)
    status: InventoryStatus
    purchase_date: date_type
    expiry_date: date_type | None = None
    storage_location: str
    notes: str = ""
    low_stock_threshold: float = Field(default=0, ge=0)
    client_request_id: str | None = Field(default=None, min_length=1, max_length=120)

    @field_validator("client_request_id")
    @classmethod
    def _validate_client_request_id(cls, value: str | None) -> str | None:
        return _normalize_optional_client_request_id(value)


class ConsumeInventoryRequest(BaseModel):
    ingredient_id: str
    quantity: float | None = Field(default=None, gt=0)
    unit: str | None = Field(default=None, min_length=1)
    client_request_id: str | None = Field(default=None, min_length=1, max_length=120)

    @field_validator("client_request_id")
    @classmethod
    def _validate_client_request_id(cls, value: str | None) -> str | None:
        return _normalize_optional_client_request_id(value)


class ConsumeInventoryResponse(BaseModel):
    ingredient_id: str
    unit: str
    consumed_quantity: float
    affected_item_ids: list[str] = Field(default_factory=list)


class VersionedInventoryItemRef(BaseModel):
    inventory_item_id: str
    expected_row_version: int = Field(ge=1)


def _normalize_exclusive_target_ids(
    ingredient_id: str | None,
    food_id: str | None,
) -> tuple[str | None, str | None]:
    normalized_ingredient_id = ingredient_id.strip() if isinstance(ingredient_id, str) and ingredient_id.strip() else None
    normalized_food_id = food_id.strip() if isinstance(food_id, str) and food_id.strip() else None
    if bool(normalized_ingredient_id) == bool(normalized_food_id):
        raise ValueError("ingredient_id 和 food_id 必须且只能提供一个")
    return normalized_ingredient_id, normalized_food_id


class DisposeExpiredInventoryRequest(BaseModel):
    ingredient_id: str | None = None
    food_id: str | None = None
    items: list[VersionedInventoryItemRef] = Field(min_length=1)
    client_request_id: str | None = Field(default=None, min_length=1, max_length=120)

    @field_validator("client_request_id")
    @classmethod
    def _validate_client_request_id(cls, value: str | None) -> str | None:
        return _normalize_optional_client_request_id(value)

    @model_validator(mode="after")
    def validate_exclusive_target(self) -> DisposeExpiredInventoryRequest:
        self.ingredient_id, self.food_id = _normalize_exclusive_target_ids(
            self.ingredient_id,
            self.food_id,
        )
        return self


class DisposeExpiredInventoryResponse(BaseModel):
    target_type: Literal["ingredient", "food"] = "ingredient"
    ingredient_id: str | None = None
    food_id: str | None = None
    disposed_item_ids: list[str] = Field(default_factory=list)
    disposed_count: int


class SnoozeExpiryAlertsRequest(BaseModel):
    action: Literal["retain_expired", "snooze_upcoming"]
    ingredient_id: str | None = None
    food_id: str | None = None
    items: list[VersionedInventoryItemRef] = Field(min_length=1)
    snoozed_until: date_type

    @model_validator(mode="after")
    def validate_exclusive_target(self) -> SnoozeExpiryAlertsRequest:
        self.ingredient_id, self.food_id = _normalize_exclusive_target_ids(
            self.ingredient_id,
            self.food_id,
        )
        return self


class SnoozeExpiryAlertsResponse(BaseModel):
    target_type: Literal["ingredient", "food"] = "ingredient"
    ingredient_id: str | None = None
    food_id: str | None = None
    snoozed_item_ids: list[str] = Field(default_factory=list)
    snoozed_count: int
    reviewed_expired_count: int
    snoozed_until: date_type


class CorrectInventoryExpiryDateRequest(BaseModel):
    expiry_date: date_type
    expected_row_version: int = Field(ge=1)
    client_request_id: str | None = Field(default=None, min_length=1, max_length=120)

    @field_validator("client_request_id")
    @classmethod
    def _validate_client_request_id(cls, value: str | None) -> str | None:
        return _normalize_optional_client_request_id(value)


class DisposeInventoryRequest(BaseModel):
    inventory_item_id: str
    expected_row_version: int = Field(ge=1)
    quantity: float | None = Field(default=None, gt=0)
    unit: str | None = Field(default=None, min_length=1)
    reason: str = Field(min_length=1, max_length=255)
    client_request_id: str | None = Field(default=None, min_length=1, max_length=120)

    @field_validator("client_request_id")
    @classmethod
    def _validate_client_request_id(cls, value: str | None) -> str | None:
        return _normalize_optional_client_request_id(value)


class DisposeInventoryResponse(BaseModel):
    ingredient_id: str
    inventory_item_id: str
    unit: str
    disposed_quantity: float
    remaining_quantity: float
