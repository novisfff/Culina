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
    unit: str = Field(min_length=1, max_length=32, description="副单位名称（不可与主单位相同或重复，如 盒、斤、袋）。")
    ratio_to_default: float = Field(gt=0, description="1 个副单位等于多少个主单位（必须大于 0）。")


class FoodUnitConversionDraftModel(DraftContractModel):
    unit: str = Field(min_length=1, max_length=20, description="副单位名称（不可与默认单位相同或重复）。")
    ratio_to_default: float = Field(gt=0, description="1 个副单位等于多少个默认单位（必须大于 0）。")


class PresenceTransitionResolutionDraftModel(DraftContractModel):
    """Typed transition resolution when switching track_quantity -> not_track_quantity."""

    availability_level: Literal["present_unknown", "low", "sufficient", "absent"] = Field(
        description="切换后的库存余量状态：sufficient（充足）、low（少量）、present_unknown（有但未知）、absent（没有了）。",
    )
    inventory_status: Literal["fresh", "opened", "frozen", "expiring"] = Field(
        description="当前库存状态：fresh（新鲜）、opened（已开封）、frozen（冷冻）、expiring（临期）。",
    )
    purchase_date: str | None = Field(default=None, description="可选：采购日期 YYYY-MM-DD（availability_level=absent 时必须为 null）。")
    expiry_date: str | None = Field(default=None, description="可选：到期日期 YYYY-MM-DD（availability_level=absent 时必须为 null）。")
    storage_location: str | None = Field(default=None, max_length=120, description="存放位置（有库存时必填；absent 时必须为 null）。")
    notes: str = Field(default="", max_length=500, description="可选：状态切换说明。")
    mark_inventory_confirmed: bool = Field(default=False, description="可选：是否同时标记库存已核实确认。")


class ExactTransitionResolutionDraftModel(DraftContractModel):
    """Typed transition resolution when switching not_track_quantity -> track_quantity."""

    confirm_absent: bool = Field(
        description="是否确认当前家中无库存：true 表示无库存（不建初始批次）；false 表示有库存（需填 quantity/unit/inventory_status/storage_location）。",
    )
    quantity: float | None = Field(default=None, gt=0, description="confirm_absent=false 时必填的当前精确数量（大于 0）。")
    unit: str | None = Field(default=None, max_length=32, description="confirm_absent=false 时必填的计量单位。")
    inventory_status: Literal["fresh", "opened", "frozen", "expiring"] | None = Field(
        default=None,
        description="confirm_absent=false 时必填的初始批次状态：fresh/opened/frozen/expiring。",
    )
    purchase_date: str | None = Field(
        default=None,
        description="初始批次采购日期 YYYY-MM-DD（confirm_absent=false 时必填；confirm_absent=true 时必须为 null）。",
    )
    expiry_date: str | None = Field(default=None, description="可选：初始批次到期日期 YYYY-MM-DD。")
    storage_location: str | None = Field(default=None, max_length=120, description="confirm_absent=false 时必填的存放位置。")
    notes: str = Field(default="", max_length=500, description="可选：切换说明。")


class IngredientProfileCreatePayloadDraftModel(DraftContractModel):
    name: str = Field(min_length=1, max_length=120, description="食材名称（必填，家庭内不可重名）。")
    category: str = Field(min_length=1, max_length=120, description="食材分类（必填，如蔬菜、肉类、调味品、蛋奶）。")
    default_unit: str = Field(min_length=1, max_length=32, description="默认主单位（必填，如个、克、盒、瓶）。")
    quantity_tracking_mode: QuantityTrackingModeLiteral = Field(
        default="track_quantity",
        description="数量记录方式：track_quantity（精确计量，默认）或 not_track_quantity（仅记有/少/无，适合油盐调料）。",
    )
    unit_conversions: list[IngredientUnitConversionDraftModel] = Field(
        default_factory=list,
        max_length=20,
        description="可选：副单位换算规则列表。",
    )
    default_storage: str = Field(min_length=1, max_length=120, description="默认存放位置（必填，如冷藏、冷冻、常温）。")
    default_expiry_mode: Literal["days", "manual_date", "none"] = Field(
        description="默认保质期模式（必填）：days（按天数自动推算，须配 default_expiry_days）、manual_date（入库手动填日期）、none（无固定保质期）。",
    )
    default_expiry_days: int | None = Field(
        default=None,
        ge=1,
        le=3650,
        description="默认保质期天数（1~3650；default_expiry_mode=days 时必填，其余模式传 null）。",
    )
    default_low_stock_threshold: float | None = Field(
        default=None,
        gt=0,
        description="可选：默认低库存提醒阈值（大于 0；仅 track_quantity 有效）。",
    )
    notes: str = Field(default="", max_length=5000, description="可选：食材档案备注。")
    media_ids: list[str] = Field(default_factory=list, max_length=20, description="可选：绑定的当前消息图片 mediaId 列表。")


