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
    ingredient_id: str = Field(
        min_length=1,
        description="真实食材 ID（来自 catalog.resolve(kind=ingredient)/ingredient.search，或组合变更篮 `$ref:<key>`）。",
    )
    ingredient_name: str = Field(description="食材名称（与家庭食材档案一致）。")
    quantity: float | None = Field(
        default=None,
        gt=0,
        description="用量数值（track_quantity 食材必填大于 0；not_track_quantity 可传 null）。",
    )
    unit: str | None = Field(
        default=None,
        description="用量单位（需为食材主单位或已配置换算单位；not_track_quantity 可传 null 或空串）。",
    )
    note: str = Field(default="", description="可选配料处理备注（如切滚刀块、适量）。")


class RecipeStepDraftModel(DraftContractModel):
    title: str = Field(default="", description="可选步骤小标题（如备料、翻炒）。")
    text: str = Field(min_length=1, description="步骤正文说明（必填）。")
    icon: Literal["pan", "tomato", "bowl", "timer", "tip", "plate"] = Field(
        default="pan",
        description="步骤图标：pan（炒/煎）、tomato（备料）、bowl（调味/拌）、timer（焖煮/计时）、tip（技巧）、plate（装盘），默认 pan。",
    )
    summary: str = Field(default="", description="可选步骤一句话摘要。")
    estimated_minutes: int | None = Field(
        default=None,
        ge=1,
        le=60,
        description="可选预计耗时分钟数（1~60）。",
    )
    tip: str = Field(default="", description="可选火候或操作小贴士。")
    key_points: list[str] = Field(
        default_factory=list,
        max_length=3,
        description="可选关键要点列表（最多 3 条）。",
    )


class RecipeBaseDraftModel(DraftContractModel):
    title: str = Field(description="菜谱标题。")
    servings: int = Field(ge=1, le=12, description="默认人份数（1~12）。")
    prep_minutes: int = Field(ge=5, le=240, description="预计总制作时间（5~240 分钟）。")
    difficulty: Literal["easy", "medium", "hard"] = Field(
        description="制作难度：easy（简单）、medium（中等）、hard（较难）。",
    )
    ingredient_items: list[RecipeIngredientItemDraftModel] = Field(
        min_length=1,
        max_length=12,
        description="配料清单（1~12 项，每项须绑定真实 ingredient_id）。",
    )
    steps: list[RecipeStepDraftModel] = Field(
        min_length=3,
        max_length=8,
        description="烹饪步骤列表（3~8 步，每步仅 text 必填）。",
    )
    tips: str = Field(description="可选整体烹饪小贴士。")
    scene_tags: list[SceneTagStr] = Field(
        max_length=6,
        description="可选场景标签数组（单个标签不含逗号/顿号/斜杠，最多 6 个）。",
    )


class RecipeCreateDraftModel(RecipeBaseDraftModel):
    tips: str = Field(default="", description="可选整体烹饪小贴士。")
    scene_tags: list[SceneTagStr] = Field(default_factory=list, max_length=6, description="可选场景标签数组。")
    media_ids: list[str] = Field(default_factory=list, max_length=20, description="可选绑定的当前消息图片 mediaId 列表。")
    draftType: Literal["recipe"] = "recipe"
    schemaVersion: Literal["recipe.v1", "recipe_operation.v1"] = "recipe.v1"


class RecipeOperationInputPayloadDraftModel(DraftContractModel):
    title: str | None = Field(default=None, description="菜谱标题（create/update 必填）。")
    servings: int | None = Field(default=None, ge=1, le=12, description="默认人份数（1~12，create/update 必填）。")
    prep_minutes: int | None = Field(default=None, ge=5, le=240, description="预计耗时分钟数（5~240，create/update 必填）。")
    difficulty: Literal["easy", "medium", "hard"] | None = Field(
        default=None,
        description="制作难度：easy（简单）、medium（中等）、hard（较难）。",
    )
    ingredient_items: list[RecipeIngredientItemDraftModel] | None = Field(
        default=None,
        min_length=1,
        max_length=12,
        description="完整配料清单（1~12 项，每项须绑定真实 ingredient_id）。",
    )
    steps: list[RecipeStepDraftModel] | None = Field(
        default=None,
        min_length=3,
        max_length=8,
        description="完整步骤列表（3~8 步，每步仅 text 必填）。",
    )
    tips: str | None = Field(default=None, description="可选整体烹饪小贴士。")
    scene_tags: list[SceneTagStr] | None = Field(default=None, max_length=6, description="可选场景标签数组。")
    media_ids: list[str] | None = Field(default=None, max_length=20, description="可选绑定的图片 mediaId 列表（update 省略则保留原图）。")
    reason: str | None = Field(default=None, max_length=255, description="仅 action=delete 时可选填写删除原因。")


