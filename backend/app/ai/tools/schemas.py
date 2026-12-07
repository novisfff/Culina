"""AI Tool JSON Schemas derived from the Pydantic v2 Draft SSOT (`app.services.ai_contracts.drafts`).

All 9 draft tool schemas are generated from Pydantic v2 models instead of being hand-duplicated.
"""

from __future__ import annotations

from typing import Any

from app.services.ai_contracts.drafts import (
    FamilyMemoryDraftModel,
    FoodProfileDraftModel,
    FoodProfileInputDraftModel,
    IngredientProfileDraftModel,
    IngredientProfileInputDraftModel,
    InventoryIntakeDraftModel,
    InventoryIntakeIgnoredItemDraftModel,
    InventoryIntakeInputDraftModel,
    InventoryIntakeItemDraftModel,
    InventoryOperationDraftModel,
    InventoryOperationInputDraftModel,
    MealLogDraftModel,
    MealLogInputDraftModel,
    MealPlanDraftModel,
    MealPlanInputDraftModel,
    RecipeCookDraftModel,
    RecipeCookInputDraftModel,
    RecipeInputDraftModel,
    ShoppingListDraftModel,
    ShoppingListInputDraftModel,
    export_draft_json_schema,
)

EMPTY_INPUT: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {}}
MEAL_TYPE_VALUES = ["breakfast", "lunch", "dinner", "snack"]
FOOD_TYPE_VALUES = ["selfMade", "takeout", "diningOut", "readyMade", "instant", "packaged"]
INVENTORY_STATUS_VALUES = ["fresh", "opened", "frozen", "expiring"]
OPERATION_ACTION_VALUES = ["create", "update", "delete"]
MEAL_PLAN_OPERATION_ACTION_VALUES = ["create", "update", "set_status", "delete"]
SHOPPING_OPERATION_ACTION_VALUES = ["create", "update", "set_done", "delete"]

INTENT_CLARITY_MODEL_DESCRIPTION = (
    "可选免确认证据（放顶层 arguments.intentEvidence，无则省略）。"
    "档位：explicit_complete（明确指令+唯一目标+全关键值）、"
    "explicit_context_resolved（明确指令且目标由UI/Tool/Artifact唯一解析且无关键默认值）、"
    "explicit_incomplete（缺失/歧义/默认值）、"
    "inferred（事实陈述、称赞或可能的未来打算都不是操作指令）。"
    "勿升级档位；referenceId 照抄 _intentEvidenceSource.referenceId 或 human.input_result ID。"
)

INTENT_EVIDENCE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "description": INTENT_CLARITY_MODEL_DESCRIPTION,
    "required": ["intentClarity", "sourceQuotes", "resolutionSources", "ambiguityCodes", "defaultedFields"],
    "properties": {
        "intentClarity": {
            "type": "string",
            "enum": ["explicit_complete", "explicit_context_resolved", "explicit_incomplete", "inferred"],
            "description": "明确度",
        },
        "sourceQuotes": {
            "type": "array",
            "maxItems": 12,
            "description": "摘录",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["fields", "text"],
                "properties": {
                    "fields": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 24,
                        "items": {"type": "string", "minLength": 1, "maxLength": 80},
                    },
                    "text": {"type": "string", "minLength": 1, "maxLength": 240},
                },
            },
        },
        "resolutionSources": {
            "type": "array",
            "maxItems": 12,
            "description": "溯源",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["fields", "kind", "referenceId", "entityId"],
                "properties": {
                    "fields": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 24,
                        "items": {"type": "string", "minLength": 1, "maxLength": 80},
                    },
                    "kind": {
                        "type": "string",
                        "enum": ["current_ui_context", "tool_result", "conversation_artifact"],
                        "description": "来源",
                    },
                    "referenceId": {"type": "string", "minLength": 1, "maxLength": 120},
                    "entityId": {"type": "string", "minLength": 1, "maxLength": 64},
                    "rowVersion": {"type": ["integer", "string", "null"]},
                },
            },
        },
        "ambiguityCodes": {
            "type": "array",
            "maxItems": 12,
            "description": "歧义",
            "items": {"type": "string", "minLength": 1, "maxLength": 80},
        },
        "defaultedFields": {
            "type": "array",
            "maxItems": 24,
            "description": "默认",
            "items": {"type": "string", "minLength": 1, "maxLength": 80},
        },
    },
}