class IngredientProfileInputPayloadDraftModel(DraftContractModel):
    """Model-facing lean payload for `ingredient_profile.create_draft`."""

    name: str | None = Field(default=None, min_length=1, max_length=120, description="食材名称（create/update 必填）。")
    category: str | None = Field(default=None, min_length=1, max_length=120, description="食材分类（create/update 必填）。")
    default_unit: str | None = Field(default=None, min_length=1, max_length=32, description="默认主单位（create/update 必填）。")
    quantity_tracking_mode: QuantityTrackingModeLiteral | None = Field(
        default=None,
        description="数量记录方式：track_quantity（精确计量）或 not_track_quantity（状态型）。",
    )
    unit_conversions: list[IngredientUnitConversionDraftModel] | None = Field(
        default=None,
        max_length=20,
        description="可选：副单位换算列表。",
    )
    default_storage: str | None = Field(default=None, min_length=1, max_length=120, description="默认存放位置（create/update 必填）。")
    default_expiry_mode: Literal["days", "manual_date", "none"] | None = Field(
        default=None,
        description="默认保质期模式（create/update 必填）：days / manual_date / none。",
    )
    default_expiry_days: int | None = Field(default=None, ge=1, le=3650, description="默认保质期天数（default_expiry_mode=days 时必填）。")
    default_low_stock_threshold: float | None = Field(default=None, gt=0, description="可选：默认低库存提醒阈值。")
    notes: str | None = Field(default=None, max_length=5000, description="可选：食材备注。")
    media_ids: list[str] | None = Field(
        default=None,
        max_length=20,
        description="可选：绑定图片 mediaId 列表（update 省略或传 null 则保留原有图片）。",
    )
    target_mode: QuantityTrackingModeLiteral | None = Field(
        default=None,
        description="仅 action=transition_tracking_mode 时必填：目标记录方式（track_quantity 或 not_track_quantity）。",
    )
    presence_resolution: PresenceTransitionResolutionDraftModel | None = Field(
        default=None,
        description="仅 transition_tracking_mode 且 target_mode=not_track_quantity 时必填：切换后的状态结算方案。",
    )
    exact_resolution: ExactTransitionResolutionDraftModel | None = Field(
        default=None,
        description="仅 transition_tracking_mode 且 target_mode=track_quantity 时必填：切换后的精确库存结算方案。",
    )


class IngredientProfileBatchOperationInputDraftModel(DraftContractModel):
    operationId: str | None = Field(default=None, min_length=1, max_length=64, description="可选：批量操作项唯一标识。")
    action: Literal["create"] = Field(description="批量操作类型，固定为 create。")
    payload: IngredientProfileCreatePayloadDraftModel = Field(
        description="单条新增食材字段（name/category/default_unit/default_storage/default_expiry_mode 必填）。",
    )


