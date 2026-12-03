"""Pydantic v2 Draft SSOT models for inventory domains (`inventory_intake`, `inventory_operation`).

AST boundary: MUST NEVER import `app.ai.*`.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from app.services.ai_contracts.drafts.base import DraftContractModel
from app.services.ai_contracts.drafts.planning import QuantityTrackingModeLiteral


class InventoryIntakePackageConversionDraftModel(DraftContractModel):
    ratio: str | float | None = None
    targetUnit: str | None = Field(default=None, max_length=32)
    evidence: str | None = Field(default=None, max_length=255)


class InventoryIntakeItemDraftModel(DraftContractModel):
    lineId: str = Field(min_length=1, max_length=64)
    sourceLineId: str = Field(min_length=1, max_length=64)
    sourceText: str = Field(min_length=1, max_length=255)
    sourceKind: Literal["shopping_item", "direct"]
    action: Literal["stock_and_fulfill", "fulfill_without_stock", "stock_only", "skip"]
    shoppingItemId: str | None = Field(default=None, max_length=64)
    title: str | None = Field(default=None, max_length=120)
    expectedShoppingItemRowVersion: int | None = Field(default=None, ge=1)
    targetKind: Literal["exact_ingredient", "presence_ingredient", "food", "none"]
    targetId: str | None = Field(default=None, max_length=64)
    expectedIngredientRowVersion: int | None = Field(default=None, ge=1)
    expectedFoodRowVersion: int | None = Field(default=None, ge=1)
    stateId: str | None = Field(default=None, max_length=64)
    expectedStateRowVersion: int | None = Field(default=None, ge=1)
    plannedQuantity: str | None = None
    plannedUnit: str | None = Field(default=None, max_length=32)
    enteredQuantity: str | float | None = None
    enteredUnit: str | None = Field(default=None, max_length=32)
    packageConversion: InventoryIntakePackageConversionDraftModel | None = None
    actualQuantity: str | None = None
    actualUnit: str | None = Field(default=None, max_length=32)
    inventoryStatus: Literal["fresh", "opened", "frozen", "expiring"] | None = None
    resultingAvailabilityLevel: Literal["present_unknown", "low", "sufficient"] | None = None
    expiryDate: str | None = Field(default=None, json_schema_extra={"format": "date"})
    storageLocation: str | None = Field(default=None, max_length=120)
    notes: str = Field(default="", max_length=500)
    before: dict[str, Any] = Field(default_factory=dict)
    impact: dict[str, Any] = Field(default_factory=dict)


class InventoryIntakeIgnoredItemDraftModel(DraftContractModel):
    sourceLineId: str = Field(min_length=1, max_length=64)
    sourceText: str = Field(min_length=1, max_length=255)
    displayName: str = Field(min_length=1, max_length=120)
    reasonCode: str = Field(min_length=1, max_length=64)
    reason: str = Field(min_length=1, max_length=255)


class InventoryIntakeDraftModel(DraftContractModel):
    draftType: Literal["inventory_intake"]
    schemaVersion: Literal["inventory_intake.v1"]
    clientRequestId: str | None = Field(default=None, max_length=120)
    sourceType: Literal[
        "manual_text",
        "receipt_image",
        "receipt_text",
        "inventory_photo",
        "gift",
        "reconciliation",
        "initial_inventory",
        "historical_entry",
    ]
    sourceReference: dict[str, Any] | None = None
    intakeDate: str = Field(json_schema_extra={"format": "date"})
    intakeDateSource: Literal["user_explicit", "receipt", "family_today", "historical"]
    items: list[InventoryIntakeItemDraftModel] = Field(min_length=0, max_length=30)
    ignoredItems: list[InventoryIntakeIgnoredItemDraftModel] = Field(min_length=0, max_length=30)
    summary: dict[str, Any] = Field(default_factory=dict)


class InventoryBatchOptionDraftModel(DraftContractModel):
    id: str
    label: str
    remainingQuantity: float = Field(ge=0)
    unit: str
    expiryDate: str | None = None
    rowVersion: int = Field(
        default=1,
        ge=1,
        description="后端归一化候选批次时固化的并发版本。",
    )


class InventoryOperationItemDraftModel(DraftContractModel):
    action: Literal["consume", "dispose"]
    targetType: Literal["ingredient", "food"] = "ingredient"
    ingredientId: str | None = Field(default=None, min_length=1, max_length=64)
    ingredientName: str | None = Field(default=None, max_length=120)
    foodId: str | None = Field(default=None, min_length=1, max_length=64)
    foodName: str | None = Field(default=None, max_length=120)
    quantityTrackingMode: QuantityTrackingModeLiteral = Field(
        default="track_quantity",
        description="后端归一化草稿时固化的数量记录方式；模型不需要自行填写。",
    )
    expectedIngredientRowVersion: int | None = Field(
        default=None,
        ge=1,
        description="后端归一化草稿时固化的食材库存集合版本；模型不需要自行填写。",
    )
    expectedFoodRowVersion: int | None = Field(
        default=None,
        ge=1,
        description="后端归一化草稿时固化的成品食物库存集合版本；模型不需要自行填写。",
    )
    stateId: str | None = Field(
        default=None,
        max_length=64,
        description="后端归一化 presence-only 草稿时固化的库存状态 ID。",
    )
    expectedStateRowVersion: int | None = Field(
        default=None,
        ge=1,
        description="后端归一化 presence-only 草稿时固化的库存状态版本。",
    )
    inventoryItemId: str | None = Field(
        default=None,
        max_length=64,
        description=(
            "库存批次 ID。consume 操作可省略，后端会按到期日、采购日和创建时间扣减可用批次，"
            "并在草稿中展示 batchOptions；dispose 操作必须提供真实批次 ID。"
        ),
    )
    expectedInventoryItemRowVersion: int | None = Field(
        default=None,
        ge=1,
        description="后端归一化显式批次草稿时固化的库存批次版本。",
    )
    quantity: float | None = Field(default=None, gt=0)
    disposeAll: bool = False
    unit: str = Field(default="", min_length=1, max_length=32)
    reason: str = Field(default="", max_length=255)
    image: dict[str, Any] | None = None
    remainingQuantity: float | None = Field(default=None, ge=0)
    batchOptions: list[InventoryBatchOptionDraftModel] = Field(
        default_factory=list,
        description="后端归一化草稿时补充的可用批次候选，供用户审批时核对；模型不需要自行编造。",
    )


class InventoryOperationInputItemDraftModel(DraftContractModel):
    action: Literal["consume", "dispose"]
    targetType: Literal["ingredient", "food"] = "ingredient"
    ingredientId: str | None = Field(default=None, min_length=1, max_length=64)
    ingredientName: str | None = Field(default=None, max_length=120)
    foodId: str | None = Field(default=None, min_length=1, max_length=64)
    foodName: str | None = Field(default=None, max_length=120)
    quantityTrackingMode: QuantityTrackingModeLiteral = "track_quantity"
    expectedIngredientRowVersion: int | None = Field(default=None, ge=1)
    expectedFoodRowVersion: int | None = Field(default=None, ge=1)
    stateId: str | None = Field(default=None, max_length=64)
    expectedStateRowVersion: int | None = Field(default=None, ge=1)
    inventoryItemId: str | None = Field(default=None, max_length=64)
    expectedInventoryItemRowVersion: int | None = Field(default=None, ge=1)
    quantity: float | None = Field(default=None, gt=0)
    disposeAll: bool = False
    unit: str = Field(default="", min_length=1, max_length=32)
    reason: str = Field(default="", max_length=255)
    image: dict[str, Any] | None = None
    remainingQuantity: float | None = Field(default=None, ge=0)
    batchOptions: list[Any] = Field(default_factory=list)


class InventoryOperationDraftModel(DraftContractModel):
    draftType: Literal["inventory_operation"]
    schemaVersion: Literal["inventory_operation.v1"]
    source: dict[str, Any] = Field(default_factory=dict)
    operations: list[InventoryOperationItemDraftModel] = Field(min_length=1, max_length=50)


class InventoryOperationInputDraftModel(DraftContractModel):
    draftType: Literal["inventory_operation"]
    schemaVersion: Literal["inventory_operation.v1"]
    source: dict[str, Any] = Field(default_factory=dict)
    operations: list[InventoryOperationInputItemDraftModel] = Field(min_length=1, max_length=50)
