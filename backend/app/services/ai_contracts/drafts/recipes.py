"""Pydantic v2 Draft SSOT models for recipe domains (`recipe`, `recipe_cook`).

AST boundary: MUST NEVER import `app.ai.*`.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field, field_validator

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


class RecipeStepIngredientDraftModel(DraftContractModel):
    ingredient_name: str = Field(
        min_length=1,
        max_length=120,
        description="本步用到的食材名称（优先与 ingredient_items 中的 ingredient_name 一致）。",
    )
    quantity: float | None = Field(
        default=None,
        gt=0,
        allow_inf_nan=False,
        description="可选：仅当食材分多步使用时填写本步用量，单次全量使用可省略。",
    )
    unit: str | None = Field(
        default=None,
        max_length=32,
        description="可选：本步局部用量单位，省略时沿用主配料表单位。",
    )
    note: str | None = Field(
        default=None,
        max_length=120,
        description="可选：本步切配或下锅说明（如切丝、先用一半、喷锅底）。",
    )

    @field_validator("ingredient_name", mode="before")
    @classmethod
    def _strip_ingredient_name(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("unit", "note", mode="before")
    @classmethod
    def _strip_optional_text(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("quantity", mode="before")
    @classmethod
    def _reject_bool_quantity(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("quantity must be a positive number")
        return value


class RecipeStepImageDraftModel(DraftContractModel):
    media_id: str = Field(
        min_length=1,
        max_length=64,
        description="真实图片 ID（必须来自本轮 currentAttachments 或 recipe.read_by_id 中已有步骤图，不可编造）。",
    )
    caption: str = Field(
        default="",
        max_length=80,
        description="可选：步骤参考图简短说明（最多 80 字，例如“抓至肉片起胶发黏”）。",
    )

    @field_validator("media_id", mode="before")
    @classmethod
    def _strip_media_id(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("caption", mode="before")
    @classmethod
    def _strip_caption(cls, value: object) -> object:
        if value is None:
            return ""
        if isinstance(value, str):
            return value.strip()
        return value


class RecipeStepDraftModel(DraftContractModel):
    title: str = Field(default="", description="可选步骤小标题（如备料、翻炒）。")
    text: str = Field(
        min_length=1,
        description="步骤正文说明（必填；多动作步骤建议用受限轻 Markdown：`1. ` 分步换行、`**重点**` 标出火候/成色、`> ` 写提示，禁用 HTML、表格、代码块与 `![](...)` 图片）。",
    )
    icon: Literal["pan", "tomato", "bowl", "timer", "tip", "plate"] = Field(
        default="pan",
        description="步骤图标：pan（炒/煎）、tomato（备料）、bowl（调味/拌）、timer（焖煮/计时）、tip（技巧）、plate（装盘），默认 pan。",
    )
    summary: str = Field(default="", description="可选步骤一句话摘要。")
    estimated_minutes: int | None = Field(
        default=None,
        ge=1,
        le=480,
        description="可选预计耗时分钟数（1~480，慢炖/慢蒸/醒发如实填写）。",
    )
    tip: str = Field(default="", description="可选火候或操作小贴士。")
    key_points: list[str] = Field(
        default_factory=list,
        max_length=6,
        description="可选关键要点列表（最多 6 条）。",
    )
    step_ingredients: list[RecipeStepIngredientDraftModel] | None = Field(
        default=None,
        max_length=24,
        description="可选本步用到的食材列表（最多 24 项，引用 ingredient_items 名称；分次下料时可填本步 quantity/unit/note）。",
    )
    step_images: list[RecipeStepImageDraftModel] | None = Field(
        default=None,
        max_length=3,
        description="可选本步参考图列表（最多 3 张，仅在用户明确指定绑定步骤图或更新保留原图时填写；更新时省略则自动保留原步骤图，传空数组 `[]` 表示清空）。",
    )


class RecipeBaseDraftModel(DraftContractModel):
    title: str = Field(description="菜谱标题。")
    servings: int = Field(ge=1, le=20, description="默认人份数（1~20）。")
    prep_minutes: int = Field(ge=1, le=720, description="预计总制作时间（1~720 分钟）。")
    difficulty: Literal["easy", "medium", "hard"] = Field(
        description="制作难度：easy（简单）、medium（中等）、hard（较难）。",
    )
    ingredient_items: list[RecipeIngredientItemDraftModel] = Field(
        min_length=1,
        max_length=40,
        description="完整配料清单（1~40 项，按实际做法如实列出全部主料、辅料和主要调料，不要为压缩行数省略或并入其他食材备注，也不添加原文明确说不用/不放的食材；每项须绑定真实 ingredient_id）。",
    )
    steps: list[RecipeStepDraftModel] = Field(
        min_length=3,
        max_length=24,
        description="完整烹饪步骤列表（3~24 步，按实际工序清晰拆分，不要强行合并关键步骤；每步仅 text 必填）。",
    )
    tips: str = Field(description="可选整体烹饪小贴士。")
    scene_tags: list[SceneTagStr] = Field(
        max_length=8,
        description="可选场景标签数组（单个标签不含逗号/顿号/斜杠，最多 8 个）。",
    )


class RecipeOperationInputPayloadDraftModel(DraftContractModel):
    title: str | None = Field(default=None, description="菜谱标题（create/update 必填）。")
    servings: int | None = Field(default=None, ge=1, le=20, description="默认人份数（1~20，create/update 必填）。")
    prep_minutes: int | None = Field(default=None, ge=1, le=720, description="预计耗时分钟数（1~720，create/update 必填）。")
    difficulty: Literal["easy", "medium", "hard"] | None = Field(
        default=None,
        description="制作难度：easy（简单）、medium（中等）、hard（较难）。",
    )
    ingredient_items: list[RecipeIngredientItemDraftModel] | None = Field(
        default=None,
        min_length=1,
        max_length=40,
        description="完整配料清单（1~40 项，按实际做法如实列出全部主料、辅料和主要调料，不要为压缩行数省略或并入其他食材备注，也不添加原文明确说不用/不放的食材；每项须绑定真实 ingredient_id）。",
    )
    steps: list[RecipeStepDraftModel] | None = Field(
        default=None,
        min_length=3,
        max_length=24,
        description="完整步骤列表（3~24 步，按实际工序清晰拆分，不要强行合并关键步骤；每步仅 text 必填）。",
    )
    tips: str | None = Field(default=None, description="可选整体烹饪小贴士。")
    scene_tags: list[SceneTagStr] | None = Field(default=None, max_length=8, description="可选场景标签数组（最多 8 个）。")
    media_ids: list[str] | None = Field(default=None, max_length=20, description="可选绑定的图片 mediaId 列表（update 省略则保留原图）。")
    reason: str | None = Field(default=None, max_length=255, description="仅 action=delete 时可选填写删除原因。")


class RecipeInputDraftModel(DraftContractModel):
    """Model-facing lean input schema for `recipe.create_draft` (`recipe_operation.v1`)."""

    draftType: Literal["recipe"] = Field(
        default="recipe",
        description="可选：草稿类型，固定为 recipe（可省略，服务端自动补齐）。",
    )
    schemaVersion: Literal["recipe_operation.v1"] = Field(
        default="recipe_operation.v1",
        description="可选：草稿版本，固定为 recipe_operation.v1（可省略，服务端自动补齐）。",
    )
    action: Literal["create", "update", "delete"] = Field(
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
    payload: RecipeOperationInputPayloadDraftModel = Field(
        default_factory=RecipeOperationInputPayloadDraftModel,
        description="操作载荷：create/update 填完整菜谱字段（title/servings/prep_minutes/difficulty/ingredient_items/steps）；delete 可填 reason。",
    )


class RecipeToolDraftModel(DraftContractModel):
    """Single-track `recipe_operation.v1` output / approval SSOT."""

    draftType: Literal["recipe"] = "recipe"
    schemaVersion: Literal["recipe_operation.v1"] = "recipe_operation.v1"
    action: Literal["create", "update", "delete"]
    targetId: str | None = None
    expectedRowVersion: int | None = Field(default=None, ge=1)
    before: dict[str, Any] | None = None
    payload: dict[str, Any] = Field(
        default_factory=dict,
        description="create/update 填完整菜谱字段；delete 可填 reason。",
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
    allowPartialInventoryDeduction: bool = Field(
        default=False,
        description="可选：为 true 时允许跳过 0 库存或不足的配料，仅扣减现有可用库存并完成做菜记录（默认 false）。",
    )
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
    allowPartialInventoryDeduction: bool = Field(
        default=False,
        description="是否允许跳过缺料项仅扣减现有库存。",
    )
    operationId: str | None = Field(default=None, min_length=1, max_length=64)
    previewItems: list[RecipeCookPreviewItemDraftModel] = Field(max_length=50)
    shortages: list[RecipeCookShortageDraftModel] = Field(max_length=50)
    inventoryBoundaries: list[RecipeCookInventoryBoundaryDraftModel] = Field(
        max_length=50,
        description="后端根据库存预览固化的并发边界；模型不需要自行填写。",
    )