class IngredientProfileInputDraftModel(DraftContractModel):
    """Model-facing lean input schema for `ingredient_profile.create_draft`."""

    draftType: Literal["ingredient_profile"] = Field(
        default="ingredient_profile",
        description="可选：草稿类型，固定为 ingredient_profile（可省略，服务端自动补齐）。",
    )
    schemaVersion: Literal["ingredient_profile.v1", "ingredient_profile_operation.v1"] = Field(
        default="ingredient_profile_operation.v1",
        description="可选：草稿版本（单条新建 ingredient_profile.v1，更新/切换/批量为 ingredient_profile_operation.v1；可省略由服务端推导）。",
    )
    action: Literal["create", "update", "transition_tracking_mode"] = Field(
        default="create",
        description="单条操作类型：create 新建食材；update 修改档案/单位换算；transition_tracking_mode 切换计量方式（批量新增 2~5 项改填 operations）。",
    )
    targetId: str | None = Field(
        default=None,
        description="目标食材 ID（update / transition_tracking_mode 必填，来自 ingredient.search/ingredient.read_by_id）。",
    )
    expectedRowVersion: int | None = Field(
        default=None,
        ge=1,
        description="并发版本号（update / transition_tracking_mode 必填，来自 ingredient.read_by_id 的 rowVersion）。",
    )
    payload: IngredientProfileInputPayloadDraftModel | None = Field(
        default=None,
        description="单条操作载荷：create/update 填档案字段；transition_tracking_mode 填 target_mode 及对应 resolution。",
    )
    operations: list[IngredientProfileBatchOperationInputDraftModel] | None = Field(
        default=None,
        min_length=2,
        max_length=5,
        description="批量新增食材列表（仅一次性新建 2~5 个食材时使用，与单条 action/payload 二选一）。",
    )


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
    name: str = Field(default="", min_length=1, max_length=80, description="食物名称（create/update 必填）。")
    type: FoodTypeLiteral = Field(
        default="selfMade",
        description="食物类型：selfMade（自制菜）、takeout（外卖）、diningOut（外食）、readyMade（成品熟食）、instant（速食）、packaged（包装食品）。",
    )
    category: str = Field(default="", min_length=1, max_length=80, description="食物分类（create/update 必填，如家常菜、饮品、主食、零食）。")
    flavor_tags: list[FoodTagStr] = Field(default_factory=list, max_length=20, description="可选：口味标签数组（如清淡、微辣）。")
    scene_tags: list[FoodTagStr] = Field(default_factory=list, max_length=20, description="可选：场景标签数组（如快手、带饭）。")
    suitable_meal_types: list[MealTypeLiteral] = Field(
        default_factory=list,
        max_length=4,
        description="可选：适合餐别列表（breakfast/lunch/dinner/snack）。",
    )
    source_name: str = Field(default="", max_length=80, description="可选：品牌或餐厅名称（外卖/外食/包装食品常用）。")
    purchase_source: str = Field(default="", max_length=80, description="可选：常购渠道（如盒马、山姆）。")
    scene: str = Field(default="", max_length=255, description="可选：适用场景说明。")
    notes: str = Field(default="", max_length=1000, description="可选：食物备注。")
    routine_note: str = Field(default="", max_length=1000, description="可选：常规做法或食用习惯说明。")
    price: float | None = Field(default=None, ge=0, description="可选：参考单价（非负）。")
    rating: int | None = Field(default=None, ge=1, le=5, description="可选：1~5 星评分。")
    repurchase: bool | None = Field(default=None, description="可选：是否愿意回购。")
    default_unit: str = Field(default="", max_length=20, description="可选：成品/速食/包装食品默认库存单位（如盒、袋、瓶）。")
    default_storage: Literal["冷藏", "冷冻", "常温", ""] = Field(
        default="",
        description="可选：默认存放位置（冷藏/冷冻/常温，无则空串）。",
    )
    linked_ingredient_id: str | None = Field(default=None, description="可选：关联的基础食材 ID。")
    default_low_stock_threshold: float | None = Field(default=None, gt=0, description="可选：成品默认低库存提醒阈值（大于 0）。")
    unit_conversions: list[FoodUnitConversionDraftModel] = Field(default_factory=list, max_length=20, description="可选：成品副单位换算规则。")
    favorite: bool = Field(default=False, description="是否收藏（set_favorite 操作的核心字段）。")
    recipe_id: str | None = Field(default=None, description="可选：关联菜谱 ID（仅 selfMade 菜谱同步食物使用）。")
    media_ids: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="可选：绑定当前消息图片 mediaId 列表（update 省略或传 null 则保留原图）。",
    )