class RecipeInputDraftModel(DraftContractModel):
    """Model-facing lean input schema for `recipe.create_draft`."""

    draftType: Literal["recipe"] = Field(
        default="recipe",
        description="可选：草稿类型，固定为 recipe（可省略，服务端自动补齐）。",
    )
    schemaVersion: Literal["recipe.v1", "recipe_operation.v1"] = Field(
        default="recipe.v1",
        description="可选：草稿版本（新建 recipe.v1，更新/删除 recipe_operation.v1；可省略由服务端推导）。",
    )
    action: Literal["create", "update", "delete"] = Field(
        default="create",
        description="操作类型：create 新建菜谱；update 修改已有菜谱；delete 删除已有菜谱。",
    )
    targetId: str | None = Field(
        default=None,
        description="目标菜谱 ID（action=update/delete 必填，来自 recipe.search/recipe.read_by_id）。",
    )
    expectedRowVersion: int | None = Field(
        default=None,
        ge=1,
        description="并发版本号（action=update/delete 必填，来自 recipe.read_by_id 的 rowVersion）。",
    )
    payload: RecipeOperationInputPayloadDraftModel | None = Field(
        default=None,
        description="操作载荷：create/update 填菜谱字段（title/servings/prep_minutes/difficulty/ingredient_items/steps）；delete 可填 reason。",
    )
    title: str | None = Field(default=None, description="平铺新建快捷字段：菜谱标题（与 payload 二选一）。")
    servings: int | None = Field(default=None, ge=1, le=12, description="平铺新建快捷字段：默认人份数（1~12）。")
    prep_minutes: int | None = Field(default=None, ge=5, le=240, description="平铺新建快捷字段：预计总耗时分钟数（5~240）。")
    difficulty: Literal["easy", "medium", "hard"] | None = Field(
        default=None,
        description="平铺新建快捷字段：制作难度（easy/medium/hard）。",
    )
    ingredient_items: list[RecipeIngredientItemDraftModel] | None = Field(
        default=None,
        min_length=1,
        max_length=12,
        description="平铺新建快捷字段：配料清单（1~12 项）。",
    )
    steps: list[RecipeStepDraftModel] | None = Field(
        default=None,
        min_length=3,
        max_length=8,
        description="平铺新建快捷字段：步骤列表（3~8 步）。",
    )
    tips: str | None = Field(default=None, description="平铺新建快捷字段：整体烹饪小贴士。")
    scene_tags: list[SceneTagStr] | None = Field(default=None, max_length=6, description="平铺新建快捷字段：场景标签数组。")
    media_ids: list[str] | None = Field(default=None, max_length=20, description="平铺新建快捷字段：绑定图片 mediaId 列表。")


# Unified create / operation-envelope recipe draft model (output / approval SSOT).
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


class RecipeCookInputDraftModel(DraftContractModel):
    """Model-facing lean strict-compatible input schema for `recipe.create_cook_draft`."""

    draftType: Literal["recipe_cook"] = Field(
        default="recipe_cook",
        description="可选：草稿类型，固定为 recipe_cook（可省略，服务端自动补齐）。",
    )
    schemaVersion: Literal["recipe_cook_operation.v2"] = Field(
        default="recipe_cook_operation.v2",
        description="可选：草稿版本，固定为 recipe_cook_operation.v2（可省略，服务端自动补齐）。",
    )
    recipeId: str = Field(
        min_length=1,
        description="要执行的真实菜谱 ID（来自 recipe.search/recipe.read_by_id/recipe.preview_cook）。",
    )
    expectedRowVersion: int | None = Field(
        default=None,
        ge=1,
        description="可选：菜谱并发版本号（来自 recipe.preview_cook 的 recipe.rowVersion）。",
    )
    servings: float | None = Field(default=None, gt=0, description="可选：本次实际制作份数（大于 0，不传按菜谱默认份数）。")
    date: str | None = Field(default=None, min_length=10, max_length=10, description="可选：做菜日期 YYYY-MM-DD（不传默认家庭今天）。")
    mealType: MealTypeLiteral | None = Field(
        default=None,
        description="可选：对应餐别：breakfast（早餐）、lunch（午餐）、dinner（晚餐，默认）、snack（加餐/夜宵）。",
    )
    participantUserIds: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="可选：用餐家庭成员 userId 列表。",
    )
    notes: str = Field(default="", max_length=1000, description="可选：本次餐食记录备注。")
    planItemId: str | None = Field(
        default=None,
        description="可选：若按已有餐食计划做菜，填对应计划项 ID（执行后自动关联计划）。",
    )
    expectedPlanItemRowVersion: int | None = Field(
        default=None,
        ge=1,
        description="可选：关联计划项的并发版本号（来自 meal_plan.read_existing/recipe.preview_cook）。",
    )
    resultNote: str = Field(default="", max_length=2000, description="可选：成品效果评价。")
    adjustments: str = Field(default="", max_length=2000, description="可选：本次实际做法或用料调整说明。")
    rating: int | None = Field(default=None, ge=1, le=5, description="可选：1~5 星整数评分。")
    operationId: str | None = Field(default=None, min_length=1, max_length=64, description="可选：幂等操作标识。")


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
    recipe_ingredient_id: str | None = None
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
