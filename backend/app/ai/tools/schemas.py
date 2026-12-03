"""AI Tool JSON Schemas derived from the Pydantic v2 Draft SSOT (`app.services.ai_contracts.drafts`).

All 9 draft tool schemas are generated from Pydantic v2 models instead of being hand-duplicated.
"""

from __future__ import annotations

from typing import Any

from app.services.ai_contracts.drafts import (
    FoodProfileDraftModel,
    IngredientProfileDraftModel,
    InventoryIntakeDraftModel,
    InventoryIntakeIgnoredItemDraftModel,
    InventoryIntakeItemDraftModel,
    InventoryOperationDraftModel,
    InventoryOperationInputDraftModel,
    MealLogDraftModel,
    MealPlanDraftModel,
    RecipeCookDraftModel,
    ShoppingListDraftModel,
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
    "可选免确认证据（放顶层 arguments.intentEvidence，与 draft 平级；无证据省略）。"
    "档位：explicit_complete（明确指令+唯一目标+全关键值）、"
    "explicit_context_resolved（明确指令，目标来自当前UI/Tool/Artifact且无关键默认值）、"
    "explicit_incomplete（缺失/歧义/默认值）、"
    "inferred（事实陈述、称赞或可能的未来打算都不是操作指令）。"
    "勿因草稿合理升级档位；resolutionSources.referenceId 照抄 _intentEvidenceSource.referenceId 或 human.input_result ID。"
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
        },
        "sourceQuotes": {
            "type": "array",
            "maxItems": 12,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["fields", "text"],
                "properties": {
                    "fields": {"type": "array", "minItems": 1, "maxItems": 24, "items": {"type": "string", "minLength": 1, "maxLength": 80}},
                    "text": {"type": "string", "minLength": 1, "maxLength": 240},
                },
            },
        },
        "resolutionSources": {
            "type": "array",
            "maxItems": 12,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["fields", "kind", "referenceId", "entityId"],
                "properties": {
                    "fields": {"type": "array", "minItems": 1, "maxItems": 24, "items": {"type": "string", "minLength": 1, "maxLength": 80}},
                    "kind": {"type": "string", "enum": ["current_ui_context", "tool_result", "conversation_artifact"]},
                    "referenceId": {"type": "string", "minLength": 1, "maxLength": 120},
                    "entityId": {"type": "string", "minLength": 1, "maxLength": 64},
                    "rowVersion": {"type": ["integer", "string", "null"]},
                },
            },
        },
        "ambiguityCodes": {"type": "array", "maxItems": 12, "items": {"type": "string", "minLength": 1, "maxLength": 80}},
        "defaultedFields": {"type": "array", "maxItems": 24, "items": {"type": "string", "minLength": 1, "maxLength": 80}},
    },
}

LIMIT_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 100}},
}
SEARCH_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "query": {"type": "string", "maxLength": 100},
        "ids": {"type": "array", "maxItems": 50, "items": {"type": "string", "minLength": 1}},
        "exact": {"type": "boolean"},
        "category": {"type": ["string", "null"], "maxLength": 80},
        "limit": {"type": "integer", "minimum": 1, "maximum": 100},
        "offset": {"type": "integer", "minimum": 0, "maximum": 1000},
    },
}
READ_BY_ID_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["id"],
    "properties": {"id": {"type": "string", "minLength": 1, "maxLength": 64}},
}
DAYS_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"days": {"type": "integer", "minimum": 1, "maximum": 30}},
}
DAYS_LIMIT_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "days": {"type": "integer", "minimum": 1, "maximum": 30},
        "limit": {"type": "integer", "minimum": 1, "maximum": 100},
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
            has_sibling_domain_fields = "foods" in value or "name" in value
            compacted_props: dict[str, Any] = {}
            for prop_name, prop_schema in value.items():
                if (
                    prop_name == "payload"
                    and isinstance(prop_schema, dict)
                    and (depth >= 2 or has_sibling_domain_fields)
                ):
                    collapsed: dict[str, Any] = {"type": "object"}
                    if isinstance(prop_schema.get("description"), str):
                        collapsed["description"] = prop_schema["description"]
                    compacted_props[prop_name] = collapsed
                else:
                    compacted_props[prop_name] = _compact_draft_input_schema(
                        prop_schema,
                        key_name=prop_name,
                        depth=depth + 1,
                    )
            compacted[key] = compacted_props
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
    description="购物清单草稿：新增填 items(shopping_list.v1)，增删改/标记完成填 operations(shopping_list_operation.v1)；不可提交空草稿。",
)

MEAL_PLAN_DRAFT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    MealPlanDraftModel,
    description="餐食计划草稿：新增填 items(meal_plan.v1)，增删改/改状态填 operations(meal_plan_operation.v1)；不可提交空草稿。",
)

INGREDIENT_PROFILE_DRAFT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    IngredientProfileDraftModel,
    description="食材档案草稿：单个 create/update/transition_tracking_mode 填 action+payload（update/切换需 targetId+expectedRowVersion）；批量新增 2-5 个填 operations。",
)

MEAL_LOG_DRAFT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    MealLogDraftModel,
    description="餐食记录草稿：新增填 date/mealType/foods(meal_log.v1)，操作式填 action+payload(meal_log_operation.v1)；不可提交空草稿。",
)

INVENTORY_INTAKE_ITEM_SCHEMA: dict[str, Any] = export_draft_json_schema(InventoryIntakeItemDraftModel)

INVENTORY_INTAKE_IGNORED_ITEM_SCHEMA: dict[str, Any] = export_draft_json_schema(InventoryIntakeIgnoredItemDraftModel)

INVENTORY_INTAKE_DRAFT_SCHEMA: dict[str, Any] = export_draft_json_schema(InventoryIntakeDraftModel)

RECIPE_COOK_DRAFT_V2_SCHEMA: dict[str, Any] = export_draft_json_schema(RecipeCookDraftModel)

RECIPE_COOK_DRAFT_SCHEMA: dict[str, Any] = RECIPE_COOK_DRAFT_V2_SCHEMA

RECIPE_COOK_DRAFT_INPUT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    RecipeCookDraftModel,
    description=(
        "做菜确认草稿输入：提供 recipeId、servings 及用户明确的 date/mealType；"
        "previewItems/shortages/inventoryBoundaries 由后端按库存重算，无需手写。"
    ),
    required_override=["draftType", "schemaVersion", "recipeId", "servings"],
    shallow_array_properties=("previewItems", "shortages", "inventoryBoundaries"),
)

FOOD_PROFILE_DRAFT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    FoodProfileDraftModel,
    description=(
        "食物资料草稿：新增(food_profile.v1)必填 name/type/category；操作式(food_profile_operation.v1)填 action+payload"
        "（create/update 同顶层字段，update 需 targetId+expectedRowVersion；set_favorite 填 targetId 与 payload.favorite）。"
        "信息不足应先调用 human.request_input。"
    ),
)

INVENTORY_OPERATION_DRAFT_INPUT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    InventoryOperationInputDraftModel,
    description=(
        "库存消耗/销毁草稿：支持食材（targetType='ingredient'+ingredientId）或成品/速食/包装食品"
        "（targetType='food'+foodId）；consume 可省略 inventoryItemId 由后端按批次扣减；"
        "dispose 必填真实 inventoryItemId；版本与 batchOptions 由后端固化。"
    ),
)

INVENTORY_OPERATION_DRAFT_SCHEMA: dict[str, Any] = export_draft_json_schema(InventoryOperationDraftModel)