LIMIT_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": 100,
            "description": "可选：最大返回条数（1~100）。",
        }
    },
}
SEARCH_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "query": {"type": "string", "maxLength": 100, "description": "可选：按名称、分类或关键词检索（空串或省略返回最近/全量列表）。"},
        "ids": {
            "type": "array",
            "maxItems": 50,
            "description": "可选：按真实实体 ID 列表精确批量读取（1~50 个）。",
            "items": {"type": "string", "minLength": 1},
        },
        "exact": {"type": "boolean", "description": "可选：是否按 query 精确同名匹配，默认 false（模糊/语义检索）。"},
        "category": {"type": ["string", "null"], "maxLength": 80, "description": "可选：按分类筛选（如蔬菜、家常菜）。"},
        "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "可选：单页返回条数（1~100）。"},
        "offset": {"type": "integer", "minimum": 0, "maximum": 1000, "description": "可选：分页偏移量（默认 0）。"},
    },
}
READ_BY_ID_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["id"],
    "properties": {
        "id": {
            "type": "string",
            "minLength": 1,
            "maxLength": 64,
            "description": "要读取的当前家庭实体唯一 ID（来自搜索/解析/快照工具，不可编造）。",
        }
    },
}
DAYS_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "days": {
            "type": "integer",
            "minimum": 1,
            "maximum": 30,
            "description": "可选：向后统计天数窗口（1~30，默认 7）。",
        }
    },
}
DAYS_LIMIT_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "days": {
            "type": "integer",
            "minimum": 1,
            "maximum": 30,
            "description": "可选：天数窗口（1~30，默认 7）。",
        },
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": 100,
            "description": "可选：最大返回条数（1~100）。",
        },
    },
}
DRAFT_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["draft"],
    "properties": {"draft": {"type": "object"}},
}
DRAFT_OUTPUT: dict[str, Any] = {
    "type": "object",
    "required": ["draft", "itemCount"],
    "properties": {
        "draft": {"type": "object"},
        "itemCount": {"type": "integer", "minimum": 0},
    },
}

_COMPACT_INPUT_STRIP_KEYS = frozenset(
    {
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "default",
        "format",
    }
)


def _compact_draft_input_schema(
    node: Any,
    *,
    key_name: str | None = None,
    depth: int = 0,
) -> Any:
    """Strip redundant JSON Schema length/numeric bounds from model-facing draft inputs.

    Strict limits remain enforced by Pydantic SSOT models (`ai_contracts/drafts/`),
    domain normalizers (`draft_validation.py`), and `draft_output_schema(...)`.
    """
    if isinstance(node, list):
        return [_compact_draft_input_schema(item, depth=depth + 1) for item in node]
    if not isinstance(node, dict):
        return node
    compacted: dict[str, Any] = {}
    for key, value in node.items():
        if key in _COMPACT_INPUT_STRIP_KEYS:
            continue
        if key == "minItems" and value == 0:
            continue
        if key == "maxItems" and not (depth <= 2 and key_name in {"items", "operations", "ignoredItems"}):
            continue
        if key == "properties" and isinstance(value, dict):
            compacted[key] = {
                prop_name: _compact_draft_input_schema(
                    prop_schema,
                    key_name=prop_name,
                    depth=depth + 1,
                )
                for prop_name, prop_schema in value.items()
            }
        else:
            compacted[key] = _compact_draft_input_schema(value, key_name=key_name, depth=depth + 1)
    return compacted


def draft_input_schema(
    draft_schema: dict[str, Any],
    *,
    include_intent_evidence: bool = False,
) -> dict[str, Any]:
    properties: dict[str, Any] = {"draft": _compact_draft_input_schema(draft_schema)}
    if include_intent_evidence:
        properties["intentEvidence"] = INTENT_EVIDENCE_SCHEMA
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["draft"],
        "properties": properties,
    }


def draft_output_schema(draft_schema: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["draft", "itemCount"],
        "properties": {
            "draft": draft_schema,
            "itemCount": {"type": "integer", "minimum": 0},
        },
    }


# ---------------------------------------------------------------------------
# Draft Schemas (generated directly from Pydantic v2 SSOT models)
# ---------------------------------------------------------------------------

SHOPPING_LIST_DRAFT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    ShoppingListDraftModel,
    description="购物清单草稿：新增填 items(shopping_list.v1)，增删改/恢复待买填 operations(shopping_list_operation.v1)；不可提交空草稿。",
)

SHOPPING_LIST_DRAFT_INPUT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    ShoppingListInputDraftModel,
    description=(
        "购物清单草稿输入：纯新增填 items；修改/删除/恢复未完成(set_done 且 done=false)或划掉纯自由文本杂项(done=true)填 operations；不可提交空草稿。"
        "目录食材/成品食物标记已买到并入库请改用 inventory.create_intake_draft；draftType/schemaVersion 可省略由服务端推导。"
    ),
)

MEAL_PLAN_DRAFT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    MealPlanDraftModel,
    description="餐食计划草稿：新增填 items(meal_plan.v1)，增删改/改状态填 operations(meal_plan_operation.v1)；不可提交空草稿。",
)

MEAL_PLAN_DRAFT_INPUT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    MealPlanInputDraftModel,
    description=(
        "餐食计划草稿输入：纯新增填 items（每项必填 date/mealType/foodId，title 可省略由服务端填充）；"
        "修改/改状态/删除填 operations（必填 targetId 与 expectedRowVersion）；draftType/schemaVersion 可省略。"
    ),
)

INGREDIENT_PROFILE_DRAFT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    IngredientProfileDraftModel,
    description="食材档案草稿：单个 create/update/transition_tracking_mode 填 action+payload（update/切换需 targetId+expectedRowVersion）；批量新增 2-5 个填 operations。",
)