class FoodProfileInputPayloadDraftModel(DraftContractModel):
    """Model-facing optional-fields payload for food_profile create/update/set_favorite."""

    name: str | None = Field(default=None, min_length=1, max_length=80, description="食物名称（create/update 必填）。")
    type: FoodTypeLiteral | None = Field(
        default=None,
        description="食物类型：selfMade/takeout/diningOut/readyMade/instant/packaged（create/update 必填）。",
    )
    category: str | None = Field(default=None, min_length=1, max_length=80, description="食物分类（create/update 必填）。")
    flavor_tags: list[FoodTagStr] | None = Field(default=None, max_length=20, description="可选：口味标签数组。")
    scene_tags: list[FoodTagStr] | None = Field(default=None, max_length=20, description="可选：场景标签数组。")
    suitable_meal_types: list[MealTypeLiteral] | None = Field(default=None, max_length=4, description="可选：适合餐别（breakfast/lunch/dinner/snack）。")
    source_name: str | None = Field(default=None, max_length=80, description="可选：品牌或餐厅名。")
    purchase_source: str | None = Field(default=None, max_length=80, description="可选：常购渠道。")
    scene: str | None = Field(default=None, max_length=255, description="可选：适用场景说明。")
    notes: str | None = Field(default=None, max_length=1000, description="可选：食物备注。")
    routine_note: str | None = Field(default=None, max_length=1000, description="可选：日常食用习惯说明。")
    price: float | None = Field(default=None, ge=0, description="可选：参考价格。")
    rating: int | None = Field(default=None, ge=1, le=5, description="可选：1~5 星评分。")
    repurchase: bool | None = Field(default=None, description="可选：是否愿意回购。")
    default_unit: str | None = Field(default=None, max_length=20, description="可选：成品默认单位。")
    default_storage: Literal["冷藏", "冷冻", "常温", ""] | None = Field(default=None, description="可选：默认存放位置（冷藏/冷冻/常温）。")
    linked_ingredient_id: str | None = Field(default=None, description="可选：关联食材 ID。")
    default_low_stock_threshold: float | None = Field(default=None, gt=0, description="可选：成品低库存提醒阈值。")
    unit_conversions: list[FoodUnitConversionDraftModel] | None = Field(default=None, max_length=20, description="可选：成品副单位换算。")
    favorite: bool | None = Field(default=None, description="是否收藏（action=set_favorite 时必填 true/false）。")
    recipe_id: str | None = Field(default=None, description="可选：关联菜谱 ID。")
    media_ids: list[str] | None = Field(default=None, max_length=20, description="可选：绑定图片 mediaId 列表（update 省略或传 null 则保留原图）。")


class FoodProfileInputDraftModel(FoodProfileInputPayloadDraftModel):
    """Model-facing lean input schema for `food_profile.create_draft`."""

    draftType: Literal["food_profile"] = Field(
        default="food_profile",
        description="可选：草稿类型，固定为 food_profile（可省略，服务端自动补齐）。",
    )
    schemaVersion: Literal["food_profile.v1", "food_profile_operation.v1"] = Field(
        default="food_profile.v1",
        description="可选：草稿版本（新建 food_profile.v1，更新/收藏 food_profile_operation.v1；可省略由服务端推导）。",
    )
    action: Literal["create", "update", "set_favorite"] = Field(
        default="create",
        description="操作类型：create 新建食物资料；update 修改资料；set_favorite 收藏或取消收藏。",
    )
    targetId: str | None = Field(
        default=None,
        description="目标食物 ID（update/set_favorite 必填，来自 food.search/food.read_by_id/catalog.resolve(kind=food)）。",
    )
    expectedRowVersion: int | None = Field(
        default=None,
        ge=1,
        description="并发版本号（update 必填，set_favorite 建议传 food.read_by_id 的 rowVersion）。",
    )
    payload: FoodProfileInputPayloadDraftModel | None = Field(
        default=None,
        description="操作载荷：create/update 填食物字段（name/type/category 等，create 也可平铺顶层）；set_favorite 只填 {favorite: true/false}。",
    )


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
