"""Pydantic v2 Draft SSOT models for inventory domains (`inventory_intake`, `inventory_operation`).

AST boundary: MUST NEVER import `app.ai.*`.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from app.services.ai_contracts.drafts.base import DraftContractModel
from app.services.ai_contracts.drafts.planning import QuantityTrackingModeLiteral


class InventoryIntakeSourceReferenceDraftModel(DraftContractModel):
    """Closed structured source reference for inventory intake drafts & continuations."""

    mediaId: str | None = Field(default=None, max_length=64, description="可选：来源小票或冰箱照片的 mediaId。")
    messageId: str | None = Field(default=None, max_length=64, description="可选：来源消息 ID。")
    cardId: str | None = Field(default=None, max_length=64, description="可选：来源卡片 ID。")
    attachmentId: str | None = Field(default=None, max_length=64, description="可选：来源附件 ID。")
    sourceLabel: str | None = Field(default=None, max_length=120, description="可选：来源简短标注（如盒马小票、朋友赠送）。")
    note: str | None = Field(default=None, max_length=255, description="可选：来源补充说明。")


class InventoryIntakePackageConversionDraftModel(DraftContractModel):
    ratio: str | float | None = Field(default=None, description="单位换算倍率（1 个录入单位折合多少目标单位）。")
    sourceQuantity: str | float | None = Field(default=None, description="可选：来源包装数量（保留原始精确分子/分母供确认阶段重算）。")
    targetQuantity: str | float | None = Field(default=None, description="可选：对应目标库存数量（保留原始精确分子/分母供确认阶段重算）。")
    targetUnit: str | None = Field(default=None, max_length=32, description="换算后的目标库存单位。")
    evidence: str | None = Field(default=None, max_length=255, description="换算依据（如小票标注或 user_confirmed_once）。")


class InventoryIntakePackageConversionInputDraftModel(DraftContractModel):
    ratio: str | float | None = Field(
        default=None,
        description="单次包装换算倍率（与 sourceQuantity/targetQuantity 二选一；填写后按 enteredQuantity * ratio 折算）。",
    )
    sourceQuantity: str | float | None = Field(
        default=None,
        description="可选：来源包装数量（与 targetQuantity 配合，自动折算为 ratio = targetQuantity / sourceQuantity）。",
    )
    sourceUnit: str | None = Field(default=None, max_length=32, description="可选：来源包装单位（如袋、箱）。")
    targetQuantity: str | float | None = Field(
        default=None,
        description="可选：对应目标库存数量（与 sourceQuantity 配合自动计算倍率）。",
    )
    targetUnit: str | None = Field(default=None, max_length=32, description="换算后的目标库存单位（如个、克、ml）。")
    evidence: str | None = Field(default=None, max_length=255, description="换算依据（如小票净含量标注或 user_confirmed_once）。")


class InventoryIntakeItemInputDraftModel(DraftContractModel):
    """Model-facing lean input row for `inventory.create_intake_draft`."""

    lineId: str = Field(min_length=1, max_length=64, description="草稿内唯一行标识（如 line-1）。")
    sourceLineId: str = Field(min_length=1, max_length=64, description="对应原始小票/照片/文本条目行 ID。")
    sourceText: str = Field(min_length=1, max_length=255, description="原始文本摘录（供用户核对来源）。")
    sourceKind: Literal["shopping_item", "direct"] = Field(
        description="来源类型：shopping_item（关联待买清单项）或 direct（直接入库，不关联购物清单）。",
    )
    action: Literal["stock_and_fulfill", "fulfill_without_stock", "stock_only", "skip"] = Field(
        description=(
            "行执行动作：shopping_item 可选 stock_and_fulfill（入库并完成待买）/fulfill_without_stock（仅标记已买不入库）/skip；"
            "direct 可选 stock_only（直接入库）/skip。"
        ),
    )
    shoppingItemId: str | None = Field(
        default=None,
        max_length=64,
        description="关联待买购物项 ID（sourceKind=shopping_item 时必填，来自 shopping.read）。",
    )
    title: str | None = Field(default=None, max_length=120, description="可选展示名称（不传时服务端按目标实体填充）。")
    targetKind: Literal["exact_ingredient", "presence_ingredient", "food", "none"] = Field(
        description=(
            "目标类型：exact_ingredient（计量食材）、presence_ingredient（非计量/状态食材）、"
            "food（可入库成品/速食/包装食物）、none（仅 fulfill_without_stock 或 skip 时使用）。"
        ),
    )
    targetId: str | None = Field(
        default=None,
        max_length=64,
        description="目标实体 ID（Ingredient.id 或 Food.id，来自 catalog.resolve exact 命中或 `$ref:<key>`；targetKind=none 时为 null）。",
    )
    enteredQuantity: str | float | None = Field(
        default=None,
        description="本次实际入库数量（exact_ingredient 和 food 执行入库时必填大于 0；presence_ingredient 传 null）。",
    )
    enteredUnit: str | None = Field(
        default=None,
        max_length=32,
        description="本次录入单位（exact_ingredient/food 必填；与默认单位不同且无档案换算时配 packageConversion）。",
    )
    packageConversion: InventoryIntakePackageConversionInputDraftModel | None = Field(
        default=None,
        description="可选：小票或用户确认的单次包装换算（把 enteredUnit 折算为库存目标单位）。",
    )
    inventoryStatus: Literal["fresh", "opened", "frozen", "expiring"] | None = Field(
        default=None,
        description="可选：入库批次状态：fresh（新鲜，默认）、opened（已开封）、frozen（冷冻）、expiring（临期）；food 传 null。",
    )
    resultingAvailabilityLevel: Literal["present_unknown", "low", "sufficient"] | None = Field(
        default=None,
        description="仅 targetKind=presence_ingredient 时使用：入库后余量状态 sufficient（充足，默认）/low（少量）/present_unknown（有但未知）。",
    )
    expiryDate: str | None = Field(
        default=None,
        json_schema_extra={"format": "date"},
        description="可选：保质期到期日 YYYY-MM-DD（不传则按食材默认保质期推导）。",
    )
    storageLocation: str | None = Field(
        default=None,
        max_length=120,
        description="可选：存放位置（如冷藏、冷冻、常温；不传则按实体默认存放位置填充）。",
    )
    notes: str = Field(default="", max_length=500, description="可选：单行备注。")


class InventoryIntakeIgnoredItemDraftModel(DraftContractModel):
    sourceLineId: str = Field(min_length=1, max_length=64, description="对应原始非食品条目行 ID。")
    sourceText: str = Field(min_length=1, max_length=255, description="原始文本摘录。")
    displayName: str = Field(min_length=1, max_length=120, description="忽略条目简短名称（如抽纸、塑料袋）。")
    reasonCode: str = Field(min_length=1, max_length=64, description="忽略原因码（如 non_inventory_item）。")
    reason: str = Field(min_length=1, max_length=255, description="向用户展示的忽略说明。")


class InventoryIntakeInputDraftModel(DraftContractModel):
    """Model-facing lean input schema for `inventory.create_intake_draft`."""

    draftType: Literal["inventory_intake"] = Field(
        default="inventory_intake",
        description="可选：草稿类型，固定为 inventory_intake（可省略，服务端自动补齐）。",
    )
    schemaVersion: Literal["inventory_intake.v1"] = Field(
        default="inventory_intake.v1",
        description="可选：草稿版本，固定为 inventory_intake.v1（可省略，服务端自动补齐）。",
    )
    clientRequestId: str | None = Field(default=None, max_length=120, description="可选：幂等请求标识（可省略由服务端生成）。")
    sourceType: Literal[
        "manual_text",
        "receipt_image",
        "receipt_text",
        "inventory_photo",
        "gift",
        "reconciliation",
        "initial_inventory",
        "historical_entry",
    ] = Field(
        description=(
            "入库来源：manual_text（文本口述）、receipt_image（小票图片）、receipt_text（小票文本）、"
            "inventory_photo（冰箱/食材照片）、gift（他人赠送）、reconciliation（盘点校准）、"
            "initial_inventory（首次建库）、historical_entry（补录历史）。"
        ),
    )
    sourceReference: InventoryIntakeSourceReferenceDraftModel | None = Field(
        default=None,
        description="可选：来源图片/消息/标签的结构化引用。",
    )
    intakeDate: str = Field(
        json_schema_extra={"format": "date"},
        description="入库/采购日期（YYYY-MM-DD，必填）。",
    )
    intakeDateSource: Literal["user_explicit", "receipt", "family_today", "historical"] = Field(
        description="日期来源：user_explicit（用户明确指定）、receipt（小票日期）、family_today（家庭今天）、historical（补录历史）。",
    )
    items: list[InventoryIntakeItemInputDraftModel] = Field(
        default_factory=list,
        max_length=30,
        description="已完全解析的入库/采购履约行列表（与 ignoredItems 合计 1~30 项）。",
    )
    ignoredItems: list[InventoryIntakeIgnoredItemDraftModel] = Field(
        default_factory=list,
        max_length=30,
        description="明确忽略的非食品/非库存条目列表（可省略或传空数组）。",
    )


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
    """Model-facing lean strict-compatible operation row for `inventory.create_operation_draft`."""

    action: Literal["consume", "dispose"] = Field(
        description="操作类型：consume（日常消耗扣减）或 dispose（过期/变质销毁）；入库请改用 inventory.create_intake_draft。",
    )
    targetType: Literal["ingredient", "food"] = Field(
        default="ingredient",
        description="操作对象类型：ingredient（原料食材，默认）或 food（可管库存的成品/速食/包装食品）。",
    )
    ingredientId: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="目标食材 ID（targetType=ingredient 时必填，来自 inventory.read/ingredient.search）。",
    )
    ingredientName: str | None = Field(default=None, max_length=120, description="可选食材名称（供核对展示）。")
    foodId: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="目标成品食物 ID（targetType=food 时必填，来自 inventory.read/food.search）。",
    )
    foodName: str | None = Field(default=None, max_length=120, description="可选成品食物名称（供核对展示）。")
    inventoryItemId: str | None = Field(
        default=None,
        max_length=64,
        description=(
            "库存批次 ID（来自 inventory.read 的 inventoryItemId）。"
            "consume 可省略由后端按到期日优先扣减；dispose 必须提供真实批次 ID。"
        ),
    )
    quantity: float | None = Field(
        default=None,
        gt=0,
        description="操作数量（consume 必填大于 0；dispose 若销毁整批可省略或传 null 并设 disposeAll=true）。",
    )
    disposeAll: bool = Field(
        default=False,
        description="仅 action=dispose 可用：设为 true 表示销毁该批次全部剩余数量。",
    )
    unit: str | None = Field(
        default=None,
        min_length=1,
        max_length=32,
        description="可选单位（省略则使用目标主单位；传入时需为主单位或已配置换算单位）。",
    )
    reason: str = Field(
        default="",
        max_length=255,
        description="操作原因（action=dispose 必填，如已过期/变质；consume 可选）。",
    )


class InventoryOperationDraftModel(DraftContractModel):
    draftType: Literal["inventory_operation"]
    schemaVersion: Literal["inventory_operation.v1"]
    source: dict[str, Any] = Field(default_factory=dict)
    operations: list[InventoryOperationItemDraftModel] = Field(min_length=1, max_length=50)


class InventoryOperationInputDraftModel(DraftContractModel):
    """Model-facing lean strict-compatible input schema for `inventory.create_operation_draft`."""

    draftType: Literal["inventory_operation"] = Field(
        default="inventory_operation",
        description="可选：草稿类型，固定为 inventory_operation（可省略，服务端自动补齐）。",
    )
    schemaVersion: Literal["inventory_operation.v1"] = Field(
        default="inventory_operation.v1",
        description="可选：草稿版本，固定为 inventory_operation.v1（可省略，服务端自动补齐）。",
    )
    operations: list[InventoryOperationInputItemDraftModel] = Field(
        min_length=1,
        max_length=50,
        description="要执行的消耗或销毁操作列表（1~50 项）。",
    )