INGREDIENT_PROFILE_DRAFT_INPUT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    IngredientProfileInputDraftModel,
    description=(
        "食材档案草稿输入：单条新建/修改/切换计量方式填 action+payload（update/transition_tracking_mode 必填 targetId+expectedRowVersion）；"
        "一次性新建 2~5 个食材填 operations；draftType/schemaVersion 可省略。"
    ),
)

MEAL_LOG_DRAFT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    MealLogDraftModel,
    description="餐食记录草稿：新增填 date/mealType/foods(meal_log.v1)，操作式填 action+payload(meal_log_operation.v1)；不可提交空草稿。",
)

MEAL_LOG_DRAFT_INPUT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    MealLogInputDraftModel,
    description=(
        "餐食记录草稿输入：记录新的一餐填 date/mealType/foods（每项仅 foodId 必填，可放顶层或 action=create 的 payload 内）；"
        "update_details/rate_food/update_composition 必填 targetId、expectedRowVersion 与对应 payload；draftType/schemaVersion 可省略。"
    ),
)

INVENTORY_INTAKE_ITEM_SCHEMA: dict[str, Any] = export_draft_json_schema(InventoryIntakeItemDraftModel)

INVENTORY_INTAKE_IGNORED_ITEM_SCHEMA: dict[str, Any] = export_draft_json_schema(InventoryIntakeIgnoredItemDraftModel)

INVENTORY_INTAKE_DRAFT_SCHEMA: dict[str, Any] = export_draft_json_schema(InventoryIntakeDraftModel)

INVENTORY_INTAKE_DRAFT_INPUT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    InventoryIntakeInputDraftModel,
    description=(
        "统一入库与采购履约草稿输入：提供 sourceType、intakeDate、intakeDateSource 及已完全解析的 items（和可选 ignoredItems）；"
        "版本基线、planned/actual 折算与 before/impact/summary 均由服务端计算填充，draftType/schemaVersion 可省略。"
    ),
)

RECIPE_COOK_DRAFT_V2_SCHEMA: dict[str, Any] = export_draft_json_schema(RecipeCookDraftModel)

RECIPE_COOK_DRAFT_SCHEMA: dict[str, Any] = RECIPE_COOK_DRAFT_V2_SCHEMA

RECIPE_COOK_DRAFT_INPUT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    RecipeCookInputDraftModel,
    description=(
        "做菜确认草稿输入：必填 recipeId，可选 servings/date/mealType（按计划做菜时附带 planItemId/expectedPlanItemRowVersion）；"
        "previewItems/shortages/inventoryBoundaries 与 title/before 均由后端按库存重算，draftType/schemaVersion 可省略。"
    ),
)

RECIPE_TOOL_DRAFT_INPUT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    RecipeInputDraftModel,
    description=(
        "菜谱草稿输入：新建菜谱填 title/servings/prep_minutes/difficulty/ingredient_items/steps（可放顶层或 action=create 的 payload 内，步骤仅 text 必填）；"
        "修改/删除填 action=update|delete、targetId、expectedRowVersion 与 payload；不可提交空对象；draftType/schemaVersion 可省略。"
    ),
)

FOOD_PROFILE_DRAFT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    FoodProfileDraftModel,
    description=(
        "食物资料草稿：新增(food_profile.v1)必填 name/type/category；操作式(food_profile_operation.v1)填 action+payload"
        "（create/update 同顶层字段，update 需 targetId+expectedRowVersion；set_favorite 填 targetId 与 payload.favorite）。"
        "信息不足应先调用 human.request_input。"
    ),
)

FOOD_PROFILE_DRAFT_INPUT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    FoodProfileInputDraftModel,
    description=(
        "食物资料草稿输入：新建必填 name/type/category（可平铺或放 action=create 的 payload）；"
        "update 填 targetId、expectedRowVersion 与 payload；set_favorite 填 targetId 与 payload={favorite: true/false}；"
        "draftType/schemaVersion 可省略，信息不足先调 human.request_input。"
    ),
)

INVENTORY_OPERATION_DRAFT_INPUT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    InventoryOperationInputDraftModel,
    description=(
        "库存消耗/销毁草稿输入：仅支持 consume（消耗）与 dispose（销毁），入库请改用 inventory.create_intake_draft。"
        "支持食材（targetType='ingredient'+ingredientId）或成品食物（targetType='food'+foodId）；"
        "consume 可省略 inventoryItemId，dispose 必填真实 inventoryItemId（整批销毁可设 disposeAll=true）与 reason；draftType/schemaVersion 可省略。"
    ),
)

INVENTORY_OPERATION_DRAFT_SCHEMA: dict[str, Any] = export_draft_json_schema(InventoryOperationDraftModel)

FAMILY_MEMORY_DRAFT_INPUT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    FamilyMemoryDraftModel,
    description=(
        "家庭软事实记忆草稿输入：create 必填 content（不含过敏/长期忌口）；update/delete 必填 targetId（来自 family_memory.read）；"
        "draftType/schemaVersion 可省略。"
    ),
)
